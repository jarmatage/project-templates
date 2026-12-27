# project-templates

A Claude Code plugin that scaffolds new projects with
[copier](https://copier.readthedocs.io). Every template produces a small
working example package, the full toolchain for its language, and Claude Code
settings that teach Claude how to develop in it.

| Template | What you get |
| --- | --- |
| `python` | uv, ruff, ty, pytest + pytest-cov, MkDocs Material; library or application (as `uv init --lib` / `--package`) |
| `python-maturin` | the Python toolchain plus a Rust extension: maturin, PyO3 (abi3), cargo workspace with a pure-Rust core crate, clippy, rustfmt, nextest, llvm-cov, cargo-deny |
| `python-nanobind` | the Python toolchain plus a C++ extension: scikit-build-core, nanobind, CMake presets, Catch2, clang-format, clang-tidy, sanitizers, gcovr |
| `rust` | cargo, pinned toolchain, rustfmt, clippy (pedantic), nextest, llvm-cov, cargo-deny, rustdoc |
| `cpp` | pitchfork layout, CMake presets + Ninja, CPM.cmake, Catch2 v3, clang-format, clang-tidy, ASan/UBSan, gcovr, ccache, Doxygen |

All templates share a core set of verbs through [just](https://just.systems/),
and add a few where their toolchain needs them. Lint is strict (warnings are
errors); coverage is reported, not enforced. Git hooks run through
[prek](https://prek.j178.dev).

## Use

Install the plugin, then ask Claude to scaffold a project:

```claude
/plugin marketplace add jarmatage/project-templates
/plugin install project-templates@project-templates
/project-templates:scaffold rust ~/code/my-crate
```

The skill collects the answers, runs copier, then runs the new project's
`just setup` and `just check` to prove it works, and makes the initial commit
if you asked for one.

Without Claude:

```sh
uvx copier copy gh:jarmatage/project-templates my-project
```

Projects generated from a git URL can pull later template changes with
`uvx copier update`.

## Verbs

| Verb | `python` | `python-maturin` | `python-nanobind` | `rust` | `cpp` |
| --- | --- | --- | --- | --- | --- |
| `setup` | `uv sync` | `uv sync` (builds the extension) | `uv sync` (builds the extension), `cmake --preset dev` | `cargo fetch` | `cmake --preset dev` (downloads dependencies) |
| `fmt` | ruff safe fixes, `ruff format` | `cargo fmt`, ruff safe fixes, `ruff format` | `clang-format -i`, ruff safe fixes, `ruff format` | `cargo fmt` | `clang-format -i` |
| `fmt-check` | `ruff format --check` | `cargo fmt --check`, `ruff format --check` | `clang-format --dry-run --Werror`, `ruff format --check` | `cargo fmt --check` | `clang-format --dry-run --Werror` |
| `lint` | `ruff check` | `cargo clippy -D warnings`, `ruff check` | `lint-cpp`, `lint-py` | `cargo clippy -D warnings` | `clang-tidy` (the files that are due, or those given) |
| `lint-cpp`, `lint-py` | - | - | `clang-tidy` (the files that are due, or those given), `ruff check` | - | - |
| `typecheck` | `ty check` | `ty check` | stub freshness check (`nanobind.stubgen` + `diff`), `ty check` | - | - |
| `test` | `pytest` | `test-rust`, `doctest`, `test-py` | `test-cpp`, `test-py` | `cargo nextest run` | `dev` preset: build + run Catch2 |
| `test-py` | - | `pytest` | `pytest` | - | - |
| `test-rust` | - | `cargo nextest run` | - | - | - |
| `doctest` | - | `cargo test --doc` | - | `cargo test --doc` | - |
| `test-cpp` | - | - | `dev` preset: build + run Catch2 | - | - |
| `test-san` | - | - | `san` preset (ASan + UBSan) | - | `san` preset (ASan + UBSan) |
| `cov` | `pytest --cov` | `cargo llvm-cov nextest`, `pytest --cov` | `coverage` preset + `gcovr`, `pytest --cov` | `cargo llvm-cov nextest` | `coverage` preset + `gcovr` |
| `deny` | - | `cargo deny check` | - | `cargo deny check` | - |
| `docs` | `mkdocs build --strict` | `cargo doc` (`-D warnings`), `mkdocs build --strict` | `mkdocs build --strict` | `cargo doc` (`-D warnings`) | `doxygen` |
| `docs-serve` | `mkdocs serve` (live reload) | `mkdocs serve` (live reload) | `mkdocs serve` (live reload) | - | - |
| `build` | `uv build` (sdist + wheel) | `uv build` (sdist + wheel) | `uv build` (sdist + wheel) | `cargo build --release` | `release` preset |
| `stubs` | - | - | regenerate `_core.pyi` with `nanobind.stubgen` | - | - |
| **`verify`** | `fmt lint typecheck test` | `fmt lint typecheck test-rust test-py` | `fmt test typecheck lint-py`, `clang-tidy` on what changed | `fmt lint test` | `fmt test`, `clang-tidy` on what changed |
| **`check`** | `verify`, `docs` | `verify`, `doctest docs deny` | `verify`, all of `clang-tidy`, `test-san docs` | `verify`, `doctest docs deny` | `verify`, all of `clang-tidy`, `test-san` |

Every template also has `doctor`, which reports missing tools and setup steps,
`due`, which says which checks are left to run, and `default`, which lists the
recipes. `setup` also installs the git hooks. Rust and C++ have no `typecheck`
because the compiler does it during `lint` and `test`.

## Two gates

`verify` is the quick gate, for every commit and every turn of Claude that
changed files. `check` is the full one, for a branch before it is merged, and for
CI. Both run `tools/gate.py`, which needs `python3` and a git repository:

- A check that passes leaves a note in the git directory, named by a hash of the
  files it reads, and is not run again on the same content: not by a hook, a
  commit or an agent, nor in another worktree. `--force` runs it all the same.
- `tools/checks.py` lists the checks of the project and what each reads. A file
  it does not name counts as read, so a new kind of file is never missed.
- clang-tidy has a note for each file. The quick gate lints the files that
  changed and one user of each changed header; the full one lints every file that
  a change can reach.
- The gates format the code instead of failing on it, and a commit takes in what
  that changes in its files. With `CI` set they only check the format, and go on
  after a failure, to show all of them.

Tests run at each commit, so the C++ and Rust templates build them with `-O1`
(`opt-level = 1`): they run much faster, for a slower first build and fewer
variables in a debugger.

## Claude Code settings in generated projects

Kept deliberately small: one `CLAUDE.md`, one `.claude/settings.json` with two
short hook scripts, and `.claude/rules/` for what matters only to part of the code.

- **Verification** - `CLAUDE.md` says which checks run when and who runs them (so
  Claude does not run a gate to find out whether it is done), and what kind of
  test each change needs.
- **Hooks**
  - `SessionStart` runs `just doctor`, so Claude knows about missing tools up front.
  - `PreToolUse` blocks hand-edits of generated files (lockfiles, copier
    answers, generated stubs, vendored CPM.cmake) and says what to do instead.
  - `UserPromptSubmit` and `Stop` (`verify.py`) run `just verify` when a turn
    ends in which files changed, and hand failures back to Claude, giving up
    after three failed fix attempts. A turn that changed nothing runs nothing,
    even after a pull or a branch switch.
  - `SubagentStart` and `SubagentStop` do the same for a subagent that works in
    its own worktree.
- **Rules** - gotchas of one part of the code go in `.claude/rules/`, and load only
  when a file they are for is read. The C++ templates start with one on tests.
- **Language server** - the Python templates enable `astral@astral-sh` (ty).
- **Permissions** - `just` and the template's own toolchain commands are
  pre-allowed; build output directories are excluded from reads. Commands may take
  ten minutes, since a commit runs the tests.

The hooks work only when Claude Code is started in the project's directory, not
in a parent of it.

## Token cost

What a generated project costs in Claude's context, measured on a fresh render
with the default answers (tokens as reported by Claude Code's `/context` for
Claude Opus 5.6):

| Template | `CLAUDE.md` (every session) | Whole project (read once) |
| --- | --- | --- |
| `python` | 850 | 12,300 |
| `python-maturin` | 1,400 | 16,700 |
| `python-nanobind` | 1,400 | 22,400 |
| `rust` | 990 | 12,600 |
| `cpp` | 1,100 | 19,500 |

Only `CLAUDE.md` is loaded into every session; everything else is read on
demand. The whole-project figure counts every generated file before
`just setup` (so no lockfiles or build output) and leaves out the vendored
`cmake/CPM.cmake` in the two C++ templates (about 25,000 tokens, and never
worth reading). The gate and its hook are
about 7,000 to 10,000 of it, and rarely need reading.

## Develop

```sh
just test-fast       # render every template, test the gate with stubs (under a minute)
just test            # generate every template and run its gate (needs the toolchains)
just test -k rust    # one template
just validate        # check the plugin manifests
```

Layout: `copier.yml` holds the questions and selects `templates/<template>/`;
each template is a complete, independent tree.
