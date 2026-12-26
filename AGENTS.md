# Agent instructions

Repo-wide instructions for AI coding agents (Codex, Copilot, Cursor, Claude,
and anything else that reads this file). The full guidance — build commands,
architecture map, async/ORM bridge rules, test organization, code style —
lives in [CLAUDE.md](CLAUDE.md). Read that first and follow all of it; the
rules below are the ones agents most often get wrong, repeated here so they
are never missed.

For orientation (privacy rules, running the app, the tox env map, CI, and a
repository map), see [README.md](README.md).

## Non-negotiables

- **Run tests only via tox** (`tox -e py313-django52-parallel-unit`, etc.).
  Never invoke pytest directly or through `.tox/` virtualenv paths.
- **Tests must be hermetic to credentials and live backends.** Never read
  real API keys, endpoints, or backend hosts from the surrounding
  environment, and never hardcode one into a test. A test needing a
  credential uses `patch.dict(os.environ, ...)` scoped to that test — never
  a module-level `os.environ[...]` write or `setdefault`, which leaks into
  every later test in the process. The parallel-unit conftest scrubs the ML
  provider env vars at collection start, and
  `test_ml_router.py::TestRouterHermeticity` fails if a backend registers
  from the environment anyway; when adding a new env-configured backend to
  `ml_models.py`, add its env vars to `_AMBIENT_BACKEND_ENV_VARS` in
  `tests/parallel-unit/conftest.py`. A unit test that makes a real network
  call to a provider is a bug, even when it passes.
- **No secrets anywhere in the repo** — not in code, tests, fixtures,
  migrations, or docs, and not as "temporary" values written process-wide
  via `os.environ`.
- **Format and type-check via tox**: `tox -e py313-black` to check
  formatting (fix with `black fighthealthinsurance fhi_users`),
  `tox -e mypy` for types.
- **Match the file you are editing** — naming, import style, comment
  density, and the async/ORM bridge conventions described in CLAUDE.md.
- **Register new experimental feature flags with `run_local.sh`.** When you
  add a setting that is read from the environment, off by default, and
  gates an unfinished feature, add its name to `EXPERIMENTAL_FLAGS` in
  `scripts/run_local.sh` as well, so `./scripts/run_local.sh
  --all-experiments` turns it on and lists it at startup. If it should stay
  out (it needs outside infrastructure, like the Temporal flags, or it is a
  kill switch), add it to the "Left out on purpose" comment there instead.
  Either way, also add an `Experiment` entry to
  `fighthealthinsurance/experiments.py` (with `all_experiments=False` for
  the left-out ones), so the staff Experiments page (`/timbit/help/experiments`)
  shows it, and list in its `needs` any other setting it does nothing
  without. Remove a flag's entries when you remove the flag:
  `tests/parallel-unit/test_run_local_experimental_flags.py` fails on a name
  `settings.py` no longer reads, or when the two lists disagree.
