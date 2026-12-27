#!/usr/bin/env python3
"""Run the checks that are due: `just verify` the quick ones, `just check` all.

A check that passes leaves a note, named by a hash of what it reads, in the git
directory that all worktrees share. It is due again when that changes, so no
hook, commit or agent repeats it on the same content. What the checks of this
project are, and what each reads, is in checks.py; this file comes from the
project template and is the same in every project. CI starts without notes, so
it runs everything.
"""

import argparse
import fcntl
import functools
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True  # No __pycache__ beside checks.py.
import checks  # noqa: E402


def output(*cmd, **kw):
    done = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if done.returncode:
        sys.exit(f"{' '.join(map(str, cmd))}: {done.stderr or done.stdout}")
    return done.stdout


ROOT = Path(__file__).resolve().parent.parent
COMMON = output("git", "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
NOTES = Path(COMMON, "gate-notes")
CI = bool(os.environ.get("CI"))
# A commit hook runs with GIT_DIR and GIT_INDEX_FILE set, which are not for a
# check that calls git itself, as CMake does to fetch dependencies.
GIT_ENV = output("git", "rev-parse", "--local-env-vars").split()
ENV = {k: v for k, v in os.environ.items() if k not in GIT_ENV} | checks.ENV
# clang-tidy, which has a note for each file, in the projects with C++ code.
TIDY = getattr(checks, "TIDY", None)


def digest(*parts):
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:20]


def note(name, *content):
    """The note that says a check passed on this content."""
    return NOTES / f"{re.sub(r'[^A-Za-z0-9]+', '-', name).strip('-')}.{digest(*content)}"


def snapshot():
    """The content of the working tree, {path: mode and blob}, without ignored files."""
    index = Path(
        output("git", "rev-parse", "--path-format=absolute", "--git-path", "index").strip()
    )
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ | {"GIT_INDEX_FILE": f"{tmp}/index"}
        if index.exists():
            shutil.copy2(index, f"{tmp}/index")
        output("git", "add", "--all", "--", ".", cwd=ROOT, env=env)
        listing = output("git", "ls-files", "--stage", "-z", cwd=ROOT, env=env)
    entries = (line.split("\t", 1) for line in listing.split("\0") if line)
    return {path: blob for blob, path in entries}


@functools.lru_cache(maxsize=None)
def surroundings():
    """What the checks depend on that git does not track: downloads and tools."""
    found = []
    for directory in checks.DOWNLOADS:
        for path in sorted((ROOT / directory).rglob("*")):
            if path.is_file():
                stat = path.stat()
                found.append((str(path.relative_to(ROOT)), stat.st_size, stat.st_mtime_ns))
    return found, checks.tools(ROOT)


def failure(recipe, text):
    """What an agent needs to fix it, with the rest in a file."""
    if CI:
        return f"{text}\n`just {recipe}` failed."
    log = NOTES / f"last-failure-{recipe}.txt"
    log.write_text(text)
    lines = [line[:400] for line in text.splitlines() if not checks.NOISE.match(line)]
    if len(lines) > 60:
        lines = [*lines[:45], f"[{len(lines) - 60} more lines in {log}]", *lines[-15:]]
    return "\n".join([*lines, f"`just {recipe}` failed."])


def steps(what):
    return checks.QUICK + (checks.FULL if what == "full" else [])


