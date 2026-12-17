"""Skill discovery and on-demand loading."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class SkillInfo:
    name: str
    description: str
    path: Path | None = None
    builtin_content: str | None = None
    allowed_tools: list[str] = field(default_factory=list)


DEFAULT_SKILLS: dict[str, tuple[str, str]] = {
    "ui-design": (
        "UI/UX design, Tailwind/CSS styling, responsive layouts, and accessibility.",
        "# UI Design Skill\n- Use consistent spacing, accessible contrast, and responsive layouts.\n- Prefer reusable components and clean visual hierarchy.\n",
    ),
    "fullstack-dev": (
        "Full-stack API + frontend integration, validation, and error handling.",
        "# Full-Stack Dev Skill\n- Validate all API inputs and handle errors explicitly.\n- Keep frontend state, API calls, and UI components cleanly separated.\n",
    ),
    "testing-qa": (
        "Writing unit, integration, and regression tests before concluding.",
        "# Testing & QA Skill\n- Always run the project test suite and linter after edits.\n- Add regression tests for every bugfix.\n",
    ),
}


def discover_skills(workspace: Path) -> list[SkillInfo]:
    """Discover built-in skills plus SKILL.md files in .devagent/skills and ~/.devagent/skills."""
    skills: list[SkillInfo] = [
        SkillInfo(name=name, description=desc, builtin_content=body)
        for name, (desc, body) in DEFAULT_SKILLS.items()
    ]
    roots = [
        workspace / ".devagent" / "skills",
        Path.home() / ".devagent" / "skills",
    ]
    for root in roots:
        if not root.is_dir():
            continue
        for skill_md in root.glob("*/SKILL.md"):
            name = skill_md.parent.name
            description = ""
            allowed_tools: list[str] = []
            raw = skill_md.read_text(encoding="utf-8", errors="replace")
            if raw.startswith("---"):
                parts = raw.split("---", 2)
                if len(parts) == 3:
                    meta = yaml.safe_load(parts[1]) or {}
                    if isinstance(meta, dict):
                        name = str(meta.get("name", name))
                        description = str(meta.get("description", ""))
                        at = meta.get("allowed-tools") or meta.get("allowed_tools") or []
                        if isinstance(at, list):
                            allowed_tools = [str(x) for x in at]
            if not description:
                for line in raw.splitlines():
                    stripped = line.strip()
                    if stripped and not stripped.startswith("---") and not stripped.startswith("#"):
                        description = stripped[:120]
                        break
            skills.append(
                SkillInfo(
                    name=name,
                    description=description,
                    path=skill_md,
                    allowed_tools=allowed_tools,
                )
            )
    return skills


def load_skill(skill: SkillInfo) -> str:
    """Load full skill instructions."""
    if skill.builtin_content is not None:
        return skill.builtin_content
    if skill.path is not None:
        return skill.path.read_text(encoding="utf-8", errors="replace")
    return ""
