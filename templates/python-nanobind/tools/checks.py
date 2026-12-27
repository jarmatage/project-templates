"""The checks of this project, and what each reads. See gate.py, which runs them."""

import os
import re
import subprocess
from typing import NamedTuple

from tidy import Tidy


class Check(NamedTuple):
    name: str
    recipe: str  # in the justfile
    reads: object  # whether it reads a path; if none of those changed, it is not run again


# Directories of git-ignored files that tests read, or are skipped without.
DOWNLOADS = ()
# Set for every check.
ENV = {}


def tools(root):
    """What the checks depend on besides files, such as the version of a compiler."""
    version = subprocess.run(
        [os.environ.get("CXX", "c++"), "--version"], cwd=root, capture_output=True, text=True
    )
    return [version.stdout]


# Lines of a failed run that say nothing about the failure.
NOISE = re.compile(
    r"\s*$|\d+ warnings? (generated|treated)|Suppressed \d+ warnings|Use -header-filter"
    r"|\[\d+/\d+\] |ninja: (Entering|no work)|\s*Start +\d+: | *\d+/\d+ Test .*(Passed|Skipped)"
    r"|Executing workflow step|Test project |Preset CMake variables|  [A-Z_]+(:\w+)?="
    r"|-- |error: [Rr]ecipe "
)

# No build, linter or test reads these, nor the Markdown at the top. Any other
# file, a new one included, counts as read. Take an entry out when that changes,
# as when a README becomes a doctest.
APART = (
    ".claude/",
    ".github/",
    ".vscode/",
    "docs/",
    "tools/gate.py",
    "tools/checks.py",
    "tools/tidy.py",
)
APART_FILES = (
    ".clangd",
    ".copier-answers.yml",
    ".pre-commit-config.yaml",
    "LICENSE",
    "mkdocs.yml",
)


def code(path):
    top_markdown = "/" not in path and path.endswith(".md")
    return not (top_markdown or path.startswith(APART) or path in APART_FILES)


def builds(path):
    return code(path) and not path.endswith((".clang-tidy", ".clang-format"))


def native(path):
    """What the C++ core and its tests are built from: not the Python package and its tests."""
    return builds(path) and not path.startswith(("src/", "tests/"))


def python(path):
    """What ruff reads."""
    return builds(path) and not path.startswith(("cpp/", "cmake/", "CMake"))


def site(path):
    """What the documentation is built from: docstrings too."""
    return builds(path) or path.startswith("docs/") or path.endswith((".md", "mkdocs.yml"))


# ty and pytest read the C++ code too: they run against the built extension.
FMT = Check("fmt", "fmt", code)
TEST_CPP = Check("test-cpp", "run-tests-cpp", native)
LINT_PY = Check("lint-py", "lint-py", python)
TYPES = Check("typecheck", "typecheck", builds)
TEST_PY = Check("test-py", "test-py", builds)
SAN = Check("test-san", "test-san", native)
DOCS = Check("docs", "docs", site)
# clang-tidy: in the quick gate for the files that changed, in the full one for
# all that a change can reach, or for all if nanobind may have changed (uv.lock).
TIDY = Tidy(
    "lint-cpp",
    roots=("cpp/",),
    includes=("cpp/include", "cpp/src", "cpp/tests"),
    also=("uv.lock",),
)
PREPARE = "build-dev"  # A recipe that comes before all but formatting.

# After formatting and the dev build, these steps run one after the other, and the checks of a step
# side by side. The quick gate stops here,
QUICK = [[TEST_CPP, TIDY, LINT_PY, TYPES, TEST_PY]]
# the full one goes on.
FULL = [[TIDY, SAN, DOCS]]
