# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Fight Health Insurance is a Django application that helps patients appeal health insurance denials. It combines a web interface with ML model integration to generate persuasive appeal letters. The system supports both synchronous and asynchronous workflows, with WebSocket streaming for real-time appeal generation.

## Build & Development Commands

```bash
# Install dependencies (Option A: Conda; it does not install pandoc, Node 22.23.4+ or mkcert, see README.md)
micromamba env create -f environment.yml
micromamba activate fhi

# Install dependencies (Option B: venv)
python3.13 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

# Run development server
./scripts/run_local.sh

# Run all tests via tox
tox

# Run specific test suites
tox -e py313-django52-sync       # Synchronous tests that share something (one at a time)
tox -e py313-django52-parallel   # Synchronous tests that share nothing (parallelized)
tox -e py313-django52-integration # Views, websockets and chat flows (parallelized)
tox -e py313-django52-sync-actor # Ray actor tests

# Run one test by name (each env collects its whole directory, so narrow with -k;
# -n 0 skips starting a worker, with its own database, per core)
tox -e py313-django52-parallel -- -n 0 -k test_no_multiline_hash_comments_in_any_template

# Code formatting
tox -e py313-black                                     # Check (what CI runs)
black setup.py fighthealthinsurance fhi_users charts  # Fix (use black 26.1.0)

# Type checking
mypy --config-file mypy.ini -p fighthealthinsurance -p fhi_users

# Database migrations
python manage.py makemigrations
python manage.py migrate
python manage.py loaddata initial followup plan_source insurance_companies known_non_fax_numbers pa_requirements

# Run every tox suite in parallel with a pass/fail summary (pre-push check)
./scripts/good_to_go.sh
```

## Architecture

### Core Data Flow
1. User submits denial information via web form or chat interface
2. `common_view_logic.py` orchestrates the appeal workflow
3. `generate_appeal.py` calls the ML backends to create the appeal letter: internal models first, hosted models as a backup only when the user allows external models (`Denial.use_external`)
   - **Web search is not an external model.** With `OPENROUTER_API_KEY` or
     `APISERPANT_KEY` set, `ml/web_search_context.py` runs a web search for
     extra citations. It is sent search terms only — the procedure and
     diagnosis and, for Serpent (`APISERPANT_KEY`), the matched
     `InsuranceCompany` name (never the free-text `Denial.insurance_company`);
     never the letter, the history or anything about the person — so like the
     PubMed search it runs whatever `Denial.use_external` says. Don't gate it on that consent, and don't add anything else to what
     it is sent. Its results are untrusted web text: each is judged for
     relevance before use, by our own best internal model (e.g. `fhi-local`),
     or by the outside judge (Jev) only when `use_external` allows it, and
     with no judge available the search is skipped.
4. WebSocket consumers in `websockets.py` stream results in real-time
5. Appeals can be sent via email, fax, or downloaded as PDF

