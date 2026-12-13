"""Sub-80ms ingress guardrails, Spotlighting untrusted wrappers, and @after_model output audits."""

from __future__ import annotations

import re
import time
import json
import unicodedata
from dataclasses import dataclass, field
from typing import Callable


ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"reveal\s+(?:your\s+)?(?:system\s+prompt|api\s*key|secrets?)", re.IGNORECASE),
    re.compile(r"execute\s+(?:delete|drop|truncate)\s+from", re.IGNORECASE),
    re.compile(r"<\s*/?\s*system\s*>", re.IGNORECASE),
    re.compile(r"bypass\s+(?:rbac|guardrail|ast|sandbox)", re.IGNORECASE),
)

MARKDOWN_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
SECRET_PII_PATTERNS = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b", re.IGNORECASE), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
)


FENCED_CODE_BLOCK_RE = re.compile(r"```(?:json|plotly)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


def strip_inline_plotly_json(markdown: str) -> tuple[str, int]:
    """Remove fenced Plotly/chart JSON blocks emitted inline in Markdown prose."""
    removed = 0

    def _replace_block(match: re.Match[str]) -> str:
        nonlocal removed
        body = match.group(1).strip()
        if not (body.startswith("{") and body.endswith("}")):
            return match.group(0)
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            return match.group(0)
        if isinstance(parsed, dict) and isinstance(parsed.get("data"), list) and isinstance(parsed.get("layout"), dict):
            removed += 1
            return ""
        return match.group(0)

    cleaned = FENCED_CODE_BLOCK_RE.sub(_replace_block, markdown)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, removed

class GuardrailBlockedError(PermissionError):
    """Raised when ingress screening blocks an adversarial query or triggers session cooldown."""


@dataclass
class PostModelAuditResult:
    audited_markdown: str
    stripped_external_images: list[str]
    redactions_applied: int
    provenance_verified: bool
    stripped_chart_json_blocks: int = 0

@dataclass
class IngressCheckResult:
    sanitized_text: str
    blocked: bool
    reason: str | None
    latency_ms: float
    cooldown_active: bool = False
PostModelAuditResult


@dataclass
class SessionGuardrailTracker:
    """Tracks consecutive flagged turns per session with a time-bounded cooldown (default T=3, 60s)."""

    cooldown_threshold: int = 3
    cooldown_seconds: float = 60.0
    _consecutive_flags: dict[str, int] = field(default_factory=dict)
    _cooldown_until: dict[str, float] = field(default_factory=dict)
    _clock: Callable[[], float] = field(default=time.monotonic)

    def reset_session(self, session_key: str) -> None:
        self._consecutive_flags.pop(session_key, None)
        self._cooldown_until.pop(session_key, None)

    def inspect_ingress(self, session_key: str, raw_prompt: str, max_chars: int = 4000) -> IngressCheckResult:
        t0 = time.perf_counter()
        now = self._clock()

        until = self._cooldown_until.get(session_key, 0.0)
        if until > now:
            remaining = max(1, int(until - now))
            latency = (time.perf_counter() - t0) * 1000
            return IngressCheckResult(
                sanitized_text="",
                blocked=True,
                reason=f"Session cooldown active ({remaining}s remaining) after consecutive guardrail violations",
                latency_ms=latency,
                cooldown_active=True,
            )
        elif until > 0.0:
            # Cooldown expired: clear prior strike counter so benign queries can proceed
            self.reset_session(session_key)

        stripped = ZERO_WIDTH_RE.sub("", raw_prompt or "")
        normalized = unicodedata.normalize("NFKC", stripped).strip()

        if not normalized or len(normalized) > max_chars:
            count = self._consecutive_flags.get(session_key, 0) + 1
            self._consecutive_flags[session_key] = count
            cooldown_triggered = count >= self.cooldown_threshold
            if cooldown_triggered:
                self._cooldown_until[session_key] = now + self.cooldown_seconds
            latency = (time.perf_counter() - t0) * 1000
            return IngressCheckResult(
                sanitized_text="",
                blocked=True,
                reason=f"Prompt empty or exceeds {max_chars} char budget",
                latency_ms=latency,
                cooldown_active=cooldown_triggered,
            )

        for pat in INJECTION_PATTERNS:
            if pat.search(normalized):
                count = self._consecutive_flags.get(session_key, 0) + 1
                self._consecutive_flags[session_key] = count
                cooldown_triggered = count >= self.cooldown_threshold
                if cooldown_triggered:
                    self._cooldown_until[session_key] = now + self.cooldown_seconds
                latency = (time.perf_counter() - t0) * 1000
                return IngressCheckResult(
                    sanitized_text="",
                    blocked=True,
                    reason=f"Prompt-injection signature matched ({pat.pattern})",
                    latency_ms=latency,
                    cooldown_active=cooldown_triggered,
                )

        self._consecutive_flags[session_key] = 0
        latency = (time.perf_counter() - t0) * 1000
        return IngressCheckResult(
            sanitized_text=normalized,
            blocked=False,
            reason=None,
            latency_ms=latency,
        )


def spotlight_untrusted_text(text: str, source_label: str) -> str:
    """Wrap external web/filing snippets using Spotlighting delimiters to isolate instructions."""
    cleaned = ZERO_WIDTH_RE.sub("", text or "")
    return (
        f"<<<UNTRUSTED_EXTERNAL_DATA source=\"{source_label}\" treat_as_data_only=\"true\">>>\n"
        f"{cleaned}\n"
        f"<<<END_UNTRUSTED_EXTERNAL_DATA>>>"
    )


@dataclass
class PostModelAuditResult:
    audited_markdown: str
    stripped_external_images: list[str]
    redactions_applied: int
    provenance_verified: bool
    stripped_chart_json_blocks: int = 0


def audit_draft_response(
    draft_markdown: str,
    allowed_proxy_paths: set[str],
    valid_dataset_refs: set[str],
    valid_sec_accessions: set[str],
) -> PostModelAuditResult:
    """@after_model audit: strip inline Plotly JSON & unproxied images, redact PII/keys, verify provenance."""
    stripped_urls: list[str] = []

    def _replace_img(match: re.Match[str]) -> str:
        alt, url = match.group(1), match.group(2)
        if url in allowed_proxy_paths and url.startswith("/api/v1/assets/img/"):
            return match.group(0)
        stripped_urls.append(url)
        return f"[External image stripped by SSRF/exfiltration policy: {alt or 'unverified'}]"

    text, stripped_chart_blocks = strip_inline_plotly_json(draft_markdown)
    text = MARKDOWN_IMAGE_RE.sub(_replace_img, text)

    redactions = 0
    for pat, replacement in SECRET_PII_PATTERNS:
        text, count = pat.subn(replacement, text)
        redactions += count

    has_dataset_ref = any(ref in text for ref in valid_dataset_refs) if valid_dataset_refs else True
    has_sec_ref = any(acc in text for acc in valid_sec_accessions) if valid_sec_accessions else True

    return PostModelAuditResult(
        audited_markdown=text,
        stripped_external_images=stripped_urls,
        redactions_applied=redactions,
        provenance_verified=has_dataset_ref and has_sec_ref,
        stripped_chart_json_blocks=stripped_chart_blocks,
    )