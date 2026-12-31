"""Prevent shell/file-tool confusion before prompting or executing commands."""

from unittest.mock import AsyncMock, patch

import pytest

from devagent.engine.agent import AgentEngine
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


@pytest.mark.parametrize(("pwsh", "command", "expected"), [
    (None, "cd coffee && npx create-react-app . --template typescript 2>&1 | tail -20",
     ("Windows PowerShell 5.1", "Select-Object -Last 20")),
    (None, "cd coffee; npx create-react-app . --template typescript 2>&1 | tail -30",
     ("Select-Object -Last 30",)),
    (None, "npm test || npm run build", ("Windows PowerShell 5.1",)),
    ("pwsh.exe", "npm test && npm run build | head -n 5", ("Select-Object -First 5",)),
    ("pwsh.exe", "npm test && npm run build", ()),
    (None, """node -e "console.log('a && b | tail -20')" # ||""", ()),
    (None, "Set-Location -LiteralPath 'coffee' -ErrorAction Stop; npm test 2>&1 | Select-Object -Last 20", ()),
    (None, "Set-Location -LiteralPath 'coffee' -ErrorAction Stop; if (-not (Test-Path './taskmanager')) "
           "{ mkdir taskmanager } ; Get-ChildItem ./taskmanager", ("create_directory", "workspace root")),
    (None, "cd coffee; New-Item -ItemType Directory -Path 'taskmanager'", ("create_directory",)),
    (None, "pushd coffee; MD taskmanager", ("create_directory",)),
    (None, "Set-Location 'coffee'; node -e \"console.log('mkdir taskmanager')\" # ; mkdir test", ()),
    (None, "if (-not (Test-Path './taskmanager')) { mkdir taskmanager }; Get-ChildItem ./taskmanager", ()),
])
async def test_powershell_compatibility_before_approval(tmp_path, pwsh, command, expected):
    approval = AsyncMock(return_value=True)
    ctx = ToolContext(tmp_path, PermissionManager(approval_callback=approval))
    registry = build_default_registry()
    with (
        patch("devagent.tools.terminal.sys.platform", "win32"),
        patch("devagent.tools.terminal.shutil.which", side_effect={"pwsh": pwsh}.get),
        patch("devagent.tools.terminal._run_shell", new_callable=AsyncMock, return_value=(0, "ok")) as run,
    ):
        output = await registry.execute("execute_command", {"command": command}, ctx)
    assert output.is_error == bool(expected)
    for hint in expected:
        assert hint in output.content
    assert approval.await_count == run.await_count == int(not expected)


@pytest.mark.parametrize("command", [
    r"ls -la E:\New folder (2)\react_project\src",
    r"Get-ChildItem -Path E:\New folder (2)\react_project\src",
    r"dir E:\New folder (2)\react_project\src",
    r"mkdir E:\New folder (2)\react_project\src\components",
    r'''powershell -Command "mkdir E:\New folder (2)\react_project\src\components"''',
    r'''powershell "New-Item -ItemType Directory -Path 'E:\New folder (2)\react_project\src\components'"''',
])
async def test_shell_file_operations_never_prompt_or_spawn(tmp_path, command):
    approval = AsyncMock(return_value=True)
    ctx = ToolContext(tmp_path, PermissionManager(approval_callback=approval))
    with (patch("devagent.tools.terminal.sys.platform", "win32"),
          patch("devagent.tools.terminal._run_shell", new_callable=AsyncMock, return_value=(1, "PowerShell error")) as run):
        output = await build_default_registry().execute("execute_command", {"command": command}, ctx)
    assert output.is_error
    assert "list_directory" in output.content or "create_directory" in output.content
    approval.assert_not_awaited()
    run.assert_not_awaited()


