"""clang-tidy, file by file: which files it has to look at again. See gate.py."""

import functools
import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

INCLUDE = re.compile(r'^\s*#\s*include\s*["<]([^">]+)[">]', re.MULTILINE)
# Each clang-tidy can take a gigabyte of memory, so use half the cores.
JOBS = max(1, (os.cpu_count() or 1) // 2)


class Tidy:
    """What clang-tidy lints in this project: the .cpp and .hpp files under `roots`.

    `recipe` is the one that lints, `includes` the directories where a header is
    looked for, and a change of a file in `also` makes the full gate lint all.
    """

    def __init__(self, recipe, roots, includes, also=()):
        self.recipe, self.roots, self.includes, self.also = recipe, roots, includes, also

    def is_source(self, path):
        return path.startswith(self.roots) and path.endswith(".cpp")

    def is_header(self, path):
        return path.startswith(self.roots) and path.endswith(".hpp")

    def reads(self, path):
        return (
            self.is_source(path)
            or self.is_header(path)
            or path.startswith(("third_party/", "CMake", "cmake/"))
            or path.endswith(("/CMakeLists.txt", ".clang-tidy"))
            or path in self.also
        )

    def look(self, root, tracked, note, env):
        return Files(self, root, tracked, note, env)


class Files:
    """The files as they are now.

    In the full gate, every file is due of which the text, a header it includes,
    however indirectly, or its compile command has changed. In the quick one,
    only those whose own text has, and one file that includes each header whose
    own text has.
    """

    def __init__(self, tidy, root, tracked, note, env):
        self.tidy, self.root, self.note, self.env = tidy, root, note, env
        # Hashed here and not by git, to compare them with the files after a run.
        self.files = files = {
            p: self.blob_of(p)
            for p in tracked
            if tidy.is_source(p)
            or tidy.is_header(p)
            or p.startswith("third_party/")
            or Path(p).name == ".clang-tidy"
        }
        self.vendored = {}
        for path in files:
            if path.startswith("third_party/"):
                self.vendored.setdefault(Path(path).name, []).append(path)
        self.sources = [p for p in files if tidy.is_source(p)]
        version = subprocess.run(["clang-tidy", "--version"], capture_output=True, text=True)
        self.config = [
            version.stdout,
            [(p, files[p]) for p in sorted(files) if Path(p).name == ".clang-tidy"],
        ]
        self.also = [(p, self.blob_of(p)) for p in tidy.also]
        self.commands, self.others = self.compile_commands()
        self.included = functools.lru_cache(maxsize=None)(self.find_included)
        self.closures = {p: self.closure(p) for p in self.sources}

    def blob_of(self, path):
        try:
            return hashlib.sha256((self.root / path).read_bytes()).hexdigest()
        except FileNotFoundError:
            return ""

    def compile_commands(self):
        """{source: its command}, and all their options, for a source that has none:
        clang-tidy takes the command of a similar file."""
        commands, options = {}, set()
        text = (self.root / "build/dev/compile_commands.json").read_text()
        for entry in json.loads(text):
            command = entry["command"].replace(str(self.root), "")
            commands[os.path.relpath(entry["file"], self.root)] = command
            options |= {o for o in command.split() if o.startswith(("-D", "-I", "-std", "-W"))}
        return commands, sorted(options)

    def find_included(self, path):
        """The files of this repository that a file includes directly."""
        found = []
        text = (self.root / path).read_text(errors="replace") if self.files[path] else ""
        for name in INCLUDE.findall(text):
            places = [Path(path).parent, *self.tidy.includes]
            tries = [os.path.normpath(Path(place, name)) for place in places]
            own = [p for p in tries if p in self.files][:1]
            found += own or self.vendored.get(Path(name).name, [])
        return found

    def closure(self, path):
        seen, todo = {path}, [path]
        while todo:
            new = set(self.included(todo.pop())) - seen
            seen |= new
            todo += new
        return seen

    def full(self, path):
        content = [(p, self.files[p]) for p in sorted(self.closures[path])]
        command = self.commands.get(path, self.others)
        return self.note("tidy-full", self.config, self.also, command, path, content)

    def own(self, path):
        return self.note("tidy-own", self.config, path, self.files[path])

    def due(self, what, force=False):
        if what == "full":
            return [p for p in self.sources if force or not self.full(p).exists()]
        due = [p for p in self.sources if force or not self.own(p).exists()]
        covered = set().union(*(self.closures[p] for p in due))
        for header in sorted(p for p in self.files if self.tidy.is_header(p)):
            if header in covered or self.own(header).exists():
                continue
            users = [p for p in self.sources if header in self.closures[p]]
            if users:
                name = Path(header).stem
                # Its own source file if it has one, else the smallest that includes it.
                size = {p: (self.root / p).stat().st_size for p in users}
                best = min(users, key=lambda p: (Path(p).stem.split(".")[0] != name, size[p]))
                due.append(best)
                covered |= self.closures[best]
        return due

    def passed(self, path):
        self.full(path).touch()
        for read in self.closures[path]:
            if self.tidy.is_source(read) or self.tidy.is_header(read):
                self.own(read).touch()

    def lint(self, path):
        done = subprocess.run(
            ["clang-tidy", "-p", "build/dev", "--quiet", path],
            cwd=self.root,
            env=self.env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if done.returncode:
            return done.stdout or f"clang-tidy failed on {path} and printed nothing."
        if all(self.blob_of(p) == self.files[p] for p in self.closures[path]):
            self.passed(path)  # At once, so that an interrupted run is not lost.
        return ""

    def run(self, paths):
        """Lint files, the largest first so that none is left for the end; what failed."""
        paths = sorted(paths, key=lambda p: -(self.root / p).stat().st_size)
        with ThreadPoolExecutor(JOBS) as pool:
            # A finding in a header comes from every file that includes it: show it once.
            shown, texts = set(), []
            for text in pool.map(self.lint, paths):
                heads = {line for line in text.splitlines() if " error: " in line}
                if text and (not heads or heads - shown):
                    texts.append(text)
                shown |= heads
        return "\n".join(texts)
