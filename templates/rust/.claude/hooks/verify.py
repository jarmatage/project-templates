#!/usr/bin/env python3
"""UserPromptSubmit, SubagentStart, Stop and SubagentStop hook: a turn that
changed files ends when `just verify` passes.

The main agent answers for the main checkout, once its subagents are done; a
subagent for its own worktree, or for nothing if it has none. A failure goes
back to the agent that can fix it (exit 2). Everything else is silent.
"""

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path


def locate(directory):
    """The checkout a directory is in, the path in it, and the git directory all worktrees share."""
    done = subprocess.run(
        ["git", "-C", directory, "rev-parse", "--path-format=absolute"]
        + ["--show-toplevel", "--git-common-dir", "--show-prefix"],
        capture_output=True,
        text=True,
    )
    if done.returncode:
        sys.exit()  # Not in a repository.
    top, common, prefix = done.stdout.split("\n")[:3]
    return top, common, prefix


event = json.load(sys.stdin)
subagent = event["hook_event_name"].startswith("Subagent")
top, common, prefix = locate(os.environ["CLAUDE_PROJECT_DIR"])
if subagent:
    # Here CLAUDE_PROJECT_DIR is still the main checkout.
    main_top, main_common = top, common
    top, common, _ = locate(event["cwd"])
    if top == main_top or common != main_common:
        sys.exit()  # It works in the main checkout, or in another repository.
root = Path(top, prefix)
if not (root / "tools/gate.py").exists():
    sys.exit()  # A commit from before the gate.
os.chdir(root)

who = event["agent_id"] if subagent else event["session_id"]
notes = Path(common, "gate-notes")
notes.mkdir(exist_ok=True)
start, tries = notes / f"start-{who}", notes / f"tries-{who}"


def digest():
    cmd = ["python3", "tools/gate.py", "digest"]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()


def settled():
    start.unlink(missing_ok=True)
    tries.unlink(missing_ok=True)
    sys.exit()


if event["hook_event_name"] in ("UserPromptSubmit", "SubagentStart"):
    # One that is still there is from a turn that was interrupted or failed the
    # check, whose changes are still to be checked.
    if not start.exists():
        start.write_text(digest())
    sys.exit()

tasks = event.get("background_tasks") or []
if not subagent and any(
    t.get("type") == "subagent" and t.get("status") == "running" for t in tasks
):
    sys.exit()  # Stop fires again when they have reported.
if start.exists() and start.read_text() == digest():
    settled()
if not subagent:
    with open(notes / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # A gate is running, most likely in the background of this session, and
            # can outlast this hook. `start` stays, so the next Stop checks.
            sys.exit()

# The content that failed in this turn, once for each attempt to fix it.
failed = tries.read_text().split() if event.get("stop_hook_active") and tries.exists() else []
if failed and failed[-1] == digest():
    sys.exit("`just verify` fails, and nothing was changed to fix it.")

done = subprocess.run(["just", "verify"], capture_output=True, text=True)
if done.returncode == 0:
    settled()

failed.append(digest())
tries.write_text("\n".join(failed))
if len(failed) > 3:
    sys.exit("`just verify` still fails after 3 attempts to fix it.")
print(done.stderr or done.stdout, file=sys.stderr)
print("Fix the cause, don't silence the check. If it can't be fixed, say why.", file=sys.stderr)
if subagent:
    print("Then give your whole report again: your last message replaces it.", file=sys.stderr)
sys.exit(2)
