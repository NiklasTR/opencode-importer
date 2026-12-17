"""Claude Code -> opencode.

Claude Code keeps each session as JSONL under ~/.claude/projects/<project>/<session-id>.jsonl.

- your prompts, including ones queued while Claude was busy  -> user messages
- task notifications, cross-session messages, scheduled prompts -> synthetic messages
- each Claude API response (one message.id)                  -> one assistant message
- each compaction (boundary + summary)                       -> a completed compaction message
- Bash and Read become opencode's shell and read; other tools keep their Claude names
- subagent (sidechain) turns and images are left out
"""

import glob
import os

from .common import Builder, ms_of


def find(arg):
    if os.path.isfile(arg):
        return arg
    sid = arg[len("local_"):] if arg.startswith("local_") else arg
    root = os.environ.get("CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude"))
    hits = glob.glob(os.path.join(root, "projects", "*", sid + ".jsonl"))
    if len(hits) != 1:
        raise SystemExit("found %d Claude Code transcripts for %r under %s/projects" % (len(hits), arg, root))
    return hits[0]


def blocks_text(content):
    """Flatten message or tool_result content (a string or a list of blocks) to text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    out = []
    for b in content:
        t = b.get("type")
        if t == "text":
            out.append(b.get("text", ""))
        elif t == "image":
            out.append("[image omitted]")
        elif t == "tool_reference":
            out.append("[tool reference: %s]" % b.get("tool_name", ""))
        else:
            out.append("[%s omitted]" % t)
    return "\n".join(out)


def synthetic_kind(text):
    s = text.lstrip()
    for tag, desc in (
        ("<task-notification>", "task notification"),
        ("<cross-session-message", "cross-session message"),
        ("<system-reminder>", "system reminder"),
        ("Another Claude session sent a message", "cross-session message"),
    ):
        if s.startswith(tag):
            return desc
    return None


def map_tool(name, inp):
    if name == "Bash":
        out = {"command": inp.get("command", "")}
        if "timeout" in inp:
            out["timeout"] = inp["timeout"]
        return "shell", out
    if name == "Read":
        return "read", {"path": inp.get("file_path", "")}
    return name, inp


def meta(rows):
    """(title, directory, model, default provider) recorded in the transcript."""
    title = directory = model = None
    for r in rows:
        if r.get("type") == "custom-title" and r.get("customTitle"):
            title = r["customTitle"]
        if directory is None and r.get("cwd"):
            directory = r["cwd"]
        if r.get("type") == "assistant" and not r.get("isSidechain"):
            m = r["message"].get("model")
            if m and not m.startswith("<"):
                model = m
    return title, directory, model or "claude-opus-4-5", "anthropic"


def convert(rows, title, directory, project_id, provider, model, seed=None):
    b = Builder(seed)
    cur = None  # the assistant message being filled
    cur_claude_id = None
    trigger = None
    first_ms = last_ms = None

    def prompt(text, ms, desc=None):
        nonlocal cur, cur_claude_id
        cur, cur_claude_id = None, None
        b.prompt(text, ms, desc or synthetic_kind(text))

    for r in rows:
        if r.get("isSidechain"):
            continue
        t = r.get("type")
        ts = r.get("timestamp")
        ms = ms_of(ts) if ts else (last_ms or 0)
        if ts and t in ("user", "assistant", "attachment", "system"):
            first_ms = first_ms or ms
            last_ms = max(last_ms or 0, ms)

        if t == "assistant":
            m = r["message"]
            if cur is None or m.get("id") != cur_claude_id:
                cur_claude_id = m.get("id")
                mid = m.get("model")
                cur = b.assistant(ms, mid if mid and not mid.startswith("<") else model, provider)
            for blk in m.get("content", []):
                bt = blk.get("type")
                if bt == "text":
                    b.text(cur, blk.get("text", ""))
                elif bt == "thinking":
                    b.reasoning(cur, blk.get("thinking", ""), ms)
                elif bt == "tool_use":
                    name, inp = map_tool(blk["name"], blk.get("input") or {})
                    b.tool(cur, blk["id"], name, inp, ms)
            u = m.get("usage") or {}
            cur["tokens"] = {"input": u.get("input_tokens", 0), "output": u.get("output_tokens", 0),
                             "reasoning": 0,
                             "cache": {"read": u.get("cache_read_input_tokens", 0),
                                       "write": u.get("cache_creation_input_tokens", 0)}}
            b.touch(cur, ms)
            continue

        if t == "system":
            if r.get("subtype") == "compact_boundary":
                trigger = (r.get("compactMetadata") or {}).get("trigger", "auto")
                cur, cur_claude_id = None, None
                b.close_turn(ms)
            continue

        if t == "attachment":
            a = r.get("attachment") or {}
            if a.get("type") == "queued_command" and a.get("prompt"):
                human = (a.get("origin") or {}).get("kind") == "human" or a.get("humanTurn")
                text = a["prompt"] if isinstance(a["prompt"], str) else blocks_text(a["prompt"])
                prompt(text, ms, None if human else (synthetic_kind(text) or "queued message"))
            continue

        if t != "user":
            continue

        content = r["message"].get("content")

        if r.get("isCompactSummary"):
            b.close_turn(ms)
            b.compaction(ms, blocks_text(content), model, provider, "manual" if trigger == "manual" else "auto")
            trigger = None
            cur, cur_claude_id = None, None
            continue

        if isinstance(content, list) and any(blk.get("type") == "tool_result" for blk in content):
            for blk in content:
                if blk.get("type") == "tool_result":
                    b.result(blk.get("tool_use_id"), blocks_text(blk.get("content")), ms, bool(blk.get("is_error")))
            continue

        text = blocks_text(content)
        if not text.strip():
            continue
        if r.get("isMeta"):
            # skill bodies, image captions and command caveats are noise; scheduled prompts are kept
            if text.lstrip().startswith(("[Image", "<local-command-caveat>", "Base directory for this skill", "# /")):
                continue
            prompt(text, ms, synthetic_kind(text) or "scheduled prompt")
            continue
        prompt(text, ms)

    if first_ms is None:
        raise SystemExit("no messages found in the transcript")
    b.close_turn(last_ms)
    return b.session(title, directory, project_id, model, provider, first_ms, last_ms), b.stats
