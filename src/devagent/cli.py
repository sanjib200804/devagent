"""devagent CLI entrypoint, interactive REPL, and slash commands."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import typer
import yaml
from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings

from devagent.engine.agent import AgentCallbacks, AgentEngine, AgentMode
from devagent.engine.subagents import SPECIALIST_ROLES
from devagent.engine.tracer import ExecutionTracer
from devagent.hooks.runner import HookRunner
from devagent.mcp.client import MCPClient
from devagent.memory.checkpoints import CheckpointManager
from devagent.memory.sessions import SessionStore
from devagent.providers.config import ModelConfig, devagentConfig, load_config, route_model_for_role
from devagent.providers.litellm_adapter import BaseProvider, FallbackProvider, LiteLLMAdapter
from devagent.providers.registry import SUPPORTED_PROVIDERS
from devagent.security.boundaries import redact_secrets
from devagent.security.os_sandbox import is_sandbox_supported, sandbox_status
from devagent.security.permissions import PermissionManager
from devagent.skills.loader import discover_skills
from devagent.tools import ToolContext, build_default_registry
from devagent.tools.git_tools import run_git
from devagent.tools.subagent_tool import DelegateSubagentTool, OrchestrateTasksTool
from devagent.ui.terminal import (
    COMMAND_DESCRIPTIONS,
    PROMPT_STYLE,
    TerminalUI,
    console,
    prompt_message,
    prompt_toolbar,
    render_banner,
    render_diff_preview,
    render_help,
    render_usage,
)

app = typer.Typer(add_completion=False, help="devagent CLI — Autonomous Coding Agent")

SLASH_COMMANDS = [
    "/help",
    "/init",
    "/model",
    "/models",
    "/provider",
    "/config",
    "/plan",
    "/execute",
    "/compact",
    "/context",
    "/doctor",
    "/vim",
    "/clear",
    "/resume",
    "/permissions",
    "/agents",
    "/skills",
    "/install",
    "/mcp",
    "/swarm",
    "/memory",
    "/cost",
    "/diff",
    "/undo",
    "/rewind",
    "/exit",
]


def _write_default_config(workspace: Path) -> Path:
    cfg_path = workspace / ".devagent" / "config.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if not cfg_path.exists():
        cfg_path.write_text(
            """default_model: claude
models:
  claude:
    provider: anthropic
    model: claude-sonnet-4-20250514
    api_key: ${ANTHROPIC_API_KEY}
  gemini:
    provider: gemini
    model: gemini-2.5-flash
    api_key: ${GEMINI_API_KEY}
  openai:
    provider: openai
    model: gpt-4o
    api_key: ${OPENAI_API_KEY}