class Gate:
    def __init__(self, force=False, stage=False):
        self.force, self.stage, self.files = force, stage, snapshot()
        self.ran, self.failed = [], []
        self.lock = threading.Lock()

    def content(self, reads, files=None):
        files = self.files if files is None else files
        return [(p, files[p]) for p in sorted(files) if reads(p)], surroundings()

    def is_due(self, check):
        return self.force or not note(check.name, self.content(check.reads)).exists()

    def prepare(self, recipe):
        """Configure or build the dev tree, without a note: the tree may have gone."""
        done = subprocess.run(
            ["just", recipe],
            cwd=ROOT,
            env=ENV,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if done.returncode:
            self.failed.append(failure(recipe, done.stdout))
        return not done.returncode

    def tidy(self):
        """clang-tidy on the files as they are. This reads the compile commands of the dev tree."""
        return TIDY.look(ROOT, self.files, note, ENV)

    def run_tidy(self, what):
        began = time.monotonic()
        tidy = self.tidy()
        due = tidy.due(what, self.force)
        if due:
            self.done(TIDY.recipe, tidy.run(due), began, f" ({len(due)} files)")

    def run(self, check):
        """Run a check if it is due, and note that all with the same recipe have passed."""
        if not self.is_due(check):
            return
        began = time.monotonic()
        recipe = "fmt-check" if CI and check is checks.FMT else check.recipe
        done = subprocess.run(
            ["just", recipe],
            cwd=ROOT,
            env=ENV,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if done.returncode:
            self.done(recipe, done.stdout or "It printed nothing.", began)
            return
        if check is checks.FMT:
            self.restage()
        self.done(recipe, "", began)
        after = snapshot()
        for same in [checks.FMT] + [c for step in steps("full") for c in step if c is not TIDY]:
            if same.recipe == check.recipe:
                content = self.content(same.reads)
                if content == self.content(same.reads, after):  # Not edited meanwhile.
                    note(same.name, content).touch()

    def done(self, recipe, error, began, more=""):
        with self.lock:
            if error:
                self.failed.append(failure(recipe, error))
                return
            self.ran.append(f"{recipe}{more} {time.monotonic() - began:.0f}s")
            if CI or sys.stdout.isatty():
                print("passed:", self.ran[-1], flush=True)

    def restage(self):
        """Go on with the formatted files, and put them into the commit being made."""
        before, self.files = self.files, snapshot()
        staged = output("git", "diff", "--cached", "--name-only", "--relative", "-z", cwd=ROOT)
        moved = [
            p for p in staged.split("\0") if p in self.files and self.files[p] != before.get(p)
        ]
        if self.stage and moved:
            output("git", "add", "--", *moved, cwd=ROOT)

    def everything(self, what, files=None):
        """The note that the whole gate passed, which spares even configuring."""
        parts = [checks.FMT] + [c for step in steps(what) for c in step]
        content = self.content(lambda path: any(c.reads(path) for c in parts), files)
        return note(f"gate-{what}", content)

    def go(self, what):
        if not self.force and self.everything(what).exists():
            return
        self.run(checks.FMT)
        # One CI run shows all that fails; elsewhere the first failure is fixed first.
        if self.failed and not CI:
            return
        if checks.PREPARE and not self.prepare(checks.PREPARE):
            return
        for step in steps(what):
            # Those of one step run side by side, and a step only if those before it passed.
            with ThreadPoolExecutor() as pool:
                jobs = [
                    pool.submit(self.run_tidy, what) if c is TIDY else pool.submit(self.run, c)
                    for c in step
                ]
            for job in jobs:
                job.result()
            if self.failed and not CI:
                return
        if not self.failed:
            after = snapshot()
            for passed in {"quick", what}:  # The full gate includes the quick one.
                if self.everything(passed) == self.everything(passed, after):
                    self.everything(passed).touch()


def print_due():
    gate = Gate()
    if gate.everything("full").exists():
        print("nothing is due")
        return
    if TIDY and not gate.prepare("configure-dev"):
        sys.exit("\n".join(gate.failed))
    for title, parts, what in (
        ("just verify", [[checks.FMT], *checks.QUICK], "quick"),
        ("just check, besides", checks.FULL, "full"),
    ):
        due = []
        for check in (c for step in parts for c in step):
            if check is not TIDY:
                due += [check.name] if gate.is_due(check) else []
            elif files := gate.tidy().due(what):
                due.append(f"{TIDY.recipe} of {len(files)} files")
        print(f"{title}: {', '.join(due) or '-'}")


def lint(paths):
    """Lint the files given, due or not, beside a gate if one is running."""
    gate = Gate()
    if not gate.prepare("configure-dev"):
        sys.exit("\n".join(gate.failed))
    tidy = gate.tidy()
    paths = [os.path.relpath(Path(path).resolve(), ROOT) for path in paths]
    if unknown := [p for p in paths if p not in tidy.sources]:
        sys.exit(f"not a source file that clang-tidy reads: {', '.join(unknown)}")
    if text := tidy.run(paths):
        sys.exit(failure(TIDY.recipe, text))


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "what",
        choices=["quick", "full", "due", "digest"] + ["lint"] * bool(TIDY),
        help="run the quick checks or all; say which are due; print a hash of the working tree"
        + "; run clang-tidy" * bool(TIDY),
    )
    if TIDY:
        parser.add_argument(
            "files", nargs="*", help="what to lint, due or not (default: all that is due)"
        )
    parser.add_argument("--force", action="store_true", help="run every check, passed or not")
    parser.add_argument(
        "--stage", action="store_true", help="stage what formatting changes in staged files"
    )
    args = parser.parse_args()
    NOTES.mkdir(exist_ok=True)

    if args.what == "digest":
        print(digest(sorted(snapshot().items())))
        return
    if args.what == "due":
        print_due()
        return
    if args.what == "lint" and args.files:
        lint(args.files)
        return

    # One gate at a time in all worktrees: two would slow each other down, and
    # often the second finds that the first has done its work.
    with open(NOTES / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        start, gate = time.monotonic(), Gate(args.force, args.stage)
        if args.what != "lint":
            gate.go(args.what)
        elif gate.prepare("configure-dev"):
            gate.run_tidy("full")
        for old in NOTES.iterdir():
            if old.name != "lock" and old.stat().st_mtime < time.time() - 30 * 86400:
                old.unlink()
    if gate.failed:
        sys.exit("\n\n".join(gate.failed))
    took = f"[{time.monotonic() - start:.0f}s]"
    if gate.ran:
        print(f"all passed: {', '.join(gate.ran)} {took}")
    else:
        print(f"nothing is due: this content has passed {took}")


if __name__ == "__main__":
    main()
