# Feature Matrix: devagent-cli vs. Competitors

Legend: `IMPLEMENTED`, `PARTIAL`, `BROKEN`, `MISSING`, `UNVERIFIED`, `NOT APPLICABLE`, `UNKNOWN` (for competitors where docs do not establish).

| Category | Feature | devagent-cli | Claude Code | Codex CLI | Antigravity |
|---|---|---|---|---|---|
| **A. Core Coding Agent** | Autonomous coding | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| A. Core | Directory traversal & file reading | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| A. Core | File range reading | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| A. Core | File creation / editing / deletion / move | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| A. Core | Multi-file editing | PARTIAL | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| A. Core | Search by filename / content / regex | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| A. Core | Symbol / import / dependency analysis | IMPLEMENTED | PARTIAL | PARTIAL | IMPLEMENTED |
| A. Core | Terminal & long-running task mgmt | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| **B. Tool Execution** | Dynamic tool discovery & registration | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| B. Tool | Schema & argument validation | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| B. Tool | Parallel read-only tool execution | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| B. Tool | Tool timeout & secret redaction | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| B. Tool | Duplicate tool-call & loop prevention | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| B. Tool | Tool retry mechanisms | PARTIAL | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| **C. Orchestration** | Specialist subagents (explorer, planner, etc.) | IMPLEMENTED | IMPLEMENTED | PARTIAL | IMPLEMENTED |
| C. Orchestration | Custom agent definitions (`.devagent/agents/*.md`) | IMPLEMENTED | IMPLEMENTED | PARTIAL | IMPLEMENTED |
| C. Orchestration | DAG orchestrator & file-conflict check | IMPLEMENTED | PARTIAL | MISSING | IMPLEMENTED |
| C. Orchestration | Agent-to-agent messaging / shared board | MISSING | PARTIAL | MISSING | IMPLEMENTED |
| C. Orchestration | Swarm / dynamic workflow scripts | PARTIAL | PARTIAL | MISSING | IMPLEMENTED |
| **D. Planning** | Plan mode vs. Execution mode | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| D. Planning | Task decomposition & progress tracking | PARTIAL | IMPLEMENTED | PARTIAL | IMPLEMENTED |
| D. Planning | Independent verification & self-correction | PARTIAL | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| **E. Context Mgmt** | Token estimation & usage tracking | PARTIAL | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| E. Context | Automatic & manual compaction | PARTIAL | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| E. Context | Tool output truncation & deduplication | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| E. Context | Prompt caching | MISSING | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| **F. Memory** | Session history (SQLite) | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| F. Memory | Project memory (JSON / `MEMORY.md`) | IMPLEMENTED | IMPLEMENTED | PARTIAL | IMPLEMENTED |
| F. Memory | Vector / semantic memory retrieval | MISSING | MISSING | MISSING | PARTIAL |
| **G. Filesystem & Intel** | Workspace path & symlink validation | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| G. Filesystem | AST / tree-sitter parsing | IMPLEMENTED | PARTIAL | PARTIAL | IMPLEMENTED |
| G. Filesystem | Incremental indexing & code embeddings | MISSING | MISSING | MISSING | PARTIAL |
| **H. Terminal** | Shell execution (PS/CMD/Bash) | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| H. Terminal | Background processes & termination | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| **I. Testing** | Test/lint/typecheck/build tools | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| I. Testing | Browser / visual / DB testing | MISSING | PARTIAL | MISSING | IMPLEMENTED |
| **J. Browser** | Browser launch, DOM, screenshots, clicks | MISSING | PARTIAL | MISSING | IMPLEMENTED |
| **K. MCP & Skills** | MCP stdio support | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| K. MCP & Skills | MCP HTTP/SSE & auth | MISSING | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| K. MCP & Skills | Skills (`SKILL.md`) & lifecycle hooks | IMPLEMENTED | IMPLEMENTED | PARTIAL | IMPLEMENTED |
| **L. CLI Experience** | Interactive REPL, slash commands, resume | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| L. CLI Experience | JSON/JSONL structured output | PARTIAL | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| **M. Git** | Status, diff, branch, commit, worktrees | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| **N. Security** | Permission modes & allow/deny/ask rules | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| N. Security | OS sandbox (Linux/macOS/Windows) | PARTIAL | IMPLEMENTED | IMPLEMENTED | IMPLEMENTED |
| **O. Remote** | SSH / Cloud / Scheduled tasks | MISSING | PARTIAL | IMPLEMENTED | IMPLEMENTED |
| **P. Providers** | Multi-provider (`litellm`), streaming, cost | IMPLEMENTED | PARTIAL | PARTIAL | PARTIAL |
