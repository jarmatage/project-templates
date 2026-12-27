"""Generate each template and run the generated project's own gate.

A template is only correct if a fresh project passes `just check`, so that is
what the slow test asserts; a case is skipped when a tool it needs is not on
PATH. The fast tests only render each case (and parse the rendered config files),
check the hook scripts and compare the files that are deliberate copies, catching
template errors in seconds. Run `just test-fast` (or `pytest -m "not slow"`) for
the quick checks alone.

The slow test shares compiler caches between cases through the environment only,
so generated projects stay self-contained: ccache (which the C++ templates already
use when installed) and, if it is on PATH, sccache for Rust.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from copier import run_copy

ROOT = Path(__file__).parent.parent
TEMPLATES = sorted(p.name for p in (ROOT / "templates").iterdir())

# A tool written as "a|b" is satisfied by either.
CXX = ["c++|g++|clang++"]
UV = ["uv"]
RUST = ["cargo", "cargo-nextest", "cargo-llvm-cov", "cargo-deny"]
NATIVE = [*CXX, "cmake", "ninja", "clang-format", "clang-tidy"]
CPP = [*NATIVE, "gcovr", "doxygen"]

# No trailing period, and a colon that YAML would read as a mapping.
AWKWARD_DESCRIPTION = "Parsing tools: fast & small, it's <all> here"

# name -> (copier answers, tools required on PATH, recipes to run after setup)
# `check` includes the docs (not those of cpp), the sanitizers and the dependency
# policy. Defaults run every recipe; variants run the gate for answers that change
# rendered code: a custom package_name, the oldest and newest Python, Apache-2.0,
# a description that needs quoting.
# The py315 cases skip the native tests, which do not depend on the Python version.
CASES: dict[str, tuple[dict[str, str], list[str], list[str]]] = {
    "python-lib": ({"template": "python", "python_kind": "lib"}, UV, ["check", "cov", "build"]),
    "python-app": ({"template": "python", "python_kind": "app"}, UV, ["check", "cov", "build"]),
    "python-maturin": ({"template": "python-maturin"}, UV + RUST, ["check", "cov", "build"]),
    "python-nanobind": ({"template": "python-nanobind"}, UV + NATIVE, ["check", "cov", "build"]),
    "rust": ({"template": "rust"}, RUST, ["check", "cov", "build"]),
    "cpp": ({"template": "cpp"}, CPP, ["check", "cov", "docs", "build"]),
    "python-lib-variant": (
        {"template": "python", "package_name": "demo_pkg", "python_version": "3.15", "license": "Apache-2.0"},
        UV,
        ["check"],
    ),
    "python-lib-description": (
        {"template": "python", "description": AWKWARD_DESCRIPTION},
        UV,
        ["check"],
    ),
    "python-maturin-variant": (
        {"template": "python-maturin", "package_name": "demo_pkg", "python_version": "3.11", "license": "Apache-2.0"},
        UV + RUST,
        ["check"],
    ),
    "python-maturin-py315": (
        {"template": "python-maturin", "python_version": "3.15"},
        UV + RUST,
        ["fmt-check", "lint", "typecheck", "test-py"],
    ),
    "python-nanobind-variant": (
        {"template": "python-nanobind", "package_name": "demo_pkg", "python_version": "3.11", "license": "Apache-2.0"},
        UV + NATIVE,
        ["check"],
    ),
    "python-nanobind-py315": (
        {"template": "python-nanobind", "python_version": "3.15"},
        UV + NATIVE,
        ["fmt-check", "lint", "typecheck", "test-py"],
    ),
    "rust-variant": ({"template": "rust", "package_name": "demo_crate", "license": "Apache-2.0"}, RUST, ["check"]),
    "cpp-variant": (
        {"template": "cpp", "package_name": "demo_ns", "cpp_standard": "20", "license": "Apache-2.0"},
        CPP,
        ["check", "docs"],
    ),
}


@pytest.fixture(scope="session")
def build_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, str]]:
    env = dict(os.environ)
    # This repo's own venv must not leak into the generated project's uv or PyO3.
    env.pop("VIRTUAL_ENV", None)
    env.pop("CI", None)  # the gate would check the format instead of fixing it
    # Every project sits at the same depth under pytest's temp root, so paths
    # relative to it match across cases and ccache can reuse objects (Catch2 above all).
    env["CCACHE_BASEDIR"] = str(tmp_path_factory.getbasetemp())
    env["CCACHE_NOHASHDIR"] = "1"  # the Debug presets use -g, which would hash the cwd
    if not shutil.which("sccache"):
        yield env
        return
    # A server spawned by cargo inherits run()'s captured pipes and holds them open
    # until it idles out, hanging the test. So start a dedicated one up front with
    # no inherited output, and keep it alive for the whole session.
    env["RUSTC_WRAPPER"] = "sccache"
    # A free port, so that neither a user's server nor another run of the tests is touched.
    with socket.create_server(("127.0.0.1", 0)) as free:
        env["SCCACHE_SERVER_PORT"] = str(free.getsockname()[1])
    env["SCCACHE_IDLE_TIMEOUT"] = "0"
    null = subprocess.DEVNULL

    def sccache(action: str, *, check: bool) -> None:
        subprocess.run(["sccache", action], env=env, check=check, stdin=null, stdout=null, stderr=null)

    sccache("--start-server", check=True)
    yield env
    sccache("--stop-server", check=False)


def run(project: Path, *command: str, env: dict[str, str] | None = None) -> None:
    result = subprocess.run(command, cwd=project, env=env, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        output = (result.stdout + result.stderr)[-4000:]
        pytest.fail(f"`{' '.join(command)}` failed in {project}:\n{output}")


def render(answers: dict[str, str], tmp_path: Path) -> Path:
    project = tmp_path / "demo-project"
    run_copy(
        str(ROOT),
        project,
        data={"project_name": "demo-project", **answers},
        defaults=True,
        vcs_ref="HEAD",
        quiet=True,
    )
    unrendered = [p for p in project.rglob("*") if "{{" in p.name or p.suffix == ".jinja"]
    assert not unrendered, f"unrendered template files: {unrendered}"
    for expected in ["CLAUDE.md", ".claude/settings.json", ".claude/hooks/verify.py", "tools/gate.py", "justfile", "LICENSE"]:
        assert (project / expected).is_file(), f"{expected} was not generated"
    # Answers are substituted into these formats as text, so prove each still parses.
    parsers = {".toml": tomllib.loads, ".json": json.loads, ".yml": yaml.safe_load, ".yaml": yaml.safe_load}
    for path in project.rglob("*"):
        if path.is_file() and path.suffix in parsers:
            try:
                parsers[path.suffix](path.read_text())
            except (ValueError, yaml.YAMLError) as error:  # the TOML and JSON errors are ValueErrors
                pytest.fail(f"{path.relative_to(project)} does not parse: {error}")
    return project


@pytest.mark.parametrize("case", CASES)
def test_template_renders(case: str, tmp_path: Path) -> None:
    render(CASES[case][0], tmp_path)


@pytest.mark.parametrize("template", TEMPLATES)
def test_description_is_quoted_where_needed(template: str, tmp_path: Path) -> None:
    project = render({"template": template, "description": AWKWARD_DESCRIPTION}, tmp_path)
    for init in project.glob("src/*/__init__.py"):
        # ruff's D415 wants the docstring's first line to end with punctuation.
        assert init.read_text().splitlines()[0] == f'"""{AWKWARD_DESCRIPTION}."""'


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("description", 'Say "hello"'),
        ("description", "back\\slash"),
        ("description", ""),
        ("author_name", 'Jo "J" Doe'),
        ("author_email", "not an address"),
    ],
)
def test_answers_that_would_break_quoting_are_rejected(field: str, value: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Validation error"):
        render({"template": "rust", field: value}, tmp_path)


# Files that CLAUDE.md calls deliberate copies, plus the config that the C++,
# Rust and Python templates share. A change to one must be made to all.
COPIES = {
    ".claude/hooks/verify.py": TEMPLATES,
    "tools/gate.py": TEMPLATES,
    ".pre-commit-config.yaml": TEMPLATES,
    "tools/tidy.py": ["cpp", "python-nanobind"],
    ".config/nextest.toml": ["rust", "python-maturin"],
    "LICENSE.jinja": TEMPLATES,
    "{{ _copier_conf.answers_file }}.jinja": TEMPLATES,
    "cmake/CPM.cmake": ["cpp", "python-nanobind"],
    ".clang-format": ["cpp", "python-nanobind"],
    ".clangd": ["cpp", "python-nanobind"],
    "deny.toml": ["rust", "python-maturin"],
    "rust-toolchain.toml.jinja": ["rust", "python-maturin"],
}


@pytest.mark.parametrize("name", COPIES)
def test_deliberate_copies_are_identical(name: str) -> None:
    first, *rest = [ROOT / "templates" / template / name for template in COPIES[name]]
    different = [str(p.relative_to(ROOT)) for p in rest if p.read_bytes() != first.read_bytes()]
    assert not different, f"differs from {first.relative_to(ROOT)}: {different}"


# template -> paths (relative to the project) whose edits the PreToolUse hook must block
PROTECTED = {
    "python": ["uv.lock", ".copier-answers.yml"],
    "python-maturin": ["uv.lock", "Cargo.lock", ".copier-answers.yml"],
    "python-nanobind": ["uv.lock", ".copier-answers.yml", "src/demo_project/_core.pyi"],
    "rust": ["Cargo.lock", ".copier-answers.yml"],
    "cpp": ["cmake/CPM.cmake", "build/dev/CMakeCache.txt", ".cache/cpm/x.cmake", ".copier-answers.yml"],
}


def protect(template: str, project: str, file_path: str) -> int:
    hook = ROOT / "templates" / template / ".claude/hooks/protect.sh"
    payload = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": file_path, "old_string": "a"}})
    env = {**os.environ, "CLAUDE_PROJECT_DIR": project}
    return subprocess.run(["sh", str(hook)], input=payload, env=env, capture_output=True, text=True, check=False).returncode


@pytest.mark.parametrize("template", TEMPLATES)
def test_protect_hook_blocks_only_generated_files(template: str) -> None:
    assert sorted(PROTECTED) == TEMPLATES
    # The project sits under directories named like the generated trees it protects.
    project = "/home/dev/build/.cache/demo-project"
    for path in PROTECTED[template]:
        assert protect(template, project, f"{project}/{path}") == 2, f"{path} was not blocked"
    for path in ["README.md", "src/demo_project/new_file.cpp", "tests/test_new.py", "justfile"]:
        assert protect(template, project, f"{project}/{path}") == 0, f"{path} was blocked"


@pytest.mark.slow
@pytest.mark.parametrize("case", CASES)
def test_generated_project_passes_its_gate(case: str, tmp_path: Path, build_env: dict[str, str]) -> None:
    _, tools, recipes = CASES[case]
    missing = [tool for tool in ["just", "git", *tools] if not any(map(shutil.which, tool.split("|")))]
    if missing:
        pytest.skip(f"missing tools: {', '.join(missing)}")

    project = render(CASES[case][0], tmp_path)
    run(project, "git", "init", "--quiet")
    run(project, "git", "add", "--all")
    run(project, "just", "setup", env=build_env)
    for recipe in recipes:
        run(project, "just", recipe, env=build_env)
        if recipe == "check":
            # Each check left its note: none changed a file that it or another reads.
            due = subprocess.run(["just", "due"], cwd=project, env=build_env, capture_output=True, text=True, check=False)
            assert due.stdout == "nothing is due\n", due.stdout + due.stderr

    # Build trees reach ~1 GB per project; keep only failed ones for inspection.
    shutil.rmtree(project)