@pytest.mark.parametrize(("prompt", "target"), [
    ("Create a folder named taskmanager in the workspace root", "taskmanager"),
    ("Create a React app in /taskmanager folder in the root", "/taskmanager"),
    ("Create the taskmanager directory at the project root", "./taskmanager"),
])
async def test_root_folder_request_rejects_nested_targets_before_approval(tmp_path, prompt, target):
    (tmp_path / "coffee").mkdir()
    approval = AsyncMock(return_value=True)
    provider = MockProvider([
        LLMResponse(tool_calls=[ToolCall(id="shell", name="execute_command", arguments={
            "command": "Set-Location -LiteralPath 'coffee' -ErrorAction Stop; "
                       "if (-not (Test-Path './taskmanager')) { mkdir taskmanager }; Get-ChildItem ./taskmanager",
        })]),
        LLMResponse(tool_calls=[ToolCall(id="nested", name="create_directory",
                                        arguments={"path": "coffee/taskmanager"})]),
        LLMResponse(tool_calls=[ToolCall(id="root", name="create_directory", arguments={"path": target})]),
        LLMResponse(content="Created taskmanager."),
    ])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(approval_callback=approval)))
    with (patch("devagent.tools.terminal.sys.platform", "win32"),
          patch("devagent.tools.terminal._run_shell", new_callable=AsyncMock) as run):
        result = await engine.run(prompt)
    assert result.status == "completed"
    run.assert_not_awaited()
    assert [call.args[2] for call in approval.await_args_list] == [target.removeprefix("/")]
    assert (tmp_path / "taskmanager").is_dir()
    assert not (tmp_path / "coffee" / "taskmanager").exists()
    assert "create_directory(path='taskmanager')" in provider.calls[1][-1].content


async def test_root_folder_request_does_not_affect_later_nested_request(tmp_path):
    provider = MockProvider([
        LLMResponse(tool_calls=[ToolCall(id="first", name="create_directory", arguments={"path": "taskmanager"})]),
        LLMResponse(content="Created."),
        LLMResponse(tool_calls=[ToolCall(id="second", name="create_directory", arguments={"path": "coffee/taskmanager"})]),
        LLMResponse(content="Created."),
    ])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(auto_approve_all=True)))
    await engine.run("Create the taskmanager folder at the workspace root")
    result = await engine.run("Create a taskmanager folder inside coffee")
    assert result.status == "completed"
    assert (tmp_path / "coffee" / "taskmanager").is_dir()


async def test_directory_tool_handles_spaces_and_parentheses(tmp_path):
    workspace = tmp_path / "New folder (2)" / "react_project"
    workspace.mkdir(parents=True)
    ctx = ToolContext(workspace, PermissionManager(auto_approve_all=True))
    registry = build_default_registry()
    result = await registry.execute("create_directory", {"path": "src/components"}, ctx)
    assert not result.is_error, result.content
    assert (workspace / "src" / "components").is_dir()
    listing = await registry.execute("list_directory", {"path": "src"}, ctx)
    assert not listing.is_error
    assert "components" in listing.content
    denied = await registry.execute("create_directory", {"path": "../escape"}, ctx)
    assert denied.is_error


async def test_failed_command_is_not_reapproved_until_files_change(tmp_path):
    approval = AsyncMock(return_value=True)
    ctx = ToolContext(tmp_path, PermissionManager(approval_callback=approval))
    registry = build_default_registry()
    with patch("devagent.tools.terminal._run_shell", new_callable=AsyncMock, return_value=(1, "build failed")) as run:
        await registry.execute("execute_command", {"command": "npm run build"}, ctx)
        repeated = await registry.execute("execute_command", {"command": "npm run build"}, ctx)
        assert repeated.is_error
        assert run.await_count == 1
        assert approval.await_count == 1
        await registry.execute("write_file", {"path": "src/App.jsx", "content": "export default function App() {}"}, ctx)
        await registry.execute("execute_command", {"command": "npm run build"}, ctx)
        assert run.await_count == 2


