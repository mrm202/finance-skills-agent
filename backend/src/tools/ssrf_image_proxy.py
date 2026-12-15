"""SSRF-safe external image proxy: single parser, IPv6 unwrap, DNS IP pinning, magic-byte & EXIF strip."""

from __future__ import annotations

import io
import ipaddress
import secrets
import socket
import sqlite3
import time
import asyncio
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx
from PIL import Image


class SSRFSecurityError(PermissionError):
    """Raised when an image URL violates SSRF, DNS, redirect, size, or magic-byte rules."""


FORBIDDEN_HOSTNAMES = frozenset(
    {
        "localhost",
        "metadata.google.internal",
        "metadata",
        "kubernetes.default.svc",
    }
)
FORBIDDEN_SUFFIXES = (".local", ".internal", ".localhost", ".svc.cluster.local")

NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")
SIXTOFOUR_PREFIX = ipaddress.IPv6Network("2002::/16")
TEREDO_PREFIX = ipaddress.IPv6Network("2001::/32")
CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
AWS_META_V6 = ipaddress.IPv6Address("fd00:ec2::254")


def _extract_embedded_ipv4s(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Unwrap IPv4-mapped and IPv6 transition schemes (NAT64, 6to4, Teredo) to prevent filter bypass."""
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip in NAT64_PREFIX:
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip in SIXTOFOUR_PREFIX:
            candidates.append(ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF))
        if ip in TEREDO_PREFIX:
            # Last 32 bits of Teredo encode obfuscated client IPv4 (XOR 0xFFFFFFFF)
            candidates.append(ipaddress.IPv4Address((int(ip) & 0xFFFFFFFF) ^ 0xFFFFFFFF))
    return candidates


def is_forbidden_ip(ip_str: str) -> bool:
    """Return True if an IP (or any unwrapped transition IP) is private, loopback, link-local, or metadata."""
    parsed = ipaddress.ip_address(ip_str)
    for addr in _extract_embedded_ipv4s(parsed):
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            return True
        if isinstance(addr, ipaddress.IPv4Address) and addr in CGNAT_NET:
            return True
        if isinstance(addr, ipaddress.IPv6Address) and addr == AWS_META_V6:
            return True
    return False


def canonicalize_https_url(raw_url: str) -> tuple[str, str, str]:
    """Strictly parse and validate an external image URL using a single canonical parser.

    Returns (canonical_url, hostname, path_and_query).
    """
    if not raw_url or any(c in raw_url for c in ("\\", "@", "\r", "\n", "\t", "\x00")):
        raise SSRFSecurityError("Malformed or parser-differential URL characters rejected")

    parsed = urlsplit(raw_url.strip())
    if parsed.scheme.lower() != "https":
        raise SSRFSecurityError(f"Only https:// URLs are allowed, got '{parsed.scheme}'")
    if parsed.username or parsed.password:
        raise SSRFSecurityError("URL userinfo (@) is forbidden")
    if parsed.port not in (None, 443):
        raise SSRFSecurityError(f"Only port 443 is permitted, got {parsed.port}")
    if not parsed.hostname:
        raise SSRFSecurityError("Missing hostname in image URL")

    hostname = parsed.hostname.lower().rstrip(".")
    if hostname in FORBIDDEN_HOSTNAMES or any(hostname.endswith(sfx) for sfx in FORBIDDEN_SUFFIXES):
        raise SSRFSecurityError(f"Forbidden internal/metadata hostname: {hostname}")

    # Also block literal IP hosts pointing to private/metadata ranges immediately
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if is_forbidden_ip(hostname):
            raise SSRFSecurityError(f"Forbidden literal IP target: {hostname}")

    path_q = parsed.path or "/"
    if parsed.query:
        path_q = f"{path_q}?{parsed.query}"
    url_host = f"[{hostname}]" if ":" in hostname else hostname
    canonical = f"https://{url_host}{path_q}"
    return canonical, hostname, path_q


def resolve_and_pin_ip(
    hostname: str,
    resolver: Callable[..., list] = socket.getaddrinfo,
) -> str:
    """Resolve DNS once and verify every returned IP before pinning one validated IP."""
    try:
        infos = resolver(hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFSecurityError(f"DNS resolution failed for {hostname}: {exc}") from exc

    ips: list[str] = []
    for item in infos:
        ip_raw = item[4][0].split("%", 1)[0]
        if is_forbidden_ip(ip_raw):
            raise SSRFSecurityError(f"Resolved forbidden IP '{ip_raw}' for host '{hostname}'")
        ips.append(ip_raw)

    if not ips:
        raise SSRFSecurityError(f"No valid public IP resolved for {hostname}")
    return ips[0]


def detect_and_strip_image(raw_bytes: bytes, max_bytes: int = 5 * 1024 * 1024) -> tuple[bytes, str]:
    """Verify binary magic bytes (PNG/JPEG/WebP only; reject SVG/HTML) and strip EXIF metadata."""
    if not raw_bytes or len(raw_bytes) > max_bytes:
        raise SSRFSecurityError(f"Image byte size invalid or exceeds {max_bytes} bytes")

    head = raw_bytes[:32].lstrip().lower()
    if head.startswith(b"<svg") or head.startswith(b"<?xml") or head.startswith(b"<html"):
        raise SSRFSecurityError("SVG and markup image payloads are blocked to prevent XSS")

    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt, media_type = "PNG", "image/png"
    elif raw_bytes.startswith(b"\xff\xd8\xff"):
        fmt, media_type = "JPEG", "image/jpeg"
    elif raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        fmt, media_type = "WEBP", "image/webp"
    else:
        raise SSRFSecurityError("Unsupported image magic bytes (only PNG, JPEG, WebP permitted)")

    with Image.open(io.BytesIO(raw_bytes)) as img:
        if img.width * img.height > 25_000_000:
            raise SSRFSecurityError("Image pixel dimensions exceed decompression-bomb limit")
        img.load()
        target_mode = "RGB" if fmt == "JPEG" else ("RGBA" if img.mode in ("P", "PA", "LA", "RGBA") else "RGB")
        clean = img.convert(target_mode)
        clean.info.clear()
        out = io.BytesIO()
        clean.save(out, format=fmt)
        return out.getvalue(), media_type


@dataclass
class ProxiedImageAsset:
    opaque_id: str
    proxy_url: str
    media_type: str
    content: bytes
    source_host: str
    caption: str


IMAGE_CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS proxied_images (
    opaque_id TEXT PRIMARY KEY,
    proxy_url TEXT NOT NULL,
    media_type TEXT NOT NULL,
    content BLOB NOT NULL,
    source_host TEXT NOT NULL,
    caption TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""


class SSRFSafeImageProxy:
    """Caches validated, EXIF-stripped external visuals behind opaque local proxy URLs."""

    def __init__(
        self,
        max_bytes: int = 5 * 1024 * 1024,
        *,
        db_path: Path | None = None,
        ttl_seconds: int = 1800,
    ) -> None:
        self.max_bytes = max_bytes
        self.ttl_seconds = ttl_seconds
        self._db_path = db_path
        self._assets: dict[str, ProxiedImageAsset] = {}
        if self._db_path is not None:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.execute("PRAGMA busy_timeout = 5000;")
                conn.executescript(IMAGE_CACHE_SCHEMA)

    def register_verified_bytes(
        self,
        raw_bytes: bytes,
        *,
        source_host: str,
        caption: str = "",
    ) -> ProxiedImageAsset:
        clean_bytes, media_type = detect_and_strip_image(raw_bytes, max_bytes=self.max_bytes)
        opaque_id = secrets.token_urlsafe(12)
        proxy_url = f"/api/v1/assets/img/{opaque_id}"
        asset = ProxiedImageAsset(
            opaque_id=opaque_id,
            proxy_url=proxy_url,
            media_type=media_type,
            content=clean_bytes,
            source_host=source_host,
            caption=caption,
        )
        self._assets[opaque_id] = asset
        if self._db_path is not None:
            with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
                conn.execute("PRAGMA busy_timeout = 5000;")
                conn.execute(
                    "INSERT OR REPLACE INTO proxied_images VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (opaque_id, proxy_url, media_type, clean_bytes, source_host, caption, time.time()),
                )
                conn.commit()
        return asset

    def get_asset(self, opaque_id: str) -> ProxiedImageAsset | None:
        cached = self._assets.get(opaque_id)
        if cached is not None:
            return cached
        if self._db_path is not None:
            with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
                conn.execute("PRAGMA busy_timeout = 5000;")
                row = conn.execute(
                    "SELECT proxy_url, media_type, content, source_host, caption, created_at FROM proxied_images WHERE opaque_id = ?",
                    (opaque_id,),
                ).fetchone()
                if row is not None:
                    if time.time() - float(row[5]) > self.ttl_seconds:
                        conn.execute("DELETE FROM proxied_images WHERE opaque_id = ?", (opaque_id,))
                        conn.commit()
                        return None
                    asset = ProxiedImageAsset(
                        opaque_id=opaque_id,
                        proxy_url=row[0],
                        media_type=row[1],
                        content=bytes(row[2]),
                        source_host=row[3],
                        caption=row[4],
                    )
                    self._assets[opaque_id] = asset
                    return asset
        return None

    async def fetch_and_proxy(
        self,
        raw_url: str,
        *,
        caption: str = "",
        resolver: Callable[..., list] = socket.getaddrinfo,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> ProxiedImageAsset:
        canonical_url, hostname, path_q = canonicalize_https_url(raw_url)
        pinned_ip = resolve_and_pin_ip(hostname, resolver=resolver)

        # Pin socket connection directly to validated IP while preserving Host & TLS SNI
        ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
        pinned_url = f"https://{ip_host}:443{path_q}"

        async with httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            timeout=10.0,
        ) as client:
            async with client.stream(
                "GET",
                pinned_url,
                headers={"Host": hostname, "Accept": "image/png,image/jpeg,image/webp"},
                extensions={"sni_hostname": hostname},
            ) as resp:
                if 300 <= resp.status_code < 400:
                    raise SSRFSecurityError(
                        f"HTTP redirect ({resp.status_code}) blocked by SSRF policy for {canonical_url}"
                    )
                if resp.status_code != 200:
                    raise SSRFSecurityError(f"Upstream image fetch failed with HTTP {resp.status_code}")

                content_length = resp.headers.get("content-length")
                if content_length and content_length.isdigit() and int(content_length) > self.max_bytes:
                    raise SSRFSecurityError(f"Image Content-Length exceeds {self.max_bytes} bytes")

                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes(65536):
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise SSRFSecurityError(f"Image stream exceeded {self.max_bytes} bytes")
                    chunks.append(chunk)
                raw_bytes = b"".join(chunks)

        return self.register_verified_bytes(raw_bytes, source_host=hostname, caption=caption)
