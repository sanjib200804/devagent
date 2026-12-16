"""Tool registry builder."""

from opencode.tools.base import BaseTool, ToolContext, ToolOutput, ToolRegistry
from opencode.tools.filesystem import (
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
from opencode.tools.git_tools import (
    GitBranchTool,
    GitCommitTool,
    GitDiffTool,
    GitLogTool,
    GitRestoreTool,
    GitShowTool,
    GitStatusTool,
)
from opencode.tools.intelligence import (
    DetectFrameworkTool,
    DetectProjectTypeTool,
    InspectConfigurationTool,
    InspectDependenciesTool,
    InspectImportsTool,
    InspectProjectStructureTool,
    InspectSymbolsTool,
)
from opencode.tools.terminal import (
    ExecuteBuildTool,
    ExecuteCommandTool,
    ExecuteLinterTool,
    ExecutePythonTool,
    ExecuteTestsTool,
    ExecuteTypecheckTool,
    InspectProcessTool,
    TerminateProcessTool,
)
from opencode.tools.web import FetchUrlTool, WebSearchTool


def build_default_registry() -> ToolRegistry:
    """Create a ToolRegistry populated with all built-in tools."""
    reg = ToolRegistry()
    for tool_cls in (
        ReadFileTool,
        WriteFileTool,
        CreateFileTool,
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
        TerminateProcessTool,
        GitStatusTool,
        GitDiffTool,
        GitLogTool,
        GitBranchTool,
        GitShowTool,
        GitCommitTool,
        GitRestoreTool,
        DetectProjectTypeTool,
        DetectFrameworkTool,
        InspectDependenciesTool,
        InspectImportsTool,
        InspectSymbolsTool,
        InspectProjectStructureTool,
        InspectConfigurationTool,
        FetchUrlTool,
        WebSearchTool,
    ):
        reg.register(tool_cls())
    return reg


__all__ = ["BaseTool", "ToolContext", "ToolOutput", "ToolRegistry", "build_default_registry"]
