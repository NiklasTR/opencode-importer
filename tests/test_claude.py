import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from opencode_importer import claude  # noqa: E402


def ts(sec):
    return "2026-01-01T00:%02d:%02d.000Z" % (sec // 60, sec % 60)


def assistant(sec, mid, *blocks):
    return {"type": "assistant", "timestamp": ts(sec), "cwd": "/work",
            "message": {"id": mid, "model": "claude-test-1", "content": list(blocks),
                        "usage": {"input_tokens": 1, "output_tokens": 2}}}


def user(sec, content, **extra):
    r = {"type": "user", "timestamp": ts(sec), "cwd": "/work", "message": {"role": "user", "content": content}}
    r.update(extra)
    return r


ROWS = [
    {"type": "custom-title", "customTitle": "old title"},
    user(0, "first prompt"),
    assistant(1, "m1", {"type": "thinking", "thinking": "plan"}),
    assistant(1, "m1", {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls", "description": "x"}}),
    user(2, [{"type": "tool_result", "tool_use_id": "t1", "content": "a\nb"}]),
    {"type": "attachment", "timestamp": ts(3),
     "attachment": {"type": "queued_command", "prompt": "typed while busy", "origin": {"kind": "human"}}},
    assistant(4, "m2", {"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": "f"}}),
    user(5, [{"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "no"}],
              "is_error": True}]),
    assistant(6, "m3", {"type": "text", "text": "done"}),
    user(7, "<task-notification>\n<status>completed</status>\n</task-notification>"),
    assistant(8, "m4", {"type": "text", "text": "noted"}),
    {"type": "system", "subtype": "compact_boundary", "timestamp": ts(9), "compactMetadata": {"trigger": "auto"}},
    user(9, "summary of the above", isCompactSummary=True),
    user(10, "[Image: pasted]", isMeta=True),
    user(11, "second prompt"),
    assistant(12, "m5", {"type": "text", "text": "answer"}),
    {"type": "custom-title", "customTitle": "new title"},
    user(13, "side", isSidechain=True),
]


class ClaudeTest(unittest.TestCase):
    def setUp(self):
        self.data, self.stats = claude.convert(ROWS, "t", "/work", "p", "anthropic", "claude-test-1", seed=1)
        self.msgs = self.data["messages"]

    def test_message_sequence(self):
        self.assertEqual([m["type"] for m in self.msgs], [
            "user", "assistant", "user", "assistant", "assistant", "idle", "synthetic", "assistant", "idle",
            "compaction", "user", "assistant", "idle"])

    def test_tools(self):
        shell, edit = self.msgs[1]["content"][1], self.msgs[3]["content"][0]
        self.assertEqual(self.msgs[1]["content"][0]["type"], "reasoning")
        self.assertEqual((shell["name"], shell["state"]["input"]), ("shell", {"command": "ls"}))
        self.assertEqual(shell["state"]["status"], "completed")
        self.assertEqual(shell["state"]["content"][0]["text"], "a\nb")
        self.assertEqual((edit["name"], edit["state"]["status"]), ("Edit", "error"))
        self.assertEqual(self.msgs[1]["finish"], "tool-calls")
        self.assertEqual(self.msgs[4]["finish"], "stop")

    def test_compaction_and_synthetic(self):
        comp = self.msgs[9]
        self.assertEqual((comp["status"], comp["reason"], comp["summary"]), ("completed", "auto", "summary of the above"))
        self.assertEqual(self.msgs[6]["description"], "task notification")
        self.assertEqual(self.msgs[2]["text"], "typed while busy")

    def test_ids(self):
        ids = [m["id"] for m in self.msgs]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(set(ids)), len(ids))
        self.assertTrue(self.data["info"]["id"].startswith("ses_"))
        self.assertEqual(self.data["info"]["tokens"]["output"], 2 * 5)

    def test_meta(self):
        self.assertEqual(claude.meta(ROWS), ("new title", "/work", "claude-test-1", "anthropic"))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = os.path.join(d, "abc.jsonl"), os.path.join(d, "abc.json")
            with open(src, "w") as f:
                f.write("\n".join(json.dumps(r) for r in ROWS) + "\n")
            subprocess.run([sys.executable, "-m", "opencode_importer", "claude", src, "-o", out,
                            "--directory", d, "--seed", "1"], check=True, capture_output=True, cwd=ROOT)
            with open(out) as f:
                data = json.load(f)
            self.assertEqual(data["info"]["title"], "new title")
            self.assertEqual(data["info"]["location"]["directory"], d)
            self.assertEqual(data["info"]["projectID"], "global")
            self.assertEqual(data["info"]["model"], {"id": "claude-test-1", "providerID": "anthropic"})


if __name__ == "__main__":
    unittest.main()
