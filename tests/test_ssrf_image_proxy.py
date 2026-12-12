"""Tests for SSRF-safe image proxy: URL parser differentials, IPv6 transitions, redirects, SVG, EXIF strip."""

from __future__ import annotations

import io
import socket

import httpx
import pytest
from PIL import Image

from src.tools.ssrf_image_proxy import (
    SSRFSafeImageProxy,
    SSRFSecurityError,
    canonicalize_https_url,
    detect_and_strip_image,
    is_forbidden_ip,
    resolve_and_pin_ip,
)


def test_parser_differential_and_metadata_urls_blocked() -> None:
    for bad in (
        "http://investors.datadoghq.com/logo.png",
        "https://trusted.com\\@127.0.0.1/logo.png",
        "https://user@169.254.169.254/latest/meta-data/",
        "https://169.254.169.254/latest/meta-data/",
        "https://investors.datadoghq.com:8443/chart.png",
        "https://metadata.google.internal/computeMetadata/v1/",
    ):
        with pytest.raises(SSRFSecurityError):
            canonicalize_https_url(bad)


def test_ipv6_transition_addresses_unwrapped_and_blocked() -> None:
    assert is_forbidden_ip("127.0.0.1") is True
    assert is_forbidden_ip("169.254.169.254") is True
    assert is_forbidden_ip("fd00:ec2::254") is True
    assert is_forbidden_ip("::ffff:127.0.0.1") is True
    # NAT64 embedding 169.254.169.254 (0xa9fea9fe)
    assert is_forbidden_ip("64:ff9b::a9fe:a9fe") is True
    # 6to4 embedding 10.0.0.1 (0x0a000001)
    assert is_forbidden_ip("2002:0a00:0001::1") is True
    assert is_forbidden_ip("93.184.216.34") is False


def test_dns_resolution_blocks_private_ip_rebinding() -> None:
    def fake_dns(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.42", 443))]

    with pytest.raises(SSRFSecurityError, match="Resolved forbidden IP"):
        resolve_and_pin_ip("rebind.attacker.example", resolver=fake_dns)


def test_svg_blocked_and_png_exif_stripped() -> None:
    with pytest.raises(SSRFSecurityError, match="SVG"):
        detect_and_strip_image(b"<svg onload=alert(1)></svg>")

    # Build PNG with synthetic tEXt chunk metadata and verify clean re-encode removes it
    buf = io.BytesIO()
    img = Image.new("RGB", (32, 32), color=(10, 20, 30))
    from PIL import PngImagePlugin

    meta = PngImagePlugin.PngInfo()
    meta.add_text("Comment", "SECRET_EXIF_PAYLOAD")
    img.save(buf, format="PNG", pnginfo=meta)
    raw = buf.getvalue()
    assert b"SECRET_EXIF_PAYLOAD" in raw

    cleaned, media_type = detect_and_strip_image(raw)
    assert media_type == "image/png"
    assert b"SECRET_EXIF_PAYLOAD" not in cleaned


@pytest.mark.asyncio
async def test_redirect_to_localhost_blocked_and_valid_pinned_fetch_succeeds() -> None:
    proxy = SSRFSafeImageProxy()

    def public_dns(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    redirect_transport = httpx.MockTransport(
        lambda req: httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})
    )
    with pytest.raises(SSRFSecurityError, match="HTTP redirect"):
        await proxy.fetch_and_proxy(
            "https://investors.example.com/slide.png",
            resolver=public_dns,
            transport=redirect_transport,
        )

    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=(1, 2, 3)).save(buf, format="PNG")
    ok_transport = httpx.MockTransport(
        lambda req: (
            assert_pinned_request(req)
            or httpx.Response(200, content=buf.getvalue())
        )
    )
    asset = await proxy.fetch_and_proxy(
        "https://investors.example.com/slide.png",
        caption="IR Slide",
        resolver=public_dns,
        transport=ok_transport,
    )
    assert asset.proxy_url.startswith("/api/v1/assets/img/")
    assert asset.media_type == "image/png"


def assert_pinned_request(req: httpx.Request) -> None:
    assert req.url.host == "93.184.216.34"
    assert req.headers["Host"] == "investors.example.com"
