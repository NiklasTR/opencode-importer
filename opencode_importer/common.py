"""Shared pieces: opencode ids, a message builder, and reading/writing files."""

import datetime as dt
import json
import random
import shutil
import string
import subprocess

B62 = string.digits + string.ascii_uppercase + string.ascii_lowercase
MASK48 = (1 << 48) - 1


def empty_tokens():
    return {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}


def ms_of(ts):
    """ISO-8601 timestamp -> epoch milliseconds."""
    return int(dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)


class Ids:
    """opencode ids: prefix + 12 hex digits of (ms * 4096 + counter) + 14 base62 characters.

    Message ids ascend; session ids descend so newer sessions sort first.
    """

    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        self.last_ms = 0
        self.counter = 0

    def _rand(self):
        return "".join(self.rng.choice(B62) for _ in range(14))

    def ascending(self, prefix, ms):
        """Return (id, ms), with ms clamped so ids and times never go backwards."""
        if ms <= self.last_ms:
            ms = self.last_ms
            self.counter += 1
        else:
            self.last_ms, self.counter = ms, 0
        return "%s_%012x%s" % (prefix, (ms * 4096 + self.counter) & MASK48, self._rand()), ms

    def descending(self, prefix, ms):
        return "%s_%012x%s" % (prefix, (~(ms * 4096)) & MASK48, self._rand())


class Builder:
    """Collects opencode session messages in order.

    Message types: user, synthetic, assistant (text / reasoning / tool parts), compaction, idle.
    """

    def __init__(self, seed=None):
        self.ids = Ids(seed)
        self.msgs = []
        self.stats = {"user": 0, "synthetic": 0, "assistant": 0, "compaction": 0, "idle": 0, "tool_calls": 0,
                      "tool_results_without_call": 0}
        self.tools = {}  # call id -> tool part

    def new(self, kind, ms, **fields):
        mid, ms = self.ids.ascending("msg", ms)
        m = {"id": mid, "time": {"created": ms}, "type": kind}
        m.update(fields)
        self.msgs.append(m)
        self.stats[kind] += 1
        return m

    def turn_open(self):
        """True while the last assistant message still waits on tool results."""
        for m in reversed(self.msgs):
            if m["type"] == "assistant":
                return m.get("finish") == "tool-calls"
            if m["type"] in ("user", "synthetic", "idle", "compaction"):
                return False
        return False

    def close_turn(self, ms, outcome="succeeded"):
        """Add an idle marker if the last message is an assistant reply that ended its turn."""
        if self.msgs and self.msgs[-1]["type"] == "assistant" and not self.turn_open():
            self.new("idle", ms, outcome=outcome)

    def end_turn(self, ms, outcome="succeeded"):
        """Add an idle marker for an explicit turn end, unless one is already there."""
        if self.msgs and self.msgs[-1]["type"] != "idle":
            self.new("idle", ms, outcome=outcome)

    def prompt(self, text, ms, synthetic=None):
        """A user prompt, or a synthetic message when `synthetic` names what it is."""
        self.close_turn(ms)
        if synthetic:
            return self.new("synthetic", ms, text=text, description=synthetic)
        return self.new("user", ms, text=text, files=[], agents=[])

    def assistant(self, ms, model, provider):
        m = self.new("assistant", ms, agent="build", model={"id": model, "providerID": provider},
                     content=[], finish="stop", rawFinish="end_turn")
        m["time"]["firstToken"] = m["time"]["created"]
        return m

    @staticmethod
    def touch(msg, ms):
        done = max(ms, msg["time"]["created"])
        msg["time"].update(streamed=done, completed=done)

    @staticmethod
    def text(msg, text):
        if text.strip():
            msg["content"].append({"type": "text", "text": text})

    @staticmethod
    def reasoning(msg, text, ms):
        if text.strip():
            msg["content"].append({"type": "reasoning", "text": text, "time": {"created": ms, "completed": ms}})

    def tool(self, msg, call_id, name, inp, ms, raw_finish="tool_use"):
        part = {"type": "tool", "id": call_id, "name": name, "executed": False,
                "state": {"status": "error", "input": inp,
                          "error": {"type": "unknown", "message": "No result was recorded for this call."}},
                "time": {"created": ms, "ran": ms}}
        msg["content"].append(part)
        self.tools[call_id] = part
        self.stats["tool_calls"] += 1
        msg["finish"], msg["rawFinish"] = "tool-calls", raw_finish
        return part

    def result(self, call_id, text, ms, error=False):
        part = self.tools.get(call_id)
        if part is None:
            self.stats["tool_results_without_call"] += 1
            return
        inp = part["state"]["input"]
        if error:
            part["state"] = {"status": "error", "input": inp,
                             "error": {"type": "tool", "message": text[:2000] or "error"},
                             "content": [{"type": "text", "text": text}]}
        else:
            part["state"] = {"status": "completed", "input": inp, "content": [{"type": "text", "text": text}],
                             "metadata": {"truncated": False}}
        part["time"]["completed"] = max(ms, part["time"]["created"])

    def compaction(self, ms, summary, model, provider, reason="auto"):
        return self.new("compaction", ms, status="completed", reason=reason,
                        model={"id": model, "providerID": provider}, summary=summary, cost=0, tokens=empty_tokens())

    def last_assistant_text(self):
        for m in reversed(self.msgs):
            if m["type"] == "assistant":
                texts = [c["text"] for c in m["content"] if c["type"] == "text"]
                if texts:
                    return "\n\n".join(texts)
        return ""

    def session(self, title, directory, project_id, model, provider, first_ms, last_ms):
        totals = empty_tokens()
        for m in self.msgs:
            if m["type"] == "assistant":
                tk = m.get("tokens", empty_tokens())
                for k in ("input", "output", "reasoning"):
                    totals[k] += tk.get(k, 0)
                for k in ("read", "write"):
                    totals["cache"][k] += tk.get("cache", {}).get(k, 0)
        info = {
            "id": self.ids.descending("ses", first_ms),
            "projectID": project_id,
            "agent": "build",
            "model": {"id": model, "providerID": provider},
            "cost": 0,
            "tokens": totals,
            "outcome": "succeeded",
            "time": {"created": first_ms, "updated": last_ms, "idle": last_ms},
            "title": title,
            "location": {"directory": directory},
        }
        return {"info": info, "messages": self.msgs}


def read_jsonl(path):
    """Read JSONL, decompressing .zst files with the zstd command if needed."""
    if path.endswith(".zst"):
        if not shutil.which("zstd"):
            raise SystemExit("%s is zstd-compressed; install zstd or decompress it first" % path)
        text = subprocess.run(["zstd", "-dc", path], capture_output=True, check=True).stdout.decode("utf-8")
    else:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    # split on newlines only: str.splitlines() would also split on U+2028 etc. inside JSON strings
    lines = text.split("\n")
    rows = []
    for line in lines:
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass  # a partially written last line in a live session
    return rows


def git_root_commit(directory):
    try:
        out = subprocess.run(["git", "-C", directory, "rev-list", "--max-parents=0", "HEAD"],
                             capture_output=True, text=True, timeout=30)
        lines = out.stdout.split()
        return lines[-1] if out.returncode == 0 and lines else None
    except (OSError, subprocess.SubprocessError):
        return None