""",
            encoding="utf-8",
        )
    return cfg_path


def _save_model_config(
    alias: str,
    mcfg: ModelConfig,
    set_default: bool = True,
    cfg_path: Path | None = None,
) -> Path:
    """Persist a model entry into user config (~/.devagent/config.yaml) without losing other entries."""
    target = cfg_path or (Path.home() / ".devagent" / "config.yaml")
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) if target.is_file() else {}
    raw = raw if isinstance(raw, dict) else {}
    raw.setdefault("models", {})[alias] = mcfg.model_dump(exclude_none=True)
    if set_default or not raw.get("default_model"):
        raw["default_model"] = alias
    target.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return target


def _switch_active_model(engine: AgentEngine, alias: str, mcfg: ModelConfig) -> None:
    """Swap active engine, context window, and subagent tool providers."""
    new_provider = LiteLLMAdapter(mcfg)
    engine.provider = new_provider
    engine.context_mgr.max_context_tokens = new_provider.capabilities.context_window
    for tool_name in ("delegate_subagent", "orchestrate_tasks"):
        tool_obj = engine.registry.get(tool_name)
        if tool_obj is not None and hasattr(tool_obj, "set_provider"):
            tool_obj.set_provider(new_provider)


async def _swarm_git_error(workspace: Path) -> str | None:
    """Check the prerequisites for isolated worker worktrees without modifying the project."""
    try:
        code, inside = await run_git(["rev-parse", "--is-inside-work-tree"], workspace)
        if code or inside != "true":
            return (
                "/swarm requires a Git repository. Open DevAgent inside a repository or run "
                f"git init in {workspace} and make an initial commit first."
            )
        code, _ = await run_git(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], workspace)
        if code:
            return "/swarm requires an initial commit. Commit your project files before retrying."
    except FileNotFoundError:
        return "/swarm requires Git. Install Git and make sure it is available on PATH."
    except OSError as exc:
        return f"Could not check Git for /swarm: {exc}"
    return None


async def _handle_slash_command(
    cmd_line: str,
    engine: AgentEngine,
    cfg: devagentConfig,
    store: SessionStore | None,
    session_id: str,
    workspace: Path,
    checkpoints: CheckpointManager | None = None,
    terminal_ui: TerminalUI | None = None,
) -> tuple[bool, str]:
    """Handle a slash command. Returns (should_exit, current_session_id)."""
    parts = cmd_line.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if engine.ctx.permissions.read_only:
        action = arg.split(maxsplit=1)[0].lower() if arg else ""
        if (
            cmd in {"/init", "/install", "/swarm", "/undo", "/rewind"}
            or (cmd == "/memory" and action in {"add", "clear"})
            or (cmd == "/mcp" and action in {"add", "remove"})
            or (cmd == "/model" and action in {"add", "set"})
        ):
            console.print("[yellow]Blocked by read-only sandbox mode.[/yellow]")
            return False, session_id

    if cmd == "/exit":
        return True, session_id
    if cmd == "/help":
        render_help()
    elif cmd == "/init":
        p = _write_default_config(workspace)
        console.print(f"[green]Initialized config at {p}[/green]")
    elif cmd == "/models":
        for name, m in cfg.models.items():
            console.print(f"  - [cyan]{name}[/cyan]: {m.provider}/{m.model}")
    elif cmd == "/model":
        tokens = cmd_line.strip().split()
        if not arg:
            console.print(
                "Usage: /model <alias>  OR  /model add <alias> <provider> <model> [api_key|-] [base_url]"
            )
        elif len(tokens) >= 2 and tokens[1].lower() in ("add", "set"):
            if len(tokens) < 5:
                console.print(
                    "[red]Usage: /model add <alias> <provider> <model> [api_key|-] [base_url][/red]"
                )
            else:
                alias_name = tokens[2]
                prov_name = tokens[3].lower()
                model_id = tokens[4]
                raw_key = tokens[5] if len(tokens) > 5 else ""
                api_key_val = None if not raw_key or raw_key == "-" else raw_key
                base_url_val = tokens[6] if len(tokens) > 6 else None
                mcfg = ModelConfig(
                    provider=prov_name,
                    model=model_id,
                    api_key=api_key_val,
                    base_url=base_url_val,
                )
                cfg.models[alias_name] = mcfg
                cfg.default_model = alias_name
                saved_to = _save_model_config(alias_name, mcfg, set_default=True)
                _switch_active_model(engine, alias_name, mcfg)
                if prov_name not in SUPPORTED_PROVIDERS:
                    console.print(
                        f"[yellow]Note: '{prov_name}' is not in built-in providers; forwarding to LiteLLM.[/yellow]"
                    )
                console.print(
                    f"[green]Saved & switched to {alias_name} ({mcfg.provider}/{mcfg.model}) "
                    f"in {saved_to}[/green]"
                )
        else:
            _, mcfg = cfg.get_model(arg)
            _switch_active_model(engine, arg, mcfg)
            cfg.default_model = arg
            console.print(f"[green]Switched model to {arg} ({mcfg.provider}/{mcfg.model})[/green]")
    elif cmd == "/provider":
        console.print(f"Current provider: {engine.provider.capabilities}")
    elif cmd == "/config":
        console.print(cfg.model_dump(exclude={"models": {"__all__": {"api_key"}}}))
    elif cmd == "/plan":
        engine.mode = AgentMode.PLAN
        console.print("[yellow]Switched to PLAN mode.[/yellow]")
    elif cmd == "/execute":
        engine.mode = AgentMode.EXECUTION
        console.print("[green]Switched to EXECUTION mode.[/green]")
    elif cmd == "/compact":
        engine.history = engine.context_mgr.compact_messages(engine.history)
        console.print("[dim]Context compacted.[/dim]")
    elif cmd == "/clear":
        engine.history.clear()
        console.print("[dim]Conversation history cleared.[/dim]")
    elif cmd == "/resume":
        if store is None:
            console.print("[yellow]Session storage is inside the read-only workspace.[/yellow]")
        elif not arg:
            for s in store.list_sessions(10):
                console.print(f"  {s.id} | {s.model_alias} | {s.updated_at}")
        else:
            info = store.get_session(arg)
            if info is None or Path(info.workspace).resolve() != workspace.resolve():
                console.print("[red]Session does not exist in this workspace.[/red]")
            else:
                engine.history = store.load_messages(arg)
                session_id = arg
                engine.checkpoints = CheckpointManager()
                console.print(f"[green]Resumed session {arg} ({len(engine.history)} messages).[/green]")
    elif cmd == "/permissions":
        console.print(engine.ctx.permissions.auto_approve)
    elif cmd == "/agents":
        console.print("Specialists: " + ", ".join(SPECIALIST_ROLES.keys()))
    elif cmd == "/skills":
        skills = discover_skills(workspace)
        console.print(
            "\n".join(f"  - {s.name}: {s.description}" for s in skills) or "No skills found."
        )
    elif cmd == "/mcp":
        tokens = cmd_line.strip().split()
        if len(tokens) >= 3 and tokens[1] == "add":
            name = tokens[2]
            target = tokens[3] if len(tokens) > 3 else ""
            if not target:
                console.print("[red]Usage: /mcp add <name> <url_or_command> [args...][/red]")
            else:
                from devagent.providers.config import MCPServerConfig

                if target.startswith(("http://", "https://")):
                    cfg.mcp_servers[name] = MCPServerConfig(url=target, transport="http")
                else:
                    cfg.mcp_servers[name] = MCPServerConfig(command=target, args=tokens[4:])
                cfg_path = workspace / ".devagent" / "config.yaml"
                cfg_path.parent.mkdir(parents=True, exist_ok=True)
                raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
                raw = raw if isinstance(raw, dict) else {}
                raw.setdefault("mcp_servers", {})[name] = cfg.mcp_servers[name].model_dump(exclude_none=True)
                cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
                console.print(f"[green]Added MCP server '{name}'.[/green]")
        elif len(tokens) >= 3 and tokens[1] == "remove":
            name = tokens[2]
            cfg.mcp_servers.pop(name, None)
            cfg_path = workspace / ".devagent" / "config.yaml"
            if cfg_path.is_file():
                raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
                if isinstance(raw, dict) and isinstance(raw.get("mcp_servers"), dict):
                    raw["mcp_servers"].pop(name, None)
                    cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
            console.print(f"[yellow]Removed MCP server '{name}'.[/yellow]")
        else:
            console.print(f"Configured MCP servers: {list(cfg.mcp_servers.keys())}")
    elif cmd == "/cost":
        render_usage(engine.total_usage)
    elif cmd == "/context":
        used = engine.context_mgr.total_tokens(engine.history)
        limit = engine.context_mgr.max_context_tokens
        pct = (used / limit * 100) if limit else 0.0
        console.print(
            f"[cyan]Context:[/cyan] {used:,} / {limit:,} tokens ({pct:.1f}%) "
            f"| Messages: {len(engine.history)} "
            f"| Inspected files: {len(engine.context_mgr.inspected_files)}"
        )
    elif cmd == "/doctor":
        import shutil
        import sys

        console.print("[bold cyan]devagent Doctor[/bold cyan]")
        console.print(f"  Python: {sys.version.split()[0]}")
        console.print(f"  Git: {'OK' if shutil.which('git') else 'MISSING'}")
        cfg_file = workspace / ".devagent" / "config.yaml"
        console.print(f"  Config: {'OK' if cfg_file.is_file() else 'Missing (.devagent/config.yaml)'}")
        console.print(f"  Models: {list(cfg.models.keys()) or 'None'}")
        console.print(f"  MCP servers: {list(cfg.mcp_servers.keys()) or 'None'}")
    elif cmd == "/memory":
        from devagent.memory.project_memory import AutoMemory

        mem = AutoMemory(workspace)
        if arg == "clear":
            mem.clear()
            console.print("[yellow]Cleared auto-memory.[/yellow]")
        elif arg.startswith("add ") and arg[4:].strip():
            mem.append(arg[4:].strip())
            console.print(f"[green]Saved to {mem.path}[/green]")
        else:
            content = mem.load_context()
            console.print(f"[dim]Memory file: {mem.path}[/dim]")
            console.print(content or "(empty)")
    elif cmd == "/install":
        if not arg:
            console.print("Usage: /install <raw-github-url-to-SKILL.md>")
        else:
            import httpx

            raw_url = arg.replace("github.com/", "raw.githubusercontent.com/").replace("/blob/", "/")
            if not raw_url.startswith("https://"):
                console.print("[red]Only https:// skill URLs are allowed.[/red]")
            else:
                confirm = console.input(
                    f"[yellow]Install untrusted skill from {raw_url}? [y/N]: [/yellow]"
                ).strip().lower()
                if confirm not in ("y", "yes"):
                    console.print("[dim]Skill installation cancelled.[/dim]")
                else:
                    async with httpx.AsyncClient(timeout=15.0) as client:
                        resp = await client.get(raw_url)
                        resp.raise_for_status()
                    raw_name = (
                        raw_url.rstrip("/").split("/")[-2]
                        if raw_url.endswith("SKILL.md")
                        else "custom-skill"
                    )
                    skill_name = re.sub(r"[^A-Za-z0-9._-]", "-", raw_name).strip(".-") or "custom-skill"
                    dest = workspace / ".devagent" / "skills" / skill_name / "SKILL.md"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(resp.text, encoding="utf-8")
                    console.print(f"[green]Installed skill to {dest}[/green]")
    elif cmd == "/swarm":
        task_list = [("coder", task.strip()) for task in arg.split("|") if task.strip()]
        if not task_list:
            console.print("[red]Usage: /swarm <task1> | <task2> ...[/red]")
        else:
            from devagent.engine.subagents import run_parallel_specialists

            git_error = await _swarm_git_error(engine.ctx.workspace)
            if git_error:
                console.print(git_error, style="red", markup=False)
                return False, session_id
            console.print(f"[cyan]Running {len(task_list)} parallel subagents:[/cyan]")
            for i, (role, t) in enumerate(task_list, 1):
                console.print(f"  [dim]• Worker {i} [{role}]:[/dim] {t}")
            try:
                results = await run_parallel_specialists(
                    task_list,
                    engine.provider,
                    engine.registry,
                    engine.ctx,
                    max_turns=cfg.max_turns,
                    use_worktree=True,
                )
            except (OSError, RuntimeError) as exc:
                console.print(redact_secrets(f"/swarm failed: {exc}"), style="red", markup=False)
                return False, session_id
            for i, ((role, _), r) in enumerate(zip(task_list, results, strict=True), 1):
                console.print(f"\n[bold green]Worker {i} [{role}]:[/bold green] {r.final_text[:300]}")
                if "Reached maximum turn limit" in r.final_text:
                    console.print(
                        "[dim]Tip: Split large tasks with '|' or give a more specific file/scope.[/dim]"
                    )
    elif cmd == "/diff":
        _, out = await run_git(["diff", "--no-ext-diff", "--no-textconv"], workspace)
        render_diff_preview(out)
    elif cmd in ("/undo", "/rewind"):
        manager = engine.checkpoints
        history_len = manager.last_history_len()
        try:
            restored = manager.undo_last()
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            return False, session_id
        if restored:
            console.print("[yellow]" + "\n".join(restored) + "[/yellow]")
        else:
            console.print(
                "[yellow]No file checkpoints available to undo (refusing to overwrite uncommitted user edits).[/yellow]"
            )
        if cmd == "/rewind":
            if history_len is None:
                history_len = next((i for i in range(len(engine.history) - 1, -1, -1)
                                    if engine.history[i].role.value == "user"), len(engine.history))
            engine.history = engine.history[:history_len]
            if store is not None:
                store.save_messages(session_id, engine.history)
            console.print("[yellow]Rewound last conversation turn.[/yellow]")
    else:
        custom_cmd = workspace / ".devagent" / "commands" / f"{cmd.lstrip('/')}.md"
        if custom_cmd.is_file():
            template = custom_cmd.read_text(encoding="utf-8", errors="replace")
            prompt_text = f"{template}\n\n{arg}".strip() if arg else template
            if terminal_ui:
                terminal_ui.begin_task()
            result = await engine.run(prompt_text, stream=True)
            if terminal_ui:
                terminal_ui.finish_task(result.final_text, result.status, result.usage)
            else:
                console.print()
            if store is not None:
                store.save_messages(session_id, engine.history)
        else:
            console.print(f"[red]Unknown command: {cmd}[/red]")
    return False, session_id


_DEFAULT_MODELS: dict[str, str] = {
    "anthropic": "claude-sonnet-4-20250514",
    "openai": "gpt-4o",
    "gemini": "gemini-2.5-flash",
    "deepseek": "deepseek-chat",
    "groq": "llama-3.3-70b-versatile",
    "mistral": "mistral-large-latest",
    "openrouter": "anthropic/claude-3.5-sonnet",
    "together": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
    "fireworks": "accounts/fireworks/models/llama-v3p3-70b-instruct",
    "ollama": "qwen2.5-coder",
    "lm_studio": "local-model",
    "vllm": "qwen2.5-coder",
    "openai_compatible": "gpt-4o",
}


def _interactive_setup_wizard(*, save: bool = True) -> devagentConfig:
    """Prompt the user to pick a provider, model, API key, and optional base URL."""
    providers = list(SUPPORTED_PROVIDERS.keys())
    console.print("\n[bold cyan]Welcome to devagent CLI — Provider Setup[/bold cyan]")
    for idx, name in enumerate(providers, start=1):
        console.print(f"  [cyan]{idx:2d}.[/cyan] {name}")

    choice = console.input("\nSelect provider (number or name) [gemini]: ").strip().lower()
    if not choice:
        provider = "gemini"
    elif choice.isdigit() and 1 <= int(choice) <= len(providers):
        provider = providers[int(choice) - 1]
    elif choice in SUPPORTED_PROVIDERS:
        provider = choice
    else:
        provider = choice

    alias_name = console.input(f"Alias [{provider}]: ").strip() or provider
    default_model = _DEFAULT_MODELS.get(provider, "gpt-4o")
    model_id = console.input(f"Model ID [{default_model}]: ").strip() or default_model
    api_key = console.input("API Key (leave blank for local/env): ").strip() or None
    base_url = console.input("Base URL (optional, press Enter to skip): ").strip() or None

    mcfg = ModelConfig(provider=provider, model=model_id, api_key=api_key, base_url=base_url)
    if not save:
        return devagentConfig(models={alias_name: mcfg}, default_model=alias_name)
    user_cfg_path = _save_model_config(alias_name, mcfg, set_default=True)
    cfg = load_config()
    console.print(f"[green]Saved configuration to {user_cfg_path}[/green]\n")
    return cfg


def _expand_at_files(text: str, workspace: Path) -> str:
    """Expand @path/to/file mentions into attached file blocks."""
    from devagent.security.boundaries import SecurityError, resolve_workspace_path

    matches = re.findall(r"@([A-Za-z0-9_./\\-]+)", text)
    if not matches:
        return text
    attachments: list[str] = []
    for rel in matches:
        try:
            fp = resolve_workspace_path(workspace, rel)
            if fp.is_file():
                raw = fp.read_text(encoding="utf-8", errors="replace")
                content = raw[:8000]
                if len(raw) > 8000:
                    content += "\n[Attachment truncated; use read_file for additional content.]"
                attachments.append(f"\n\n[Attached {rel}]\n```\n{content}\n```")
        except SecurityError:
            continue
    return text + "".join(attachments)


async def _run_async(
    prompt: str | None,
    model: str | None,
    continue_last: bool,
    resume_id: str | None,
    print_mode: bool,
    yes: bool,
    workspace: Path,
    output_format: str = "text",
    sandbox_mode: str = "workspace-write",
    max_turns: int | None = None,
    setup: bool = False,
    trust_workspace: bool = False,
) -> int:
    read_only = sandbox_mode == "read-only"
    cfg = load_config(workspace, trust_workspace=trust_workspace)
    if setup or (not cfg.models and prompt is None):
        cfg = _interactive_setup_wizard(save=not read_only)
    alias, mcfg = cfg.get_model(model)
    primary_provider = LiteLLMAdapter(mcfg)
    fallback_chain: list[BaseProvider] = [primary_provider]
    for fb_alias in cfg.fallback_models:
        if fb_alias != alias and fb_alias in cfg.models:
            fallback_chain.append(LiteLLMAdapter(cfg.models[fb_alias]))
    provider: BaseProvider = (
        FallbackProvider(fallback_chain) if len(fallback_chain) > 1 else primary_provider
    )
    fast_alias, fast_cfg = route_model_for_role(cfg, "explorer")
    compaction_provider = LiteLLMAdapter(fast_cfg) if fast_alias != alias else provider
    registry = build_default_registry()
    registry.register(DelegateSubagentTool(provider, registry))
    registry.register(OrchestrateTasksTool(provider, registry))

    mcp_clients: list[MCPClient] = []
    if not read_only and cfg.trust_workspace and cfg.mcp_servers:
        for srv_name, srv_cfg in cfg.mcp_servers.items():
            client = MCPClient(srv_name, srv_cfg)
            try:
                await client.connect()
                await client.register_into(registry, defer_schemas=srv_cfg.defer_schemas)
                mcp_clients.append(client)
            except Exception as exc:
                console.print(f"[dim]MCP '{srv_name}' unavailable: {exc}[/dim]")

    checkpoints = CheckpointManager()
    terminal_ui = TerminalUI(interactive=prompt is None)
    perms = PermissionManager(
        auto_approve_read=cfg.auto_approve_read,
        auto_approve_all=yes,
        approval_callback=None if yes else terminal_ui.permission,
        allow_rules=cfg.allow_rules,
        deny_rules=cfg.deny_rules,
        ask_rules=cfg.ask_rules,
        sandbox_mode=sandbox_mode,
        auto_approve_safe_commands=cfg.auto_approve_safe_commands,
    )
    ctx = ToolContext(workspace=workspace, permissions=perms, test_command=cfg.test_command,
                      lint_command=cfg.lint_command, typecheck_command=cfg.typecheck_command)
    hooks = HookRunner(workspace, trust_workspace=cfg.trust_workspace, enabled=not read_only)
    callbacks = AgentCallbacks(
        on_text=terminal_ui.on_text,
        on_tool_start=terminal_ui.on_tool_start,
        on_tool_end=terminal_ui.on_tool_end,
        on_status=terminal_ui.on_status,
        on_response_reset=terminal_ui.reset_response if terminal_ui.can_retract_response else None,
    )
    session_path = (Path.home() / ".devagent" / "sessions.db").resolve()
    store = None if read_only and session_path.is_relative_to(workspace.resolve()) else SessionStore()

    session_id = ""
    if store is None:
        if resume_id or continue_last:
            raise ValueError("Session storage is inside the read-only workspace.")
        resumed_history = []
    elif resume_id:
        info = store.get_session(resume_id)
        if info is None or Path(info.workspace).resolve() != workspace.resolve():
            raise ValueError("Session does not exist in this workspace.")
        resumed_history = store.load_messages(resume_id)
        session_id = resume_id
    elif continue_last:
        latest = store.get_latest_session(workspace)
        if latest:
            resumed_history = store.load_messages(latest.id)
            session_id = latest.id
        else:
            resumed_history = []
    else:
        resumed_history = []
    if store is not None and not session_id:
        session_id = store.create_session(workspace, alias)

    tracer = None if read_only else ExecutionTracer(workspace, session_id=session_id)
    effective_max_turns = cfg.max_turns if max_turns is None else max(0, max_turns)
    engine = AgentEngine(
        provider=provider,
        registry=registry,
        ctx=ctx,
        max_turns=effective_max_turns,
        callbacks=callbacks,
        checkpoints=checkpoints,
        hooks=hooks,
        verify_on_edit=cfg.verify_on_edit,
        max_budget_usd=cfg.max_budget_usd,
        auto_memory=cfg.auto_memory,
        tracer=tracer,
        llm_compaction=cfg.llm_compaction,
        compaction_provider=compaction_provider,
        max_total_tokens=cfg.max_total_tokens,
    )
    engine.history = resumed_history
    persisted_history = [m.model_dump_json() for m in engine.history]
    persisted_session = session_id

    def _sync_session() -> None:
        nonlocal persisted_history, persisted_session
        if store is None:
            return
        current = [m.model_dump_json() for m in engine.history]
        if session_id == persisted_session and current[:len(persisted_history)] == persisted_history:
            new_msgs = engine.history[len(persisted_history):]
            if new_msgs:
                store.append_messages(session_id, new_msgs)
        else:
            store.save_messages(session_id, engine.history)
        persisted_history = current
        persisted_session = session_id

    await hooks.run_event("session_start", payload={"session_id": session_id})

    if prompt is not None:
        try:
            is_json = output_format == "json"
            is_stream_json = output_format == "stream-json"
            if is_json:
                engine.callbacks = AgentCallbacks(on_status=terminal_ui.on_status)
            if is_stream_json:
                import json

                engine.callbacks = AgentCallbacks(
                    on_status=lambda message: print(json.dumps({"type": "status", "message": message}), flush=True),
                    on_response_reset=lambda: print(json.dumps({"type": "response_reset"}), flush=True),
                    on_text=lambda t: print(json.dumps({"type": "text", "text": t}), flush=True),
                    on_tool_start=lambda tc: print(
                        json.dumps({"type": "tool_start", "name": tc.name}), flush=True
                    ),
                    on_tool_end=lambda tc, out, err: print(
                        json.dumps({"type": "tool_end", "name": tc.name, "is_error": err}),
                        flush=True,
                    ),
                )
            terminal_ui.begin_task()
            res = await engine.run(prompt, stream=not is_json)
            if is_json or is_stream_json:
                import json

                print(
                    json.dumps(
                        {
                            "type": "result",
                            "session_id": session_id,
                            "output": res.final_text,
                            "cancelled": res.cancelled,
                            "status": res.status,
                            "usage": {
                                "prompt_tokens": res.usage.prompt_tokens,
                                "completion_tokens": res.usage.completion_tokens,
                                "total_tokens": res.usage.total_tokens,
                                "estimated_cost_usd": res.usage.estimated_cost_usd,
                            },
                        }
                    ),
                    flush=True,
                )
            else:
                terminal_ui.finish_response()
                if print_mode and res.status != "completed":
                    console.print(res.final_text)
            _sync_session()
            if not print_mode and not is_json and not is_stream_json:
                terminal_ui.finish_task(res.final_text, res.status, res.usage)
            return 0 if not res.cancelled and res.status == "completed" else 1
        except Exception as exc:
            _sync_session()
            if output_format in ("json", "stream-json"):
                import json

                print(json.dumps({"type": "error", "error": redact_secrets(str(exc))}), flush=True)
            else:
                console.print(f"[red][ERROR][/red] {redact_secrets(str(exc))}")
            return 1
        finally:
            terminal_ui.finish_response()
            await hooks.run_event("session_end", payload={"session_id": session_id})
            for client in mcp_clients:
                await client.close()

    render_banner(alias, mcfg.provider, workspace, sandbox=sandbox_mode, session_id=session_id)
    if sandbox_mode != "danger-full-access" and not is_sandbox_supported():
        console.print(
            f"[yellow]Warning: OS sandbox unavailable ({sandbox_status()}). "
            "Shell commands run with user permissions; approve carefully.[/yellow]"
        )
    completer = WordCompleter(SLASH_COMMANDS, ignore_case=True, meta_dict=COMMAND_DESCRIPTIONS)
    kb = KeyBindings()

    @kb.add("enter")
    def _submit(event) -> None:
        event.current_buffer.validate_and_handle()

    @kb.add("escape", "enter")
    @kb.add("c-j")
    def _newline(event) -> None:
        event.current_buffer.insert_text("\n")

    @kb.add("c-l")
    def _clear_screen(event: object) -> None:
        console.clear()

    @kb.add("c-g")
    def _open_editor(event: object) -> None:
        if read_only:
            return
        import os
        import subprocess
        import tempfile

        editor = os.environ.get("EDITOR", "notepad" if os.name == "nt" else "vi")
        with tempfile.NamedTemporaryFile(suffix=".md", delete=False, mode="w", encoding="utf-8") as tf:
            tf.write(event.current_buffer.text)  # type: ignore[attr-defined]
            tmp_name = tf.name
        subprocess.run([editor, tmp_name], check=False)
        event.current_buffer.text = Path(tmp_name).read_text(encoding="utf-8").strip()  # type: ignore[attr-defined]
        Path(tmp_name).unlink(missing_ok=True)

    ps: PromptSession[str] = PromptSession(
        completer=completer, key_bindings=kb, style=PROMPT_STYLE,
        auto_suggest=AutoSuggestFromHistory(), multiline=True,
        prompt_continuation=FormattedText([("class:continuation", "  ... ")]),
        bottom_toolbar=lambda: prompt_toolbar(engine.mode.value, cfg.default_model or alias,
                                              engine.context_mgr.total_tokens(engine.history),
                                              engine.context_mgr.max_context_tokens, engine.total_usage),
        placeholder=FormattedText([("class:auto-suggestion", "Describe a change, @attach a file, or /help")]),
    )

    while True:
        try:
            user_input = await ps.prompt_async(prompt_message(engine.mode.value))
        except (EOFError, KeyboardInterrupt):
            break
        text = user_input.strip()
        if not text:
            continue
        if text.startswith("!"):
            if read_only:
                console.print("[yellow]Blocked by read-only sandbox mode.[/yellow]")
                continue
            shell_cmd = text[1:].strip()
            if shell_cmd:
                proc = await asyncio.create_subprocess_shell(shell_cmd, cwd=str(workspace))
                await proc.wait()
            continue
        if text == "/vim":
            from prompt_toolkit.enums import EditingMode

            ps.editing_mode = (
                EditingMode.VI if ps.editing_mode == EditingMode.EMACS else EditingMode.EMACS
            )
            console.print(f"[cyan]Editing mode: {ps.editing_mode.value}[/cyan]")
            continue
        if text.startswith("/"):
            try:
                should_exit, session_id = await _handle_slash_command(
                    text, engine, cfg, store, session_id, workspace, checkpoints, terminal_ui
                )
            finally:
                terminal_ui.finish_response()
            if should_exit:
                break
            _sync_session()
            continue
        try:
            terminal_ui.begin_task()
            res = await engine.run(_expand_at_files(text, workspace), stream=True)
            terminal_ui.finish_task(res.final_text, res.status, res.usage)
            _sync_session()
            if engine.mode == AgentMode.PLAN and res.status == "completed" and not res.cancelled:
                approve = console.input("\n[bold]Approve plan and execute? [y/N]: [/bold]").strip().lower()
                if approve in ("y", "yes"):
                    engine.mode = AgentMode.EXECUTION
                    terminal_ui.begin_task()
                    res2 = await engine.run("Execute the approved plan.", stream=True)
                    terminal_ui.finish_task(res2.final_text, res2.status, res2.usage)
                    _sync_session()
        except KeyboardInterrupt:
            terminal_ui.finish_response()
            engine.cancel()
            console.print("\n[yellow]Cancelled.[/yellow]")
        except asyncio.CancelledError:
            terminal_ui.finish_response()
            engine.cancel()
            raise
        except Exception as exc:
            terminal_ui.finish_response()
            _sync_session()
            msg = redact_secrets(str(exc))
            if "auth" not in msg.lower() and "api key" not in msg.lower() and (
                "context window" in msg.lower() or "context length" in msg.lower() or "maximum context" in msg.lower()
            ):
                console.print("\n[yellow]Context limit reached — auto-compacting and retrying...[/yellow]")
                engine.history = engine.context_mgr.compact_messages(engine.history)
                try:
                    res = await engine.run(
                        _expand_at_files(text, workspace),
                        stream=True,
                        append_user_message=False,
                    )
                    terminal_ui.finish_task(res.final_text, res.status, res.usage)
                    _sync_session()
                    continue
                except Exception as retry_exc:
                    msg = str(retry_exc)
            console.print(f"\n[red][API ERROR][/red] {msg}")
            console.print("[dim]Tip: Check your API key, run /compact, or switch with /model <alias>.[/dim]")

    terminal_ui.finish_response()
    await hooks.run_event("session_end", payload={"session_id": session_id})
    for client in mcp_clients:
        await client.close()
    return 0


@app.command()
def main(
    prompt: str | None = typer.Argument(None, help="Optional prompt for non-interactive execution."),
    model: str | None = typer.Option(None, "--model", "-m", help="Model alias from config."),
    continue_last: bool = typer.Option(
        False, "--continue", "-c", help="Continue latest workspace session."
    ),
    resume: str | None = typer.Option(None, "--resume", "-r", help="Resume session by ID."),
    print_mode: bool = typer.Option(False, "--print", "-p", help="Print response and exit."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Auto-approve all tool permissions."),
    worktree: str | None = typer.Option(
        None, "--worktree", help="Run in an isolated git worktree branch."
    ),
    output_format: str = typer.Option(
        "text", "--output-format", help="Output format for headless mode: text, json, or stream-json."
    ),
    sandbox: str = typer.Option(
        "workspace-write",
        "--sandbox",
        help="Sandbox mode: read-only, workspace-write, or danger-full-access.",
    ),
    max_turns: int | None = typer.Option(
        None,
        "--max-turns",
        help="Optional turn cap (0 = unlimited, the default).",
    ),
    setup: bool = typer.Option(
        False, "--setup", help="Run interactive wizard to add/update a provider, model, API key, and base URL."
    ),
    workspace: Path | None = typer.Option(None, "--workspace", "-w", help="Workspace directory."),
    trust_workspace: bool = typer.Option(False, "--trust-workspace", help="Trust this project's provider configuration, hooks, and MCP servers for this invocation."),
) -> None:
    """devagent CLI — Autonomous Coding Agent."""
    ws = (workspace or Path(".")).resolve()
    if sandbox not in {"read-only", "workspace-write", "danger-full-access"}:
        raise typer.BadParameter("Unknown sandbox mode.", param_hint="--sandbox")
    if output_format not in {"text", "json", "stream-json"}:
        raise typer.BadParameter("Use text, json, or stream-json.", param_hint="--output-format")
    if not ws.is_dir():
        raise typer.BadParameter("Workspace must be an existing directory.", param_hint="--workspace")
    if worktree:
        if sandbox == "read-only":
            raise typer.BadParameter("Worktrees require write access.", param_hint="--worktree")
        wt_dir = ws / ".devagent" / "worktrees" / worktree
        if not wt_dir.exists():
            wt_dir.parent.mkdir(parents=True, exist_ok=True)
            code, output = asyncio.run(run_git(["worktree", "add", "-b", worktree, str(wt_dir)], ws))
            if code:
                raise typer.BadParameter(f"Cannot create worktree: {output}", param_hint="--worktree")
        ws = wt_dir
    code = asyncio.run(
        _run_async(
            prompt, model, continue_last, resume, print_mode, yes, ws, output_format, sandbox, max_turns, setup, trust_workspace
        )
    )
    raise typer.Exit(code=code)
