# opencode-importer

Move a [Claude Code](https://claude.com/claude-code) or [Codex](https://github.com/openai/codex) session into [opencode](https://opencode.ai), so you can read its history there or continue it with a different model.

It converts the session's transcript into the JSON that `opencode session export` writes, which `opencode session import` loads as a new session. Your prompts, the assistant's replies and reasoning, every tool call with its output, and the session's compaction points all carry over.

Standard library only, Python 3.8+.

## Usage

```bash
# Claude Code: session id (the desktop app's local_ prefix is fine) or path to the .jsonl
python3 -m opencode_importer claude <session-id> --import

# Codex: session id or path to the rollout (.jsonl, or .jsonl.zst for archived sessions)
python3 -m opencode_importer codex <session-id> --import
```

Without `--import` it only writes `<session>.opencode.json` and prints the import command:

```bash
opencode --standalone session import --directory <project folder> <session>.opencode.json
```

`--standalone` runs a private opencode server for the one command, so the import doesn't depend on, or leave behind, a background service. opencode writes to whichever database the `opencode` command uses (`OPENCODE_DB`, `XDG_DATA_HOME`). The session appears in that project's session list, or open it directly with `opencode -s <session id>`.

Install it as a command with `pipx install git+https://github.com/NiklasTR/opencode-importer` and use `opencode-importer claude|codex ...`.

| Option | Default |
|---|---|
| `--title` | the session's own title (Codex: its thread name or first prompt) |
| `--directory` | the session's working directory |
| `--provider` | `anthropic` for Claude Code, the rollout's provider or `openai` for Codex |
| `--model` | the model recorded in the session |
| `--no-parent` | Codex only: leave out a fork's parent history (included by default) |
| `-o` | `<session>.opencode.json` in the current folder |

Set `--provider` to the opencode provider you want to continue with, such as a custom gateway in your `opencode.json`. Without it, continuing the session needs that provider configured.

Sessions are looked up under `~/.claude/projects` and `~/.codex`, or under `CLAUDE_CONFIG_DIR` and `CODEX_HOME` when they are set.

## What carries over

| | Claude Code | Codex |
|---|---|---|
| Your prompts | user messages, including ones queued while the agent was busy | user messages; context Codex injects (AGENTS.md, environment) is left out |
| Notifications, mentions | task notifications, cross-session messages and scheduled prompts become synthetic messages | file mentions, referenced chats and side-conversation boundaries become synthetic messages |
| Replies | one assistant message per API response: text, reasoning, tool calls | one assistant message per model response: text, reasoning summaries, tool calls |
| Tools | `Bash` → `shell`, `Read` → `read`, others keep their names | `apply_patch` → `patch`; `exec_command`, `shell` → `shell`; `exec` and others keep their names |
| Compactions | opencode compaction messages carrying Claude's summary | opencode compaction messages; see below |
| Left out | images, subagent (sidechain) turns | images, encrypted reasoning, server-side web search results |

Continuing an imported session sends the model only the latest compaction summary and what follows it, as it would in the original agent.

Codex encrypts its compaction summaries, so they can't be imported. In their place the importer writes a stand-in from what Codex keeps readable: your earlier prompts and the assistant's last reply before the compaction.

A forked Codex session includes its parent's history up to the fork point.

Tested with opencode 2.5.1, Claude Code 2.1.330 and Codex CLI 0.159–0.177. The importer reads undocumented transcript formats, so new versions of either agent may need changes.

## Tests

```bash
python3 -m unittest discover -s tests
```

## License

MIT, see [LICENSE](LICENSE).