async def test_unknown_mkdir_teaches_the_real_tool(tmp_path):
    result = await build_default_registry().execute("mkdir", {"path": "src/components"},
                                                   ToolContext(tmp_path, PermissionManager()))
    assert result.is_error
    assert "create_directory" in result.content


async def test_corrected_file_tool_completes_without_shell_approval(tmp_path):
    approval = AsyncMock(return_value=True)
    provider = MockProvider([
        LLMResponse(tool_calls=[ToolCall(id="bad", name="execute_command", arguments={"command": "ls -la src"})]),
        LLMResponse(tool_calls=[ToolCall(id="list", name="list_directory", arguments={"path": "."})]),
        LLMResponse(content="Inspected the workspace."),
    ])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(approval_callback=approval)))
    with patch("devagent.tools.terminal._run_shell", new_callable=AsyncMock, return_value=(1, "bad shell")) as run:
        result = await engine.run("Inspect the project")
    assert result.status == "completed"
    approval.assert_not_awaited()
    run.assert_not_awaited()


async def test_dependency_install_allows_build_retry(tmp_path):
    ctx = ToolContext(tmp_path, PermissionManager(auto_approve_all=True))
    registry = build_default_registry()
    with patch("devagent.tools.terminal._run_shell", new_callable=AsyncMock,
               side_effect=[(1, "missing dependency"), (0, "installed"), (0, "built")]) as run:
        await registry.execute("execute_command", {"command": "npm run build"}, ctx)
        await registry.execute("execute_command", {"command": "npm install"}, ctx)
        result = await registry.execute("execute_command", {"command": "npm run build"}, ctx)
    assert not result.is_error
    assert run.await_count == 3


@pytest.mark.parametrize("quoted", [False, True])
async def test_unquoted_workspace_path_is_caught_before_approval(tmp_path, quoted):
    workspace = tmp_path / "New folder (2)" / "react_project"
    workspace.mkdir(parents=True)
    approval = AsyncMock(return_value=True)
    ctx = ToolContext(workspace, PermissionManager(approval_callback=approval))
    path = f"'{workspace}'" if quoted else str(workspace)
    with (patch("devagent.tools.terminal.sys.platform", "win32"),
          patch("devagent.tools.terminal._run_shell", new_callable=AsyncMock, return_value=(0, "built")) as run):
        result = await build_default_registry().execute("execute_command", {"command": f"npm --prefix {path} run build"}, ctx)
    assert result.is_error is not quoted
    assert run.await_count == int(quoted)
    assert approval.await_count == int(quoted)


async def test_directory_creation_obeys_permission_and_worker_scope(tmp_path):
    registry = build_default_registry()
    read_only = ToolContext(tmp_path, PermissionManager(sandbox_mode="read-only", auto_approve_all=True))
    result = await registry.execute("create_directory", {"path": "src"}, read_only)
    assert result.is_error
    assert not (tmp_path / "src").exists()
    worker = ToolContext(tmp_path, PermissionManager(auto_approve_all=True), owned_files=("src/owned",))
    result = await registry.execute("create_directory", {"path": "src/not-owned"}, worker)
    assert result.is_error
    result = await registry.execute("create_directory", {"path": "src/owned"}, worker)
    assert not result.is_error


async def test_new_user_request_resets_failed_command_cache(tmp_path):
    command = ToolCall(id="build", name="execute_command", arguments={"command": "npm run build"})
    provider = MockProvider([LLMResponse(tool_calls=[command]), LLMResponse(content="Failed"),
                             LLMResponse(tool_calls=[command]), LLMResponse(content="Fixed")])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(auto_approve_all=True)))
    with patch("devagent.tools.terminal._run_shell", new_callable=AsyncMock,
               side_effect=[(1, "failed"), (0, "built")]) as run:
        first = await engine.run("Build")
        second = await engine.run("I fixed it externally; retry")
    assert first.status == "failed"
    assert second.status == "completed"
    assert run.await_count == 2
