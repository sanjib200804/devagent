"""Skill discovery and on-demand loading."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class SkillInfo:
    name: str
    description: str
    path: Path


def discover_skills(workspace: Path) -> list[SkillInfo]:
    """Discover SKILL.md files in .opencode/skills and ~/.opencode/skills."""
    roots = [
        workspace / ".opencode" / "skills",
        Path.home() / ".opencode" / "skills",
    ]
    skills: list[SkillInfo] = []
    for root in roots:
        if not root.is_dir():
            continue
        for skill_md in root.glob("*/SKILL.md"):
            name = skill_md.parent.name
            first_line = ""
            for line in skill_md.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("---") and not stripped.startswith("#"):
                    first_line = stripped[:120]
                    break
            skills.append(SkillInfo(name=name, description=first_line, path=skill_md))
    return skills


def load_skill(skill: SkillInfo) -> str:
    """Load full skill instructions."""
    return skill.path.read_text(encoding="utf-8", errors="replace")