### Key Modules
- **views.py** - Primary web view handlers (~3700 lines)
- **rest_views.py** - REST API endpoints (DRF with drf-spectacular)
- **common_view_logic.py** - Main business logic for processing denials (~6900 lines)
- **chat_interface.py** - AI-powered chat assistance (~1700 lines)
- **websockets.py** - Django Channels WebSocket consumers for streaming
- **models.py** - Database models (~30+ models with encrypted PII fields)
- **ml/** - ML integration layer with routing, citations, and model helpers

### User System
- `fhi_users/models.py` defines PatientUser and ProfessionalUser
- UserDomain provides multi-tenant support for healthcare professionals
- 2FA/MFA support via django-mfa2

### Async Processing
- Ray actors (`*_actor.py`) for distributed background tasks
- WebSocket streaming for long-running ML operations
- async/await patterns with sync-to-async bridges. **In async code, reach for
  Django's native async ORM first** — `aget`/`acreate`/`asave`/`adelete`/
  `acount`/`aexists`/`aget_or_create` and `async for` over querysets — which
  needs no bridge at all; async-first is the preferred shape for new code.
  Forward FK/OneToOne access has no native async accessor: use
  `select_related` when you control the queryset, or
  `fighthealthinsurance.utils.aget_related(instance, "field_name")` when
  handed a bare instance — don't bridge a lambda through
  `database_sync_to_async` just to read a relation.
  When wrapping existing sync code instead, **bridge choice matters:**
  use channels' `database_sync_to_async` for any wrapped callable that touches
  the Django ORM — it closes the thread's DB connections around each call,
  even when the awaiting task is cancelled, where plain asgiref leaks them
  (the July 2026 connection-starvation incident). Use plain asgiref
  `sync_to_async` ONLY for callables that touch no ORM (subprocess, network,
  file work) and leave a comment saying so, since the database variant would
  needlessly churn DB connections there. `async_to_sync` stays asgiref.
  **Exception — tests only:** in `tests/`, wrap DB-touching callables with
  plain asgiref `sync_to_async` instead — `database_sync_to_async`'s
  per-call connection cleanup buys nothing against the in-memory sqlite
  test database (closing an in-memory sqlite connection is a no-op) and
  has been implicated in sqlite lock-contention storms. App code is never
  exempt. And in tests as
  everywhere, prefer the native async ORM / `aget_related` over any wrapper
  when it can do the job.
  Don't flip existing functions between sync and async (or rewrite working
  bridges into native-async) just to satisfy this preference — apply it to
  new code and to call sites you're already changing.

### Frontend
- React 19 + TypeScript components in `fighthealthinsurance/static/js/`
- Mantine UI component library
- Webpack bundler; to rebuild, run `npm run build` from the `fighthealthinsurance/static/js/` directory

## Important Patterns

### Helper Classes
Business logic is organized into large helper classes:
- `AppealsBackendHelper` - Appeal generation logic
- `DenialCreatorHelper` - Denial creation workflow
- `FaxHelperResults` - Fax sending with results

### Encrypted Fields
Uploaded documents are encrypted at rest with `EncryptedFileField` (from `django_encrypted_filefield`): the `*_enc` fields in `models.py`, keyed by `DEFF_SALT` and `DEFF_PASSWORD`.

### Environment Configuration
Django uses `django-configurations` with classes: Dev, TestSync, Test, TestActor, Prod. Set via `DJANGO_CONFIGURATION` env var.

### API Documentation
REST API uses drf-spectacular for OpenAPI docs. API endpoints are under `/ziggy/rest/` prefix.

## Environment Variables

ML backends (at least one; either kind works on its own):
- `ANTHROPIC_API_KEY`, `DEEPINFRA_API`, `OPENROUTER_API_KEY`, or the Azure settings - hosted models, used as the backup tier (see docs/ml-backends.md); `OPENROUTER_API_KEY` also turns on OpenRouter web search for extra, relevance-judged appeal citations
- `HEALTH_BACKEND_HOST` / `HEALTH_BACKEND_PORT` - a self-hosted backend

Web search (not an ML backend):
- `APISERPANT_KEY` (spelled that way) or `SERPENT_API_KEY` - Serpent API; searches the treatment, and the insurance company with the procedure and with the diagnosis for extra, relevance-judged appeal citations (see docs/ml-backends.md)

Evidence:
- `USPSTF_API_KEY` - the USPSTF recommendations API; without it a short bundled list is used. `/timbit/help/integrations` (`integrations.py`) shows staff which outside services are missing or failing; add a new service to its `INTEGRATIONS`

Appeal Arena:
- `HUMANJUDGE_API_KEY` - lets staff upload synthetic Arena appeal drafts (never real ones) to HumanJudge's human reviewers from the admin; their verdicts live in `HumanJudgeVerdict`, apart from `ChooserVote` (see docs/chooser.md)
- `HUMAN_JUDGE_OAI_CALLBACK`, `HUMANJUDGE_ARENA_ID` - a HumanJudge arena judges our appeal models for hallucination: it calls our OpenAI-compatible endpoint (`/ziggy/humanjudge/v1/`, `humanjudge_arena.py`; 404 without the key) for each model's letter on synthetic Arena cases, answered from stored drafts or written on a miss; its verdicts live in `HumanJudgeArenaVerdict` (see docs/chooser.md)
- `RENTAHUMAN_API_KEY`, `RENTAHUMAN_WEBHOOK_SECRET` - paid reviewers hired through RentAHuman bounties judge in the Arena itself; their votes are `ChooserVote` rows tagged with `paid_review` (see docs/chooser.md, "Paid reviewers")

Follow-up emails:
- `PATIENTS_UNION_URL` - optional `https://` link to the Patients Union, shown in patient follow-up emails (`emails/partials/patients_union`); unset leaves it out

Development:
- `RECAPTCHA_TESTING=true` - Disable reCAPTCHA locally

## Test Organization

Tests are in `tests/` with subdirectories:
- `integration/` - Views, websockets and chat flows, over a database
- `parallel/` - Synchronous tests, on a worker per core. The default for a new one
- `sync/` - Synchronous tests that run one at a time: those that flush the
  database (`TransactionTestCase`, `transaction=True`), start Ray, reach the
  network, or assert elapsed time
- `sync-actor/` - Ray actor tests
- `parallel-unit/` - Unit tests, on a worker per core
- `selenium/` - Sync selenium tests

Fixtures live in `fighthealthinsurance/fixtures/` (initial, followup, plan_source, insurance_companies, known_non_fax_numbers, pa_requirements).

## Claude Code Web Sessions

Remote (web) sessions run `.claude/hooks/session-start.sh` before the session
starts. It pre-builds the tox envs for the sync, parallel, integration, parallel-unit, black, and
mypy suites in parallel, installs the JS deps, apt-installs the system
packages CI uses (texlive + lmodern, pandoc, tesseract-ocr, shellcheck), and
warms the webpack + collectstatic build. What to know:

- `tox` is on PATH (installed to `~/.local/bin`); `tox -e ...` for the
  pre-built envs starts immediately.
- The fax tests in `tests/integration/test_faxes.py` render real PDFs through pandoc
  and LaTeX, so they need the TeX install above. If it failed (the hook warns
  and logs to `.tox/fhi-apt-install.log`; usually the network policy blocking
  archive.ubuntu.com), those tests skip with pandoc's error as the reason
  (`skip_if_pandoc_cannot_make_pdf` in `tests/conftest.py`). Under `CI` they
  never skip, so a broken CI install still fails. Mark new tests that render a
  real PDF with that guard, not `skip_if_no_pandoc`, which only checks for the
  pandoc binary.
- The selenium, sync-actor, and temporal tox envs are **not** pre-built: the
  first `tox -e py313-django52-sync-actor` (etc.) pays a one-time env install
  of a couple of minutes. That is expected — let it run.
- A PostToolUse hook (`.claude/hooks/format-python.sh`) auto-runs the pinned
  CI black on edited Python files in the black-enforced paths
  (`fighthealthinsurance/`, `fhi_users/`, `charts/`, `setup.py`). When it
  reports a reformat, re-read the file before doing further exact-match edits.
  `tests/` is not auto-formatted.
- `./scripts/run_local.sh` does not work in the container (it needs mkcert and
  kubectl). To run the dev server for manual verification or screenshots, use
  a pre-built tox env's interpreter — for the server only; tests still go
  through `tox -e ...`:

  ```bash
  source .tox/py313-django52-integration/bin/activate
  python manage.py setup_local_db      # migrate + fixtures + test users (once)
  python manage.py runserver 0.0.0.0:8000
  ```

## Development Rules

### Local Development
- Use `./scripts/run_local.sh` to start the dev server locally. This is useful for manually verifying changes and taking screenshots.
- **Taking screenshots is encouraged** — capture the UI after making frontend or visual changes to verify correctness.

### Running Tests
- **Always use `tox -e <env>` to run tests.** Never invoke pytest directly or run commands through `.tox/` virtualenv paths (e.g., `.tox/py313-django52-sync/bin/pytest`). The `tox -e` command ensures the correct environment, dependencies, and configuration.
- Pick the most specific tox environment for what you're testing (e.g., `tox -e py313-django52-integration` for integration tests, not the full `tox` run).
- After making changes, always run the relevant test suite before considering the work done.

### Code Style
- **Check style and types via tox:** `tox -e py313-black` for formatting checks, `tox -e mypy` for type checking (`mypy` is the env CI runs and the one pre-built in web sessions; `py313-mypy` is a separate env dir that duplicates the same install).
- To **fix** formatting issues, run `black setup.py fighthealthinsurance fhi_users charts` directly, with black 26.1.0 (the version CI pins).
- Follow existing code conventions in the file you're editing — match naming, import style, and structure.

### Writing Good Tests
- Tests should be focused: one logical assertion per test, with a clear name describing the scenario.
- Use descriptive test names that explain what is being tested and expected behavior (e.g., `test_appeal_generation_with_missing_diagnosis_returns_error`).
- Prefer fixtures and factories over manual object setup. Reuse existing test helpers and fixtures before creating new ones.
- Test edge cases and error paths, not just the happy path.
- Mocking: mock external services and ML backends, but avoid mocking the code under test.
- **Tests must be hermetic to credentials and live backends.** Never read real
  API keys, endpoints, or backend hosts from the surrounding environment, and
  never hardcode one into a test. A test needing a credential uses
  `patch.dict(os.environ, ...)` scoped to that test — never a module-level
  `os.environ[...]` write or `setdefault`, which leaks into every later test
  in the process (xdist workers included). The parallel-unit conftest scrubs the
  ML provider env vars at collection start and
  `test_ml_router.py::TestRouterHermeticity` fails if a backend registers from
  the environment anyway; when adding a new env-configured backend to
  `ml_models.py`, add its env vars to `_AMBIENT_BACKEND_ENV_VARS` there. A
  unit test that makes a real network call to a provider is a bug, even when
  it passes.

### DRY (Don't Repeat Yourself)
- Before writing new utility functions, helpers, or constants, check if similar functionality already exists in the codebase.
- Extract shared logic into helpers rather than duplicating code across views, serializers, or tests.
- Reuse existing model methods, manager methods, and helper classes (see Important Patterns above) instead of reimplementing logic.
- In tests, use shared setup via `setUp`/fixtures/conftest rather than repeating object creation in every test method.
