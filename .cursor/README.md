# ECC lean subset (Cursor) — Apex Holding

Curated slice of [Everything Claude Code (ECC)](https://github.com/affaan-m/everything-claude-code) for this Python bidding repo.

**Purpose:** guide Cursor agents (rules / skills / agents / security hooks).  
**Not:** product code. Does not change Radar, Dashboard, PNCP, or `src/`.

## What’s included

| Piece | Contents |
|-------|----------|
| `rules/` | Common + Python only (`.mdc`) |
| `hooks/` | Advisory security: sensitive-file read, secret-in-prompt, MCP audit |
| `skills/` | `python-patterns`, `python-testing`, `security-review`, `tdd-workflow`, `verification-loop` |
| `agents/` | planner, architect, tdd-guide, code-reviewer, security-reviewer, python-reviewer, plus a few ops helpers |

## What’s intentionally excluded

- Full ECC dump (~900 files): Angular/Rust/Kotlin/… rules, business/media skills, etc.
- Aggressive shell hooks (`beforeShellExecution` blocking dev servers / requiring tmux) — would fight Cloud Agent + local `dashboard_app`.
- FastAPI-only rule (this app is stdlib HTTP + static UI).
- Auto-merge of ECC `mcp.json` (keep Apex MCP wiring as-is).

## How to use

1. Open `apex-holding-core` in Cursor.
2. Start a **new** chat so project rules/hooks reload.
3. Agents follow `rules/`; invoke skills/agents when relevant.

## Full ECC later (optional, Windows)

If you want the complete kit on the desktop:

```powershell
cd "...\apex-holding-core"
& "...\ECC-main\install.ps1" --target cursor python --enable-hooks
```

That overwrites/extends `.cursor/` heavily. Prefer keeping this lean subset unless you need the full catalog.

Provenance: ECC upstream (~v2.2.x); curated manually for Apex — not a live git submodule.
