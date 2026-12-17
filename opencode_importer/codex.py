"""Codex -> opencode.

Codex keeps each session as a rollout file: ~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl
(archived ones as .jsonl.zst under ~/.codex/archived_sessions).

- your prompts                                -> user messages
- context Codex injects (AGENTS.md, environment, app context) is left out, except mentions,
  referenced chats and side-conversation boundaries, which become synthetic messages
- each model response (closed by its token usage record) -> one assistant message with
  reasoning summaries, text and tool calls; tool outputs fill the matching tool call
- exec stays exec (Codex's JavaScript tool runner), apply_patch becomes opencode's patch,
  exec_command / shell / local_shell become shell; other tools keep their names
- turn ends and interruptions -> idle messages
- each compaction -> a completed compaction message. Codex's own summary is encrypted, so the
  imported summary is rebuilt from what Codex keeps readable: your earlier prompts and the last reply
- a forked session also gets its parent's history up to the fork point
"""

import glob
import json
import os
import re
import shlex

from .common import Builder, ms_of, read_jsonl

ROOT = os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex"))
UUID = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl(\.zst)?$")

# context Codex adds to user messages: dropped, or kept as a synthetic message
DROP = ("<environment_context>", "# AGENTS.md instructions", "<user_instructions>", "<INSTRUCTIONS>",
        "<permissions instructions>", "<app-context>", "<turn_aborted>", "<collaboration_mode>")
KEEP = (("# Files mentioned by the user", "files mentioned"),
        ("## Referenced chats with Codex", "referenced chats"),
        ("<external_codex_apps_", "app context"),
        ("Side conversation boundary", "side conversation"),
        ("<subagent_notification>", "subagent notification"),
        ("<user_shell_command>", "shell command"))


def find(arg):
    if os.path.isfile(arg):
        return arg
    hits = [p for pat in ("sessions/*/*/*/rollout-*%s.jsonl", "archived_sessions/rollout-*%s.jsonl*")
            for p in glob.glob(os.path.join(ROOT, pat % arg))]
    if len(hits) != 1:
        raise SystemExit("found %d Codex rollouts for %r under %s" % (len(hits), arg, ROOT))
    return hits[0]


def load(path, with_parent=True):
    """Rows of a rollout; for a fork, prefixed with the parent's rows before the fork point."""
    rows = read_jsonl(path)
    m = next((r["payload"] for r in rows if r.get("type") == "session_meta"), {})
    parent = m.get("forked_from_id")
    if with_parent and parent:
        try:
            prow = load(find(parent), True)
        except SystemExit:
            return rows  # parent rollout no longer on disk
        cut = m.get("forked_from_ordinal_exclusive")
        prow = [r for r in prow if r.get("type") != "session_meta" and (cut is None or r.get("ordinal", 0) < cut)]
        rows = rows[:1] + prow + rows[1:] if rows and rows[0].get("type") == "session_meta" else prow + rows
    return rows


def content_text(items):
    out = []
    for c in items or []:
        t = c.get("type")
        if t in ("input_text", "output_text", "text", "summary_text", "reasoning_text"):
            out.append(c.get("text", ""))
        elif t in ("input_image", "image"):
            out.append("[image omitted]")
    return "\n".join(out)


def output_text(out):
    """Text of a tool output (a string, JSON {"output": ...} or a list of content items)."""
    if isinstance(out, list):
        return content_text(out)
    if isinstance(out, dict):
        return out.get("output") or json.dumps(out)
    if isinstance(out, str) and out.startswith('{"output"'):
        try:
            return json.loads(out).get("output", out)
        except ValueError:
            pass
    return out or ""


def split_user(items):
    """Split a Codex user message into (prompt text, [(description, text) of kept context])."""
    typed, extra = [], []
    for c in items or []:
        text = content_text([c])
        s = text.lstrip()
        if not s:
            continue
        if s.startswith(DROP):
            continue
        kind = next((d for tag, d in KEEP if s.startswith(tag)), None)
        if kind:
            extra.append((kind, text))
        else:
            typed.append(text)
    return "\n".join(typed), extra


def map_tool(name, args):
    if name in ("exec_command", "shell", "local_shell", "container.exec"):
        cmd = args.get("cmd", args.get("command", ""))
        if isinstance(cmd, list):
            cmd = cmd[2] if len(cmd) == 3 and cmd[1] in ("-lc", "-c") else " ".join(shlex.quote(x) for x in cmd)
        out = {"command": cmd}
        if args.get("workdir"):
            out["workdir"] = args["workdir"]
        return "shell", out
    return name, args


def meta(rows):
    """(title, directory, model, default provider) recorded in the rollout."""
    m = next((r["payload"] for r in rows if r.get("type") == "session_meta"), {})
    title = None
    sid = m.get("id")
    index = os.path.join(ROOT, "session_index.jsonl")
    if sid and os.path.exists(index):
        for r in read_jsonl(index):
            if r.get("id") == sid and r.get("thread_name"):
                title = r["thread_name"]
    model = None
    for r in rows:
        p = r.get("payload") or {}
        if r.get("type") == "turn_context" and p.get("model"):
            model = p["model"]
        if not title and r.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "user":
            typed, _ = split_user(p.get("content"))
            if typed.strip():
                line = typed.strip().splitlines()[0]
                title = line if len(line) <= 60 else line[:57] + "..."
    return title, m.get("cwd"), model or "gpt-5", m.get("model_provider") or "openai"


