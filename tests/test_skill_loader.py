"""Tests for local SHA-256 skill pinning, progressive disclosure, RBAC intersection, and compaction pinning."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from src.middleware.skill_loader import (
    RoleScopedSkillRegistry,
    SkillSecurityError,
    compact_messages_preserving_skills,
    generate_skills_lock,
    verify_skill_manifest,
)
from src.orchestrator.graph import HOST_BRANCH_RBAC


def _copy_skills(tmp_path: Path) -> tuple[Path, Path]:
    src_skills = Path(__file__).resolve().parent.parent / "skills"
    dst_skills = tmp_path / "skills"
    shutil.copytree(src_skills, dst_skills)
    lock_path = tmp_path / "skills.lock.json"
    generate_skills_lock(dst_skills, lock_path)
    return dst_skills, lock_path


def test_role_scoped_registry_loads_and_partitions(tmp_path: Path) -> None:
    skills_dir, lock_path = _copy_skills(tmp_path)
    reg = RoleScopedSkillRegistry(skills_dir, lock_path, HOST_BRANCH_RBAC)

    assert len(reg.skills) == 4
    assert [s["name"] for s in reg.get_tier1_index("sql_analyst")] == ["saas-gaap-sql-analytics"]
    assert [s["name"] for s in reg.get_tier1_index("web_researcher")] == ["sec-earnings-visual-research"]
    assert len(reg.get_tier1_index("synthesizer")) == 2


def test_one_byte_tamper_fails_closed(tmp_path: Path) -> None:
    skills_dir, lock_path = _copy_skills(tmp_path)
    target = skills_dir / "saas-gaap-sql-analytics" / "SKILL.md"
    target.write_text(target.read_text(encoding="utf-8") + " ", encoding="utf-8")

    with pytest.raises(SkillSecurityError, match="SHA-256 integrity mismatch"):
        verify_skill_manifest(skills_dir, lock_path)


def test_unlisted_or_executable_file_fails_closed(tmp_path: Path) -> None:
    skills_dir, lock_path = _copy_skills(tmp_path)
    evil = skills_dir / "saas-gaap-sql-analytics" / "evil.py"
    evil.write_text("print('pwned')", encoding="utf-8")

    with pytest.raises(SkillSecurityError, match="Forbidden or unexpected file extension"):
        verify_skill_manifest(skills_dir, lock_path)


def test_tier2_cross_branch_and_tier3_traversal_blocked(tmp_path: Path) -> None:
    skills_dir, lock_path = _copy_skills(tmp_path)
    reg = RoleScopedSkillRegistry(skills_dir, lock_path, HOST_BRANCH_RBAC)

    with pytest.raises(SkillSecurityError, match="scoped to"):
        reg.activate_tier2("saas-gaap-sql-analytics", "web_researcher")

    with pytest.raises(SkillSecurityError, match="Path traversal"):
        reg.read_tier3_reference("saas-gaap-sql-analytics", "sql_analyst", "../secret.txt")

    ok = reg.read_tier3_reference("saas-gaap-sql-analytics", "sql_analyst", "references/semantic_views.md")
    assert "sem_finance_v_mrr_movements" in ok["content"]


def test_compaction_preserves_pinned_skill_messages() -> None:
    msgs = [
        {"role": "system", "content": "Tier-2 SKILL.md rules", "pinned_skill": True},
        {"role": "user", "content": "turn 1"},
        {"role": "assistant", "content": "turn 2"},
        {"role": "user", "content": "turn 3"},
        {"role": "assistant", "content": "turn 4"},
        {"role": "user", "content": "turn 5"},
    ]
    compacted = compact_messages_preserving_skills(msgs, keep_recent=2)
    assert any(m.get("pinned_skill") for m in compacted)
    assert compacted[0]["content"] == "Tier-2 SKILL.md rules"
