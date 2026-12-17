"""opencode-importer: turn a Claude Code or Codex session into an opencode session.

    opencode-importer claude <session-id | transcript.jsonl> [--import]
    opencode-importer codex  <session-id | rollout.jsonl>    [--import]

Writes the JSON that `opencode session export` produces; --import also loads it with
`opencode --standalone session import`.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys

from . import claude, codex
from .common import git_root_commit, read_jsonl

SOURCES = {"claude": claude, "codex": codex}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="opencode-importer", description=__doc__.split("\n\n")[0])
    ap.add_argument("source", choices=sorted(SOURCES), help="the agent the session comes from")
    ap.add_argument("session", help="session id or path to its transcript (.jsonl, or .jsonl.zst for archived Codex)")
    ap.add_argument("-o", "--output", help="output JSON (default: <session id>.opencode.json in the current folder)")
    ap.add_argument("--title", help="session title (default: the session's own title)")
    ap.add_argument("--directory", help="project folder (default: the session's working directory)")
    ap.add_argument("--provider", help="opencode provider id for the messages "
                                       "(default: anthropic for claude, the rollout's provider or openai for codex)")
    ap.add_argument("--model", help="model id (default: the model recorded in the session)")
    ap.add_argument("--project-id", help="opencode project id (default: the folder's git root commit; "
                                          "opencode re-derives it from the folder on import)")
    ap.add_argument("--no-parent", action="store_true", help="codex: leave out a fork's parent history")
    ap.add_argument("--seed", type=int, help="seed for the random part of ids (for reproducible output)")
    ap.add_argument("--import", dest="do_import", action="store_true",
                    help="also run `opencode --standalone session import` on the result")
    ap.add_argument("--opencode", default="opencode", help="opencode command for --import (default: opencode)")
    a = ap.parse_args(argv)

    src = SOURCES[a.source]
    path = src.find(a.session)
    rows = codex.load(path, not a.no_parent) if a.source == "codex" else read_jsonl(path)
    t_title, t_dir, t_model, t_provider = src.meta(rows)
    stem = os.path.basename(path).split(".jsonl")[0]
    title = a.title or t_title or stem
    directory = os.path.abspath(a.directory or t_dir or os.getcwd())
    model = a.model or t_model
    provider = a.provider or t_provider
    project_id = a.project_id or git_root_commit(directory) or "global"

    data, stats = src.convert(rows, title, directory, project_id, provider, model, a.seed)
    out = a.output or stem + ".opencode.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)

    print("%s -> %s" % (path, out), file=sys.stderr)
    print("session %s %r: %d messages %s" % (data["info"]["id"], title, len(data["messages"]),
                                              json.dumps(stats)), file=sys.stderr)
    cmd = [a.opencode, "--standalone", "session", "import", "--directory", directory, out]
    if not a.do_import:
        print("import with:\n  " + " ".join(cmd), file=sys.stderr)
        return 0
    if not shutil.which(a.opencode):
        print("%s not found on PATH; import with:\n  %s" % (a.opencode, " ".join(cmd)), file=sys.stderr)
        return 1
    return subprocess.run(cmd).returncode


if __name__ == "__main__":
    sys.exit(main())
