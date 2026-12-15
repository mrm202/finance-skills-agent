"""Sub-80ms ingress guardrails, Spotlighting untrusted wrappers, and @after_model output audits."""

from __future__ import annotations

import re
import time
import json
import unicodedata
from typing import Any, Callable
from dataclasses import dataclass, field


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

CURRENCY_CLAIM_RE = re.compile(
    r"(?<!\w)(?P<prefix>[\$₹€£])\s*(?P<num>-?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>B|Bn|Billions?|M|Mn|Millions?|K|Cr|Crores?)?\b",
    re.IGNORECASE,
)
PERCENT_CLAIM_RE = re.compile(
    r"(?P<op>(?:<=|>=|<|>|below|above|under|over|threshold\s+of)\s+)?(?<!\w)(?P<num>-?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>%|pp\b|bps\b)",
    re.IGNORECASE,
)
MULTIPLE_CLAIM_RE = re.compile(
    r"(?<!\w)(?P<num>-?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>x\b|months?\b)",
    re.IGNORECASE,
)

# Standard policy thresholds defined in SKILL.md (excluded when used as rule thresholds)
POLICY_THRESHOLD_NUMS = frozenset({15.0, 40.0, 85.0, 100.0})

@dataclass
class NumericGroundingReport:
    total_claims: int
    grounded_claims: int
    ungrounded_claims: list[dict[str, Any]]
    fidelity_pct: float
    passed: bool


def _collect_grounded_numbers(obj: Any, sink: set[float]) -> None:
    """Recursively harvest numeric values + display-scaled equivalents from verified tool payloads."""
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        val = float(obj)
        if not (val != val or abs(val) == float("inf")):  # skip NaN/Inf
            sink.add(val)
            sink.add(abs(val))
            # Add common executive scaling factors ($K, $M, $B, ₹ Cr, ratio <-> %)
            for factor in (1e3, 1e6, 1e7, 1e9):
                if abs(val) >= factor * 1e-3:
                    sink.add(val / factor)
                    sink.add(abs(val) / factor)
            if 0.0 < abs(val) <= 2.0:
                sink.add(val * 100.0)
                sink.add(abs(val) * 100.0)
        return
    if isinstance(obj, dict):
        numeric_values: list[float] = []
        for v in obj.values():
            _collect_grounded_numbers(v, sink)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                numeric_values.append(float(v))
        for idx, left in enumerate(numeric_values):
            for right in numeric_values[idx + 1 :]:
                difference = abs(left - right)
                sink.add(difference)
                sink.add(difference / 100.0)
                sink.add(difference * 100.0)
    elif isinstance(obj, (list, tuple, set)):
        for v in obj:
            _collect_grounded_numbers(v, sink)


def _claim_candidates(num: float, unit: str) -> list[float]:
    u = (unit or "").lower().strip()
    cands = [num, abs(num)]
    scale_map = {
        "k": 1e3,
        "m": 1e6,
        "mn": 1e6,
        "million": 1e6,
        "millions": 1e6,
        "b": 1e9,
        "bn": 1e9,
        "billion": 1e9,
        "billions": 1e9,
        "cr": 1e7,
        "crore": 1e7,
        "crores": 1e7,
    }
    if u in scale_map:
        cands.extend([num * scale_map[u], abs(num) * scale_map[u]])
    if u == "%":
        cands.extend([num / 100.0, abs(num) / 100.0])
    if u == "bps":
        cands.extend([num / 100.0, num / 10000.0])
    if u in {"pp", "percentage point", "percentage points"}:
        cands.extend([num, num / 100.0])
    return cands


def _is_close_to_any(candidates: list[float], grounded: list[float]) -> bool:
    for c in candidates:
        for g in grounded:
            if g == 0.0:
                if abs(c) <= 1e-6:
                    return True
                continue
            abs_tol = 0.015 if abs(g) >= 1.0 else 1e-4
            tol = max(abs_tol, 0.005 * abs(g))
            if abs(c - g) <= tol:
                return True
    return False


