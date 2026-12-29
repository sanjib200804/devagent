"""Tool registry builder."""

from devagent.tools.base import BaseTool, DiscoverToolsTool, ToolContext, ToolOutput, ToolRegistry
from devagent.tools.browser import BrowserInspectTool
from devagent.tools.context import SearchCodeTool
from devagent.tools.filesystem import (
    CreateDirectoryTool,
    CreateFileTool,
    DeleteFileTool,
    EditFileLinesTool,
    EditFileTool,
    GetFileMetadataTool,
    ListDirectoryTool,
    MoveFileTool,
    ReadFileTool,
    SearchContentTool,
    SearchFilesTool,
    WriteFileTool,
)
from devagent.tools.git_tools import (
    GitBranchTool,
    GitCommitTool,
    GitDiffTool,
    GitLogTool,
    GitRestoreTool,
    GitShowTool,
    GitStatusTool,
)
from devagent.tools.intelligence import (
    BuildRepoMapTool,
    DetectFrameworkTool,
    DetectProjectTypeTool,
    FindReferencesTool,
    InspectConfigurationTool,
    InspectDependenciesTool,
    InspectImportsTool,
    InspectProjectStructureTool,
    InspectSymbolsTool,
)
from devagent.tools.lsp import LspDiagnosticsTool
from devagent.tools.patch import ApplyPatchTool
from devagent.tools.skill_tool import InstallSkillTool, LoadSkillTool
from devagent.tools.terminal import (
    ExecuteBuildTool,
    ExecuteCommandTool,
    ExecuteLinterTool,
    ExecutePythonTool,
    ExecuteTestsTool,
    ExecuteTypecheckTool,
    InspectProcessTool,
    StartBackgroundProcessTool,
    TerminateProcessTool,
)
from devagent.tools.todo import TodoWriteTool
from devagent.tools.web import FetchUrlTool, WebSearchTool


def build_default_registry() -> ToolRegistry:
    """Create a ToolRegistry populated with all built-in tools."""
    reg = ToolRegistry()
    for tool_cls in (
        ReadFileTool,
        SearchCodeTool,
        WriteFileTool,
        CreateFileTool,
        CreateDirectoryTool,
        EditFileTool,
        EditFileLinesTool,
        DeleteFileTool,
        MoveFileTool,
        ListDirectoryTool,
        SearchFilesTool,
        SearchContentTool,
        GetFileMetadataTool,
        ExecuteCommandTool,
        ExecutePythonTool,
        ExecuteTestsTool,
        ExecuteLinterTool,
        ExecuteTypecheckTool,
        ExecuteBuildTool,
        InspectProcessTool,
        StartBackgroundProcessTool,
        TerminateProcessTool,
        GitStatusTool,
        GitDiffTool,
        GitLogTool,
        GitBranchTool,
        GitShowTool,
        GitCommitTool,
        GitRestoreTool,
        DetectProjectTypeTool,
        BuildRepoMapTool,
        DetectFrameworkTool,
        InspectDependenciesTool,
        InspectImportsTool,
        InspectSymbolsTool,
        InspectProjectStructureTool,
        InspectConfigurationTool,
        FindReferencesTool,
        InstallSkillTool,
        LoadSkillTool,
        ApplyPatchTool,
        LspDiagnosticsTool,
        FetchUrlTool,
        WebSearchTool,
        BrowserInspectTool,
        TodoWriteTool,
    ):
        reg.register(tool_cls())
    reg.register(DiscoverToolsTool(reg))
    return reg


__all__ = ["BaseTool", "ToolContext", "ToolOutput", "ToolRegistry", "build_default_registry"]