def compaction_summary(payload, b):
    if payload.get("message"):
        return payload["message"]
    prompts = []
    for it in payload.get("replacement_history") or []:
        if it.get("type") == "message" and it.get("role") == "user":
            typed, _ = split_user(it.get("content"))
            if typed.strip():
                prompts.append(typed.strip())
    parts = ["Codex compacted the conversation at this point. Its summary is encrypted by OpenAI and could "
             "not be imported, so this stands in for it with what Codex kept readable."]
    if prompts:
        parts.append("## The user's messages so far\n\n" + "\n\n---\n\n".join(prompts))
    last = b.last_assistant_text()
    if last:
        parts.append("## The assistant's last reply before compaction\n\n" + last)
    return "\n\n".join(parts)


def convert(rows, title, directory, project_id, provider, model, seed=None):
    b = Builder(seed)
    cur = None
    turn_model = model
    first_ms = last_ms = None

    def close():
        nonlocal cur
        cur = None

    def current(ms):
        nonlocal cur
        if cur is None:
            cur = b.assistant(ms, turn_model, provider)
        return cur

    for r in rows:
        t = r.get("type")
        p = r.get("payload") or {}
        ts = r.get("timestamp")
        ms = ms_of(ts) if ts else (last_ms or 0)
        if ts and t in ("response_item", "event_msg", "compacted"):
            first_ms = first_ms or ms
            last_ms = max(last_ms or 0, ms)

        if t == "turn_context":
            turn_model = p.get("model") or turn_model
            continue

        if t == "token_usage_record" or (t == "event_msg" and p.get("type") == "token_count"):
            u = p.get("usage") or ((p.get("info") or {}).get("last_token_usage")) or {}
            if cur is not None and u:
                cached = u.get("cached_input_tokens", 0)
                reasoning = u.get("reasoning_output_tokens", 0)
                cur["tokens"] = {"input": max(u.get("input_tokens", 0) - cached, 0),
                                 "output": max(u.get("output_tokens", 0) - reasoning, 0), "reasoning": reasoning,
                                 "cache": {"read": cached, "write": u.get("cache_write_input_tokens", 0)}}
            close()
            continue

        if t == "event_msg":
            kind = p.get("type")
            if kind == "thread_settings_applied":
                turn_model = (p.get("thread_settings") or {}).get("model") or turn_model
            elif kind == "task_complete":
                close()
                b.end_turn(ms, "succeeded")
            elif kind == "turn_aborted":
                close()
                b.end_turn(ms, "interrupted")
            continue

        if t == "compacted":
            close()  # Codex compacts mid-turn too, so this does not end the turn
            b.compaction(ms, compaction_summary(p, b), turn_model, provider)
            continue

        if t != "response_item":
            continue

        kind = p.get("type")
        if kind == "message":
            role = p.get("role")
            if role == "user":
                typed, extra = split_user(p.get("content"))
                if typed.strip() or extra:
                    close()
                for desc, text in extra:
                    b.prompt(text, ms, desc)
                if typed.strip():
                    b.prompt(typed, ms)
            elif role == "assistant":
                m = current(ms)
                b.text(m, content_text(p.get("content")))
                b.touch(m, ms)
        elif kind == "reasoning":
            m = current(ms)
            text = "\n\n".join(x for x in (content_text(p.get("summary")), content_text(p.get("content"))) if x)
            b.reasoning(m, text, ms)
            b.touch(m, ms)
        elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
            m = current(ms)
            call_id = p.get("call_id") or p.get("id")
            if kind == "function_call":
                try:
                    args = json.loads(p.get("arguments") or "{}")
                except ValueError:
                    args = {"arguments": p.get("arguments")}
                name, inp = map_tool(p.get("name"), args if isinstance(args, dict) else {"arguments": args})
            elif kind == "local_shell_call":
                name, inp = map_tool("local_shell", (p.get("action") or {}))
            elif p.get("name") == "apply_patch":
                name, inp = "patch", {"patchText": p.get("input", "")}
            elif p.get("name") == "exec":
                name, inp = "exec", {"code": p.get("input", "")}
            else:
                name, inp = p.get("name"), {"input": p.get("input", "")}
            b.tool(m, call_id, name, inp, ms, raw_finish="tool_calls")
            b.touch(m, ms)
        elif kind in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
            if p.get("call_id"):  # outputs without a call id are app bookkeeping, not tool results
                b.result(p["call_id"], output_text(p.get("output")), ms)
        elif kind == "web_search_call":
            m = current(ms)
            call_id = p.get("id") or "ws_%d" % ms
            b.tool(m, call_id, "websearch", p.get("action") or {}, ms, raw_finish="tool_calls")
            b.result(call_id, "", ms)  # the search ran server-side; its results are not in the rollout
            b.touch(m, ms)

    if first_ms is None:
        raise SystemExit("no messages found in the rollout")
    b.end_turn(last_ms, "succeeded")
    return b.session(title, directory, project_id, model, provider, first_ms, last_ms), b.stats
