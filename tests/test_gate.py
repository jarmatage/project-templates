"""Test the gate (tools/gate.py) and the hook that runs it, without a toolchain.

A stub stands in for `just`: it logs each recipe and fails those a test tells it
to. Every template has the same gate.py and verify.py, so the checks.py of the
Rust template, which needs no build tree, does for all; test_templates.py runs
the real recipes.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).parent.parent / "templates/rust"
QUICK = ["fmt", "lint", "test"]
FULL = [*QUICK, "deny", "docs", "doctest"]

STUB = """#!/bin/sh
case $1 in
  verify) shift; exec python3 tools/gate.py quick "$@" ;;
  check) shift; exec python3 tools/gate.py full "$@" ;;
esac
echo "$1" >>"$STUB/log"
[ "$1" != fmt ] || sed -i 's/ugly/pretty/' src/lib.rs
[ ! -f "$STUB/fail-$1" ] || { echo "$1 is broken"; exit 1; }
"""


class Project:
    def __init__(self, tmp: Path, sub: str = "") -> None:
        self.stub = tmp / "stub"
        self.stub.mkdir()
        (self.stub / "just").write_text(STUB)
        (self.stub / "just").chmod(0o755)
        (self.stub / "rustc").write_text("#!/bin/sh\necho rustc 1.0\n")
        (self.stub / "rustc").chmod(0o755)
        self.top = tmp / "repo"
        self.root = self.top / sub
        self.root.mkdir(parents=True)
        for name in ["tools", ".claude", ".gitignore"]:
            source, target = TEMPLATE / name, self.root / name
            shutil.copytree(source, target) if source.is_dir() else shutil.copy(source, target)
        self.write("src/lib.rs", "one")
        self.write("README.md", "read me")
        self.env = {k: v for k, v in os.environ.items() if k != "CI" and not k.startswith("GIT_")}
        self.env |= {
            "PATH": f"{self.stub}:{os.environ['PATH']}",
            "STUB": str(self.stub),
            "CLAUDE_PROJECT_DIR": str(self.root),
        }
        self.git("init", "--quiet", cwd=self.top)
        self.commit()

    def write(self, name: str, text: str, root: Path | None = None) -> None:
        path = (root or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        command = ["git", *identity, *args]
        return subprocess.run(
            command, cwd=cwd or self.root, env=self.env, check=True, capture_output=True, text=True
        ).stdout

    def commit(self) -> None:
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message=x")

    def fail(self, recipe: str, *, broken: bool = True) -> None:
        flag = self.stub / f"fail-{recipe}"
        flag.touch() if broken else flag.unlink()

    def ran(self) -> list[str]:
        """The recipes that ran since the last call."""
        log = self.stub / "log"
        recipes = log.read_text().split() if log.exists() else []
        log.unlink(missing_ok=True)
        return recipes

    def gate(self, *args: str, cwd: Path | None = None, **env: str) -> subprocess.CompletedProcess[str]:
        command = ["python3", "tools/gate.py", *args]
        return subprocess.run(
            command, cwd=cwd or self.root, env=self.env | env, check=False, capture_output=True, text=True
        )

    def hook(self, event: str, cwd: Path | None = None, **fields: object) -> subprocess.CompletedProcess[str]:
        """Run the hook as settings.json does."""
        settings = json.loads((self.root / ".claude/settings.json").read_text())
        command = settings["hooks"][event][0]["hooks"][0]["command"]
        payload = {"hook_event_name": event, "session_id": "s", "cwd": str(cwd or self.root), **fields}
        return subprocess.run(
            ["sh", "-c", command], input=json.dumps(payload), env=self.env, check=False, capture_output=True, text=True
        )

    def turn(self, edit: Callable[[], None] | None = None) -> int:
        self.hook("UserPromptSubmit")
        if edit:
            edit()
        return self.hook("Stop").returncode


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


def test_a_check_runs_once_for_the_same_content(project: Project) -> None:
    assert project.gate("quick").returncode == 0
    assert project.ran() == QUICK
    assert "nothing is due" in project.gate("quick").stdout
    assert project.ran() == []
    assert project.gate("full").returncode == 0
    assert sorted(project.ran()) == ["deny", "docs", "doctest"]
    assert project.gate("due").stdout == "nothing is due\n"
    project.write("src/lib.rs", "two")
    project.gate("full")
    assert sorted(project.ran()) == sorted(set(FULL) - {"deny"})  # It reads only manifests.
    project.write("src/lib.rs", "one")
    project.gate("full")
    assert project.ran() == []  # This content has passed before.
    project.gate("full", "--force")
    assert sorted(project.ran()) == sorted(FULL)


def test_files_no_check_reads_leave_nothing_due(project: Project) -> None:
    project.gate("full")
    project.ran()
    for name in ["README.md", "docs/guide.md", ".claude/settings.local.json", "LICENSE"]:
        project.write(name, "changed")
    project.gate("full")
    assert project.ran() == []
    project.write("tests/data/new-kind-of.file", "x")
    project.gate("quick")
    assert project.ran() == QUICK


def test_a_failure_stops_the_gate_and_stays_due(project: Project) -> None:
    project.fail("lint")
    failed = project.gate("full")
    assert failed.returncode == 1
    assert "lint is broken" in failed.stderr
    assert "`just lint` failed." in failed.stderr
    assert project.ran() == ["fmt", "lint"]
    assert "lint" in project.gate("due").stdout
    project.fail("lint", broken=False)
    assert project.gate("full").returncode == 0
    assert "fmt" not in project.ran()


def test_ci_checks_the_format_and_shows_all_failures(project: Project) -> None:
    project.fail("fmt-check")
    project.fail("test")
    failed = project.gate("full", CI="true")
    assert failed.returncode == 1
    assert "`just fmt-check` failed." in failed.stderr
    assert "`just test` failed." in failed.stderr
    ran = project.ran()
    assert "fmt" not in ran
    assert "docs" in ran


@pytest.mark.parametrize("sub", ["", "packages/one"])
def test_a_commit_takes_in_what_formatting_changes(tmp_path: Path, sub: str) -> None:
    project = Project(tmp_path, sub)
    project.write("src/lib.rs", "ugly")
    project.write("src/unstaged.rs", "x")
    project.git("add", "src/lib.rs")
    assert project.gate("quick", "--stage").returncode == 0
    assert project.git("show", ":./src/lib.rs") == "pretty"
    assert "unstaged" not in project.git("diff", "--cached", "--name-only")


def test_a_turn_without_edits_runs_nothing(project: Project) -> None:
    assert project.turn() == 0
    assert project.ran() == []
    project.write("src/lib.rs", "changed between turns: a pull, another branch")
    assert project.turn() == 0
    assert project.ran() == []


def test_a_turn_with_edits_ends_with_the_quick_gate(project: Project) -> None:
    assert project.turn(lambda: project.write("src/lib.rs", "two")) == 0
    assert project.ran() == QUICK
    assert project.turn() == 0
    assert project.ran() == []


def test_the_edits_of_an_interrupted_turn_are_checked_later(project: Project) -> None:
    project.hook("UserPromptSubmit")
    project.write("src/lib.rs", "two")
    assert project.turn() == 0  # The interrupted turn had no Stop event.
    assert project.ran() == QUICK


def test_a_failure_goes_back_to_claude_until_it_gives_up(project: Project) -> None:
    project.fail("test")
    project.hook("UserPromptSubmit")
    project.write("src/lib.rs", "0")
    first = project.hook("Stop")
    assert first.returncode == 2
    assert "test is broken" in first.stderr
    unchanged = project.hook("Stop", stop_hook_active=True)
    assert unchanged.returncode == 1
    assert "nothing was changed" in unchanged.stderr
    codes = []
    for attempt in "123":
        project.write("src/lib.rs", attempt)
        codes.append(project.hook("Stop", stop_hook_active=True).returncode)
    assert codes == [2, 2, 1]
    project.fail("test", broken=False)
    project.ran()
    assert project.turn() == 0  # Still to be checked, though this turn changed nothing.
    assert "test" in project.ran()


def test_stop_waits_for_subagents_and_leaves_a_running_gate_alone(project: Project) -> None:
    project.hook("UserPromptSubmit")
    project.write("src/lib.rs", "two")
    running = [{"type": "subagent", "status": "running"}]
    assert project.hook("Stop", background_tasks=running).returncode == 0
    with open(project.top / ".git/gate-notes/lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert project.hook("Stop").returncode == 0
    assert project.ran() == []
    assert project.hook("Stop").returncode == 0
    assert project.ran() == QUICK


@pytest.mark.parametrize("sub", ["", "packages/one"])
def test_a_subagent_answers_for_its_own_worktree(tmp_path: Path, sub: str) -> None:
    project = Project(tmp_path, sub)
    top = project.root / ".claude/worktrees/w"
    project.git("worktree", "add", "--quiet", str(top))
    tree = top / sub
    project.hook("SubagentStart", cwd=tree, agent_id="a")
    project.write("src/lib.rs", "two", root=tree)
    project.fail("lint")
    failed = project.hook("SubagentStop", cwd=tree, agent_id="a")
    assert failed.returncode == 2
    assert "give your whole report again" in failed.stderr
    project.fail("lint", broken=False)
    project.write("src/lib.rs", "three", root=tree)
    assert project.hook("SubagentStop", cwd=tree, agent_id="a", stop_hook_active=True).returncode == 0
    project.ran()
    # What passed in the worktree has passed for the main checkout.
    project.write("src/lib.rs", "three")
    assert project.gate("quick").returncode == 0
    assert project.ran() == []


def test_a_subagent_in_the_main_checkout_answers_for_nothing(project: Project) -> None:
    project.hook("SubagentStart", agent_id="a")
    project.write("src/lib.rs", "two")
    project.fail("lint")
    assert project.hook("SubagentStop", agent_id="a").returncode == 0
    assert project.ran() == []


def test_the_hook_is_silent_without_a_gate_or_a_repository(project: Project) -> None:
    (project.root / "tools/gate.py").unlink()
    assert project.turn() == 0
    shutil.rmtree(project.top / ".git")
    assert project.turn() == 0
    (project.root / ".claude/hooks/verify.py").unlink()
    assert project.turn() == 0
