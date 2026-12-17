# Security Audit

## Findings

| ID | Severity | Component | Finding | Remediation |
|---|---|---|---|---|
| SEC-01 | **HIGH** | `src/devagent/security/os_sandbox.py` | On Windows (`win32`), `wrap_sandboxed_command` executes `powershell -NoProfile -Command <cmd>` with **no filesystem or network isolation** (unlike `bwrap` on Linux or `sandbox-exec` on macOS). | Implement Windows Job Object / restricted token / AppContainer isolation or document WSL2/Docker sandbox requirement. |
| SEC-02 | **MEDIUM** | `src/devagent/security/boundaries.py` | `validate_command` uses regex blocklist (`_DANGEROUS_CMD_PATTERNS`), which can be bypassed via obfuscation, encoding, or alternative shell builtins. | Rely on `PermissionManager` interactive approval + OS-level sandboxing rather than regex blocklists alone. |
| SEC-03 | **LOW** | `src/devagent/tools/base.py` | `redact_secrets` covers common API key prefixes (`sk-`, `AIza`, `ghp_`, `xox*`, `Bearer`), but custom/internal tokens may not match. | Allow user-configured regex patterns in `.devagent/config.yaml`. |
| SEC-04 | **INFO** | `src/devagent/security/boundaries.py` | `resolve_workspace_path` properly resolves symlinks and rejects path traversal (`SecurityError`). | Verified passing in T17. |
