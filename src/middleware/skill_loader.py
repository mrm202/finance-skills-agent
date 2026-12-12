"""Local, SHA-256 hash-pinned, role-scoped Agent Skills loader and progressive disclosure engine."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator


ALLOWED_SKILL_EXTENSIONS = {".md", ".json", ".yaml", ".yml"}
FORBIDDEN_EXECUTABLE_EXTENSIONS = {".py", ".sh", ".ps1", ".bat", ".cmd", ".exe", ".dll", ".so"}
SKILL_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)
REF_LINK_RE = re.compile(r"\b((?:references|assets)/[A-Za-z0-9_.-]+)")


class SkillSecurityError(RuntimeError):
    """Raised on SHA-256 mismatch, unlisted file, path traversal, or forbidden file extension."""


class SkillValidationError(ValueError):
    """Raised when a SKILL.md violates agentskills.io or hygiene constraints."""


class SkillMetadata(BaseModel):
    """Validated YAML frontmatter contract for an Agent Skill."""

    name: str
    description: str = Field(..., min_length=10, max_length=500)
    license: str = "Apache-2.0"
    compatibility: str = ""
    branch_scope: str
    version: str
    owner: str
    include_tools: tuple[str, ...] = ()

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        if not SKILL_NAME_RE.match(v):
            raise SkillValidationError(f"Invalid skill name '{v}': must be <=64 lowercase [a-z0-9-]")
        return v


class LoadedSkill(BaseModel):
    """In-memory representation of a verified local Agent Skill."""

    metadata: SkillMetadata
    skill_dir: Path
    skill_md_path: Path
    body_markdown: str
    sha256: str
    line_count: int
    tier1_tokens_est: int
    tier2_tokens_est: int


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _iter_skill_files(skills_dir: Path) -> list[Path]:
    if not skills_dir.exists() or not skills_dir.is_dir():
        raise SkillSecurityError(f"Skills directory missing: {skills_dir}")
    files: list[Path] = []
    for p in sorted(skills_dir.rglob("*")):
        if p.is_symlink():
            raise SkillSecurityError(f"Symlinks are forbidden inside skills/: {p}")
        if p.is_file():
            if p.suffix.lower() in FORBIDDEN_EXECUTABLE_EXTENSIONS or p.suffix.lower() not in ALLOWED_SKILL_EXTENSIONS:
                raise SkillSecurityError(f"Forbidden or unexpected file extension in skills/: {p.name}")
            files.append(p)
    return files


def generate_skills_lock(skills_dir: Path, lock_path: Path) -> dict[str, str]:
    """Generate deterministic relative-path -> SHA-256 manifest for skills/."""
    manifest: dict[str, str] = {}
    for file_path in _iter_skill_files(skills_dir):
        rel = file_path.relative_to(skills_dir).as_posix()
        manifest[rel] = _sha256_file(file_path)
    lock_payload = {"algorithm": "sha256", "files": manifest}
    lock_path.write_text(json.dumps(lock_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def verify_skill_manifest(skills_dir: Path, lock_path: Path) -> dict[str, str]:
    """Fail closed if any file under skills/ is modified, added, or missing vs skills.lock.json."""
    if not lock_path.exists():
        raise SkillSecurityError(f"Missing skills lockfile: {lock_path}")
    try:
        raw = json.loads(lock_path.read_text(encoding="utf-8"))
        expected: dict[str, str] = raw["files"]
    except Exception as exc:
        raise SkillSecurityError(f"Malformed skills.lock.json: {exc}") from exc

    actual_files = {p.relative_to(skills_dir).as_posix(): p for p in _iter_skill_files(skills_dir)}

    missing = set(expected.keys()) - set(actual_files.keys())
    unlisted = set(actual_files.keys()) - set(expected.keys())
    if missing:
        raise SkillSecurityError(f"Missing locked skill files: {sorted(missing)}")
    if unlisted:
        raise SkillSecurityError(f"Unlisted skill files detected (fail-closed): {sorted(unlisted)}")

    for rel, path in actual_files.items():
        digest = _sha256_file(path)
        if digest != expected[rel]:
            raise SkillSecurityError(
                f"SHA-256 integrity mismatch on '{rel}': expected {expected[rel][:12]}..., got {digest[:12]}..."
            )
    return expected


def parse_and_validate_skill(skill_dir: Path, expected_sha256: str) -> LoadedSkill:
    """Parse SKILL.md frontmatter and enforce agentskills.io + SkillReducer hygiene rules."""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        raise SkillValidationError(f"Missing SKILL.md in {skill_dir}")

    raw_text = skill_md.read_text(encoding="utf-8")
    lines = raw_text.splitlines()
    if len(lines) > 200:
        raise SkillValidationError(f"{skill_md} exceeds 200-line hygiene cap ({len(lines)} lines)")

    match = FRONTMATTER_RE.match(raw_text)
    if not match:
        raise SkillValidationError(f"{skill_md} missing valid YAML frontmatter")

    frontmatter_raw, body = match.groups()
    data = yaml.safe_load(frontmatter_raw) or {}
    meta_dict = data.get("metadata") or {}
    include_raw = str(meta_dict.get("include_tools", "")).strip()
    include_tools = tuple(t for t in include_raw.split() if t)

    metadata = SkillMetadata(
        name=data.get("name", ""),
        description=data.get("description", ""),
        license=data.get("license", "Apache-2.0"),
        compatibility=data.get("compatibility", ""),
        branch_scope=str(meta_dict.get("branch_scope", "")),
        version=str(meta_dict.get("version", "")),
        owner=str(meta_dict.get("owner", "")),
        include_tools=include_tools,
    )

    if metadata.name != skill_dir.name:
        raise SkillValidationError(
            f"Skill name '{metadata.name}' must match directory name '{skill_dir.name}'"
        )
    if "Do NOT" not in metadata.description:
        raise SkillValidationError(
            f"Skill '{metadata.name}' description must contain explicit 'Do NOT' negative triggers"
        )
    if re.search(r"(?:^|[/\\])\.\.(?:[/\\]|$)", body) or "C:\\" in body or "/Users/" in body or "/home/" in body:
        raise SkillSecurityError(f"Absolute or traversal path found inside {skill_md}")

    # Verify all referenced Tier-3 files are 1-level-deep and exist
    for ref_rel in REF_LINK_RE.findall(body):
        target = (skill_dir / ref_rel).resolve()
        if not target.is_relative_to(skill_dir.resolve()) or not target.exists():
            raise SkillSecurityError(f"Invalid or missing Tier-3 reference '{ref_rel}' in {metadata.name}")

    tier1_text = f"{metadata.name}: {metadata.description}"
    return LoadedSkill(
        metadata=metadata,
        skill_dir=skill_dir,
        skill_md_path=skill_md,
        body_markdown=body.strip(),
        sha256=expected_sha256,
        line_count=len(lines),
        tier1_tokens_est=_estimate_tokens(tier1_text),
        tier2_tokens_est=_estimate_tokens(body),
    )


class RoleScopedSkillRegistry:
    """Verified, role-partitioned Agent Skill loader with progressive disclosure."""

    def __init__(
        self,
        skills_dir: Path,
        lock_path: Path,
        branch_tool_rbac: dict[str, frozenset[str]],
    ) -> None:
        self.skills_dir = skills_dir.resolve()
        self.lock_path = lock_path.resolve()
        self.branch_tool_rbac = branch_tool_rbac
        self._manifest = verify_skill_manifest(self.skills_dir, self.lock_path)
        self._skills: dict[str, LoadedSkill] = {}
        for child in sorted(self.skills_dir.iterdir()):
            if child.is_dir():
                rel_md = f"{child.name}/SKILL.md"
                skill = parse_and_validate_skill(child, self._manifest[rel_md])
                self._skills[skill.metadata.name] = skill

    @property
    def skills(self) -> dict[str, LoadedSkill]:
        return dict(self._skills)

    def get_branch_skills(self, branch_scope: str) -> list[LoadedSkill]:
        """Return strictly the 1-2 skills partitioned to this specialist branch."""
        return [s for s in self._skills.values() if s.metadata.branch_scope == branch_scope]

    def get_tier1_index(self, branch_scope: str) -> list[dict[str, Any]]:
        """Tier 1 (Discovery): minimal name + description metadata only."""
        return [
            {
                "name": s.metadata.name,
                "description": s.metadata.description,
                "sha256": s.sha256,
                "tier1_tokens_est": s.tier1_tokens_est,
            }
            for s in self.get_branch_skills(branch_scope)
        ]

    def activate_tier2(self, skill_name: str, branch_scope: str) -> dict[str, Any]:
        """Tier 2 (Activation): re-verify SHA-256 at load time and intersect tools with host RBAC."""
        verify_skill_manifest(self.skills_dir, self.lock_path)
        skill = self._skills.get(skill_name)
        if not skill:
            raise SkillSecurityError(f"Unknown skill '{skill_name}'")
        if skill.metadata.branch_scope != branch_scope:
            raise SkillSecurityError(
                f"Skill '{skill_name}' is scoped to '{skill.metadata.branch_scope}', not '{branch_scope}'"
            )
        host_allowed = self.branch_tool_rbac.get(branch_scope, frozenset())
        # Deterministic intersection: Markdown include_tools can narrow, never escalate.
        effective_tools = sorted(host_allowed.intersection(skill.metadata.include_tools))
        return {
            "skill_name": skill.metadata.name,
            "version": skill.metadata.version,
            "sha256": skill.sha256,
            "branch_scope": branch_scope,
            "effective_tools": effective_tools,
            "body_markdown": skill.body_markdown,
            "tokens_injected": skill.tier2_tokens_est,
            "pinned": True,
        }

    def read_tier3_reference(self, skill_name: str, branch_scope: str, rel_path: str) -> dict[str, Any]:
        """Tier 3 (Execution): load a single one-level-deep reference or asset file safely."""
        verify_skill_manifest(self.skills_dir, self.lock_path)
        skill = self._skills.get(skill_name)
        if not skill or skill.metadata.branch_scope != branch_scope:
            raise SkillSecurityError(f"Unauthorized Tier-3 read on '{skill_name}' from '{branch_scope}'")

        if ".." in rel_path or rel_path.startswith("/") or "\\" in rel_path:
            raise SkillSecurityError(f"Path traversal blocked in Tier-3 reference: '{rel_path}'")

        parts = rel_path.split("/")
        if len(parts) != 2 or parts[0] not in {"references", "assets"}:
            raise SkillSecurityError(
                f"Only one-level-deep references/ or assets/ reads are allowed, got '{rel_path}'"
            )

        resolved = (skill.skill_dir / rel_path).resolve()
        if not resolved.is_relative_to(skill.skill_dir.resolve()) or not resolved.is_file():
            raise SkillSecurityError(f"Missing Tier-3 file '{rel_path}' in '{skill_name}'")

        content = resolved.read_text(encoding="utf-8")
        return {
            "skill_name": skill_name,
            "rel_path": rel_path,
            "sha256": self._manifest[f"{skill_name}/{rel_path}"],
            "content": content,
            "tokens_injected": _estimate_tokens(content),
        }


def compact_messages_preserving_skills(
    messages: list[dict[str, Any]],
    keep_recent: int = 4,
) -> list[dict[str, Any]]:
    """Simulate SummarizationMiddleware compaction while pinning active skill instructions.

    Prevents silent eviction of Tier-2 SKILL.md tool/policy rules in long threads.
    """
    if len(messages) <= keep_recent:
        return list(messages)

    pinned = [m for m in messages[:-keep_recent] if m.get("pinned_skill")]
    dropped = [m for m in messages[:-keep_recent] if not m.get("pinned_skill")]
    summary_msg = {
        "role": "system",
        "content": f"[Compacted {len(dropped)} earlier turns; {len(pinned)} active skill instructions pinned]",
    }
    return [*pinned, summary_msg, *messages[-keep_recent:]]
