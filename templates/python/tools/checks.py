"""The checks of this project, and what each reads. See gate.py, which runs them."""

import re
from typing import NamedTuple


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
    return []


# Lines of a failed run that say nothing about the failure.
NOISE = re.compile(r"\s*$|error: [Rr]ecipe ")

# No build, linter or test reads these, nor the Markdown at the top. Any other
# file, a new one included, counts as read. Take an entry out when that changes,
# as when a README becomes a doctest.
APART = (".claude/", ".github/", ".vscode/", "docs/", "tools/gate.py", "tools/checks.py")
APART_FILES = (".copier-answers.yml", ".pre-commit-config.yaml", "LICENSE", "mkdocs.yml")


def code(path):
    top_markdown = "/" not in path and path.endswith(".md")
    return not (top_markdown or path.startswith(APART) or path in APART_FILES)


def site(path):
    """What the documentation is built from: docstrings too."""
    return code(path) or path.startswith("docs/") or path.endswith((".md", "mkdocs.yml"))


FMT = Check("fmt", "fmt", code)
LINT = Check("lint", "lint", code)
TYPES = Check("typecheck", "typecheck", code)
TEST = Check("test", "test", code)
DOCS = Check("docs", "docs", site)
PREPARE = None  # A recipe that comes before all but formatting.

# After formatting, these steps run one after the other, and the checks of a step
# side by side. The quick gate stops here,
QUICK = [[LINT, TYPES, TEST]]
# the full one goes on.
FULL = [[DOCS]]