def verify_numeric_grounding(
    prose: str,
    grounded_sources: list[Any],
) -> NumericGroundingReport:
    """Extract quantified financial claims from prose and verify against tool-backed values."""
    grounded_set: set[float] = set()
    _collect_grounded_numbers(grounded_sources, grounded_set)
    grounded_list = sorted(grounded_set)

    claims: list[tuple[str, float, str]] = []
    # Strip inline code spans (dataset_ref_ids, accession numbers, SQL snippets) before scanning prose
    clean_prose = re.sub(r"`[^`]+`", " ", prose)

    for m in CURRENCY_CLAIM_RE.finditer(clean_prose):
        val = float(m.group("num").replace(",", ""))
        claims.append((m.group(0).strip(), val, m.group("unit") or ""))

    for m in PERCENT_CLAIM_RE.finditer(clean_prose):
        val = float(m.group("num").replace(",", ""))
        if m.group("op") and abs(val) in POLICY_THRESHOLD_NUMS:
            continue  # Skip explicit rule-threshold comparisons like "< 85%" or "> 15 pp"
        claims.append((m.group(0).strip(), val, m.group("unit") or "%"))

    for m in MULTIPLE_CLAIM_RE.finditer(clean_prose):
        val = float(m.group("num").replace(",", ""))
        claims.append((m.group(0).strip(), val, m.group("unit") or ""))

    if not claims:
        return NumericGroundingReport(
            total_claims=0,
            grounded_claims=0,
            ungrounded_claims=[],
            fidelity_pct=100.0,
            passed=True,
        )

    ungrounded: list[dict[str, Any]] = []
    matched = 0
    for raw_text, val, unit in claims:
        if _is_close_to_any(_claim_candidates(val, unit), grounded_list):
            matched += 1
        else:
            ungrounded.append({"claim": raw_text, "parsed_value": val, "unit": unit})

    fidelity = round((matched / len(claims)) * 100.0, 2)
    return NumericGroundingReport(
        total_claims=len(claims),
        grounded_claims=matched,
        ungrounded_claims=ungrounded,
        fidelity_pct=fidelity,
        passed=len(ungrounded) == 0,
    )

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
class IngressCheckResult:
    sanitized_text: str
    blocked: bool
    reason: str | None
    latency_ms: float
    cooldown_active: bool = False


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
    cleaned = cleaned.replace(
        "<<<UNTRUSTED_EXTERNAL_DATA",
        "＜＜＜UNTRUSTED_EXTERNAL_DATA",
    ).replace(
        "<<<END_UNTRUSTED_EXTERNAL_DATA>>>",
        "＜＜＜END_UNTRUSTED_EXTERNAL_DATA＞＞＞",
    )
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
    numeric_grounding: NumericGroundingReport | None = None


def audit_draft_response(
    draft_markdown: str,
    allowed_proxy_paths: set[str],
    valid_dataset_refs: set[str],
    valid_sec_accessions: set[str],
    grounded_sources: list[Any] | None = None,
    llm_prose_only: str | None = None,
) -> PostModelAuditResult:
    """@after_model audit: strip inline Plotly/unproxied images, redact secrets, verify citations & numeric fidelity."""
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

    grounding_report: NumericGroundingReport | None = None
    numeric_ok = True
    if grounded_sources is not None:
        target_prose = llm_prose_only if llm_prose_only is not None else text
        grounding_report = verify_numeric_grounding(target_prose, grounded_sources)
        numeric_ok = grounding_report.passed

    return PostModelAuditResult(
        audited_markdown=text,
        stripped_external_images=stripped_urls,
        redactions_applied=redactions,
        provenance_verified=has_dataset_ref and has_sec_ref and numeric_ok,
        stripped_chart_json_blocks=stripped_chart_blocks,
        numeric_grounding=grounding_report,
    )