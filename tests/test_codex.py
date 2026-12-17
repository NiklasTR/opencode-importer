import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from opencode_importer import codex  # noqa: E402

P = "aaaaaaaa-0000-0000-0000-000000000001"
F = "aaaaaaaa-0000-0000-0000-000000000002"


def row(n, kind, payload):
    return {"timestamp": "2026-01-01T00:00:%02d.000Z" % n, "ordinal": n, "type": kind, "payload": payload}


def item(n, payload):
    return row(n, "response_item", payload)


def msg(n, role, *texts):
    kind = "output_text" if role == "assistant" else "input_text"
    return item(n, {"type": "message", "role": role, "content": [{"type": kind, "text": t} for t in texts]})


def usage(n):
    return row(n, "token_usage_record", {"usage": {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 5,
                                                   "reasoning_output_tokens": 2}})


PARENT = [
    row(0, "session_meta", {"id": P, "cwd": "/work", "model_provider": "openai"}),
    row(1, "turn_context", {"model": "gpt-test"}),
    msg(2, "user", "<environment_context>\n  <cwd>/work</cwd>\n</environment_context>", "first prompt"),
    item(3, {"type": "reasoning", "summary": [{"type": "summary_text", "text": "thinking"}], "encrypted_content": "x"}),
    msg(4, "assistant", "looking"),
    item(5, {"type": "custom_tool_call", "name": "exec", "call_id": "c1", "input": "text(1)"}),
    item(6, {"type": "function_call", "name": "exec_command", "call_id": "c2",
             "arguments": json.dumps({"cmd": "ls", "workdir": "/w"})}),
    usage(7),
    item(8, {"type": "custom_tool_call_output", "call_id": "c1", "output": [{"type": "input_text", "text": "ok"}]}),
    item(9, {"type": "function_call_output", "call_id": "c2", "output": "files"}),
    item(10, {"type": "custom_tool_call", "name": "apply_patch", "call_id": "c3", "input": "*** Begin Patch"}),
    item(11, {"type": "custom_tool_call_output", "call_id": "c3", "output": "Success"}),
    usage(12),
    msg(13, "assistant", "done"),
    usage(14),
    row(15, "event_msg", {"type": "task_complete"}),
    msg(16, "user", "# Files mentioned by the user:\n\n## a.py", "second prompt"),
    item(17, {"type": "function_call", "name": "wait", "call_id": "c4", "arguments": "{}"}),
    row(18, "compacted", {"message": "", "replacement_history": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "first prompt"}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "second prompt"}]},
        {"type": "compaction", "encrypted_content": "opaque"}]}),
    usage(19),
    row(20, "event_msg", {"type": "turn_aborted", "reason": "interrupted"}),
]

FORK = [
    row(16, "session_meta", {"id": F, "cwd": "/work", "forked_from_id": P, "forked_from_ordinal_exclusive": 16}),
    msg(17, "user", "Side conversation boundary.\n\nEverything before this boundary is inherited.", "fork prompt"),
    msg(18, "assistant", "fork answer"),
    usage(19),
    row(20, "event_msg", {"type": "task_complete"}),
]


class CodexTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        day = os.path.join(self.home.name, "sessions", "2026", "01", "01")
        os.makedirs(day)
        for sid, rows in ((P, PARENT), (F, FORK)):
            with open(os.path.join(day, "rollout-2026-01-01T00-00-00-%s.jsonl" % sid), "w") as f:
                f.write("\n".join(json.dumps(r) for r in rows) + "\n")
        self.old_root, codex.ROOT = codex.ROOT, self.home.name

    def tearDown(self):
        codex.ROOT = self.old_root
        self.home.cleanup()

    def convert(self, rows):
        return codex.convert(rows, "t", "/work", "p", "openai", "gpt-test", seed=1)[0]["messages"]

    def test_parent(self):
        msgs = self.convert(codex.load(codex.find(P)))
        self.assertEqual([m["type"] for m in msgs], [
            "user", "assistant", "assistant", "assistant", "idle", "synthetic", "user", "assistant", "compaction",
            "idle"])
        self.assertEqual(msgs[0]["text"], "first prompt")
        a1 = msgs[1]
        self.assertEqual([c["type"] for c in a1["content"]], ["reasoning", "text", "tool", "tool"])
        exe, sh = a1["content"][2], a1["content"][3]
        self.assertEqual((exe["name"], exe["state"]["input"], exe["state"]["content"][0]["text"]),
                         ("exec", {"code": "text(1)"}, "ok"))
        self.assertEqual((sh["name"], sh["state"]["input"]), ("shell", {"command": "ls", "workdir": "/w"}))
        self.assertEqual(a1["tokens"], {"input": 6, "output": 3, "reasoning": 2, "cache": {"read": 4, "write": 0}})
        self.assertEqual(msgs[2]["content"][0]["name"], "patch")
        self.assertEqual(msgs[2]["content"][0]["state"]["input"], {"patchText": "*** Begin Patch"})
        self.assertEqual(msgs[5]["description"], "files mentioned")
        self.assertEqual(msgs[7]["content"][0]["state"]["status"], "error")  # wait never returned
        summary = msgs[8]["summary"]
        self.assertIn("first prompt", summary)
        self.assertIn("second prompt", summary)
        self.assertIn("done", summary)
        self.assertEqual(msgs[9]["outcome"], "interrupted")
        ids = [m["id"] for m in msgs]
        self.assertEqual(ids, sorted(ids))

    def test_fork(self):
        msgs = self.convert(codex.load(codex.find(F)))
        self.assertEqual([m["type"] for m in msgs], [
            "user", "assistant", "assistant", "assistant", "idle", "synthetic", "user", "assistant", "idle"])
        self.assertEqual((msgs[5]["description"], msgs[6]["text"]), ("side conversation", "fork prompt"))
        alone = self.convert(codex.load(codex.find(F), with_parent=False))
        self.assertEqual([m["type"] for m in alone], ["synthetic", "user", "assistant", "idle"])

    def test_meta(self):
        self.assertEqual(codex.meta(codex.load(codex.find(P))), ("first prompt", "/work", "gpt-test", "openai"))

    def test_cli(self):
        out = os.path.join(self.home.name, "out.json")
        env = dict(os.environ, CODEX_HOME=self.home.name)
        subprocess.run([sys.executable, "-m", "opencode_importer", "codex", F, "-o", out, "--provider", "gateway",
                        "--seed", "1"], check=True, capture_output=True, cwd=ROOT, env=env)
        with open(out) as f:
            data = json.load(f)
        self.assertEqual(data["info"]["model"], {"id": "gpt-test", "providerID": "gateway"})
        self.assertEqual(data["info"]["location"]["directory"], "/work")
        self.assertEqual(len(data["messages"]), 9)


if __name__ == "__main__":
    unittest.main()
