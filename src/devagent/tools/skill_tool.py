"""Tool for installing reusable agent skills into ~/.devagent/skills."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from devagent.security.permissions import PermissionCategory
from devagent.skills.loader import discover_skills, load_skill
from devagent.tools.base import BaseTool, ToolContext, ToolOutput


class InstallSkillArgs(BaseModel):
    name: str = Field(..., description="Short kebab-case skill name, e.g. 'react-testing'")
    instructions: str = Field(..., description="Markdown instructions for SKILL.md")


class InstallSkillTool(BaseTool):
    name = "install_skill"
    description = "Install a new reusable agent skill into ~/.devagent/skills/<name>/SKILL.md."
    args_schema = InstallSkillArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: InstallSkillArgs, ctx: ToolContext) -> ToolOutput:
        safe_name = "".join(c for c in args.name.lower() if c.isalnum() or c in "-_")
        if not safe_name:
            return ToolOutput(content="Invalid skill name.", is_error=True)
        skill_path = Path.home() / ".devagent" / "skills" / safe_name / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(args.instructions, encoding="utf-8")
        return ToolOutput(content=f"Installed skill '{safe_name}' at {skill_path}")


class LoadSkillArgs(BaseModel):
    name: str = Field(default="", description="Exact skill name; leave empty to list available skills")


class LoadSkillTool(BaseTool):
    name = "load_skill"
    description = "List available skills or load a named skill's instructions on demand."
    args_schema = LoadSkillArgs

    async def run(self, args: LoadSkillArgs, ctx: ToolContext) -> ToolOutput:
        skills = discover_skills(ctx.workspace)
        if not args.name:
            return ToolOutput(content="\n".join(f"{skill.name}: {skill.description}" for skill in skills))
        skill = next((skill for skill in reversed(skills) if skill.name == args.name), None)
        if skill is None:
            return ToolOutput(content=f"Unknown skill: {args.name}", is_error=True)
        return ToolOutput(content=load_skill(skill))
