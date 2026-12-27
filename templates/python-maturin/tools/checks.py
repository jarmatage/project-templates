"""The checks of this project, and what each reads. See gate.py, which runs them."""

import re
import subprocess
from typing import NamedTuple


class Check(NamedTuple):
    name: str
    recipe: str  # in the justfile
    reads: object  # whether it reads a path; if none of those changed, it is not run again


# Directories of git-ignored files that tests read, or are skipped without.
DOWNLOADS = ()
# Set for every check.
ENV = {"CARGO_TERM_QUIET": "true"}


def tools(root):
    """What the checks depend on besides files, such as the version of a compiler."""
    version = subprocess.run(["rustc", "--version"], cwd=root, capture_output=True, text=True)
    return [version.stdout]


# Lines of a failed run that say nothing about the failure.
NOISE = re.compile(
    r"\s*($|─+$|std(out|err) ─+$|Nextest run ID|Starting \d+ tests |running \d+ tests?$"
    r"|failures:$|test .* \.\.\. FAILED$|test result: |note: run with `RUST_BACKTRACE"
    r"|= note: `-D |= help: (for further information|to override)"
    r"|Blocking waiting for file lock|error: (could not compile|test run failed|[Rr]ecipe ))"
)

# No build, linter or test reads these, nor the Markdown at the top. Any other
# file, a new one included, counts as read. Take an entry out when that changes,
# as when a README becomes a doctest.
APART = (".claude/", ".github/", ".vscode/", "docs/", "tools/gate.py", "tools/checks.py")
APART_FILES = (
    ".copier-answers.yml",
    ".pre-commit-config.yaml",
    "LICENSE",
    "deny.toml",
    "mkdocs.yml",
)


def code(path):
    top_markdown = "/" not in path and path.endswith(".md")
    return not (top_markdown or path.startswith(APART) or path in APART_FILES)


def rust(path):
    """What the Rust crates are built from: not the Python package and its tests."""
    return code(path) and not path.startswith(("src/", "tests/", "pyproject.toml", "uv.lock"))


def site(path):
    """What the documentation is built from: docstrings too."""
    return code(path) or path.startswith("docs/") or path.endswith((".md", "mkdocs.yml"))


def dependencies(path):
    return path.endswith(("Cargo.toml", "Cargo.lock", "deny.toml", "justfile"))


# The Python checks read the Rust code too: they run against the built extension.
FMT = Check("fmt", "fmt", code)
LINT = Check("lint", "lint", code)
TEST_RUST = Check("test-rust", "test-rust", rust)
TYPES = Check("typecheck", "typecheck", code)
TEST_PY = Check("test-py", "test-py", code)
DOCTEST = Check("doctest", "doctest", rust)
DOCS = Check("docs", "docs", site)
DENY = Check("deny", "deny", dependencies)
PREPARE = None  # A recipe that comes before all but formatting.

# After formatting, these steps run one after the other, and the checks of a step
# side by side. The quick gate stops here,
QUICK = [[LINT], [TEST_RUST], [TYPES, TEST_PY]]
# the full one goes on.
FULL = [[DOCTEST, DOCS, DENY]]
