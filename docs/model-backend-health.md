# Model backend health checks

Every production deploy (`k8s/deploy.yaml`) runs an end-to-end health check
of all **enabled** model backends
([`fighthealthinsurance/ml/model_health_check.py`](../fighthealthinsurance/ml/model_health_check.py)),
including the models a backend serves to chat only (its `chat_models()`, e.g.
DeepInfra's chat roster). Like any other row, a chat-only model can trigger
the alert email and fail a strict deploy. When `ENABLED_REMOTE_MODELS` leaves
an outside one out, it is reported `DISABLED`; our own are always checked.
The staging and dev manifests (`k8s/deploy_staging.yaml`, `k8s/deploy_dev.yaml`)
have no job that runs it. Each backend gets one tiny "Reply with exactly: OK"
inference, one attempt with no retries, all backends at once. The probe uses
the same code path as the web pods, run inside the `web-actor-launch` Job. The
Job also mounts `fight-health-insurance-primary-secret`, which the web
Deployment does not, so their credential environments are not identical: a
key kept only in that secret would pass the probe and still be missing on
the web pods.
A backend already in rate-limit back-off is reported `FAIL_RATE_LIMITED`
without being called.

TypeSafe (Jev, provider `typesafe`) is checked in the same run. It is not a
router backend: it answers typed questions about a text for letter ranking,
denial triage, the chat reply check and research judging. Its probe is one
canned yes/no question about a fixed sentence (no user data), sent through
`ml/typesafe.ask`, the client every Jev feature uses, and counted under the
"other" TypeSafe use (and as a `probe` in the LLM usage metrics). It waits
up to 10 seconds for the process's spend ledger to load first (`ml/spend.py`
refuses TypeSafe until it has); a ledger that did not load is `FAIL_OTHER`.
With no `TYPESAFE_API_KEY` the row is `NOT_CONFIGURED`. A rejected key is
`FAIL_AUTH`; spent credits (HTTP 402), or this month's TypeSafe budget spent
or paused after a credit refusal, is `FAIL_BILLING`; an unknown or retired
model (404, 410) is `FAIL_MODEL_NOT_FOUND`; a rate limit (429) or an overload
(529) is `FAIL_RATE_LIMITED`; TypeSafe unreachable, or cooling down after it
was, is `FAIL_NETWORK`; a bad `TYPESAFE_API_URL` or `TYPESAFE_MODEL` is
`FAIL_CLIENT_INIT`. When the probe sent nothing (no key, a spent or paused
budget, a cooldown, a refused setting, an unloaded ledger) its error reads
"skipped: " and why (`typesafe.skip_reason`); otherwise it is the summary
every Jev feature records (an HTTP status, "timeout" or a class name). Run it
alone with `python manage.py check_model_backends --model typesafe`. Its
latest result also shows on the model usage dashboard's Jev panel, beside
each Jev feature's own last success and failure. On the status page, the
TypeSafe row's Live column says whether the pod serving it would skip Jev
right now and why, and its Config column lists each use as on or skipped
(no key, its switch off, or the same reasons). The system status page
(`/timbit/help/status`) has a Jev panel of its own: one badge (NOT
CONFIGURED without the key, SKIPPED and why, FAILING, OK, IDLE or OFF), each
use's switch and last outcome, the newest deploy-time probe, and a
test-decision button that asks Jev "Is timbit a doughnut hole?" and shows Y
or N with the probability (`/timbit/help/status/jev_test`; a real call,
made only on the button, through `check_typesafe` with that question).

Results are categorized, persisted for the staff status page, and logged as a
greppable summary block.

| Category | Meaning | Counts as a failure |
| --- | --- | --- |
| `PASS` | Answered. | No |
| `PASS_UNREGISTERED` | Answered, but the router did not register it. | No |
| `RETIRED` | On the retired list (`fighthealthinsurance/ml/retired_models.py`); listed with its date and reason, never called, even with its host set. | No |
| `NOT_CONFIGURED` | No configuration; listed, never called. | No |
| `DISABLED` | Excluded by `ENABLED_REMOTE_MODELS` ([ml-backends.md](ml-backends.md)); listed, never called. | No |
| `FAIL_MODEL_NOT_FOUND` | The endpoint does not serve the model: unknown, retired or deprecated (HTTP 410, or a 400/404 whose body names the model). | Yes |
| `FAIL_BILLING` | Credit or quota exhausted (HTTP 402, or a 400/401/403/429 with a quota message); will not recover on its own. Also pauses the provider on every pod (see [Credit and quota pauses](#credit-and-quota-pauses)). | Yes |
| `FAIL_RATE_LIMITED` | A passing rate limit: HTTP 429 without a quota message, or already in back-off from one. | Yes |
| `FAIL_MISSING_CREDENTIALS`, `FAIL_CLIENT_INIT`, `FAIL_AUTH`, `FAIL_TIMEOUT`, `FAIL_NETWORK`, `FAIL_MALFORMED_RESPONSE`, `FAIL_OTHER` | What went wrong. | Yes |

Only the `FAIL_*` categories trigger the alert email or strict mode.

## How the deployment hook is invoked

`scripts/start-server.sh` runs `python manage.py check_model_backends --deploy-hook`
in the `web-actor-launch` Job (the `POLLING_ACTORS=1` container in
`k8s/deploy.yaml`), right after `launch_polling_actors`. If that launch fails,
the script sleeps 480 seconds before the check.

The migrations Job (`web-migrations`) and this Job are applied together by
`scripts/build.sh`, and nothing orders them. The check tolerates that: if the
schema is not migrated yet, the leader claim and the result rows fail soft
rather than crashing. A claim that cannot be made skips the check and says so
(it is not reported as another process having run it); in strict mode it exits
2, so the Job's retry claims the slot and runs the check once the schema is
there. A failed result write still leaves the checks run, just not persisted.

## Leader election and duplicate-run prevention

`--deploy-hook` first claims a row in the shared database
(`ModelHealthAlertState.try_claim`: a conditional UPDATE, or a unique-key
insert the first time) keyed on the deployment identifier:
`FHI_DEPLOYMENT_ID`, then `FHI_RELEASE` (baked into the image from the build
`RELEASE` arg), then `FHI_VERSION`, with an hourly timestamp fallback.

- Exactly one process per deployment wins. Every other pod, worker or Job
  retry sees the claim taken and skips, so the check runs (and the alert email
  is sent) at most once per deployment. If the winner crashes mid-check,
  retries still skip.
- Claims expire after 6 hours, so re-deploying the same version later still
  re-checks. Re-deploying the same version within 6 hours does not; run the
  command by hand then.
- The Dockerfile's `RELEASE` default is `unknown`, so `FHI_RELEASE` is never
  empty inside a built image. That placeholder is not used as a claim key:
  an image built without `--build-arg RELEASE` falls through to
  `FHI_VERSION`, then to the hourly fallback, rather than sharing one key
  with every other such build.

## Running it manually

From any pod or local shell with the environment configured:

```bash
# All enabled backends; exits 1 if any check fails
python manage.py check_model_backends

# One model (friendly registry name or wire/internal name), custom timeout.
# --model can be repeated.
python manage.py check_model_backends --model anthropic/claude-sonnet-4-6 --timeout 15

# Skip writing rows to the results table
python manage.py check_model_backends --no-persist
```

- The default timeout is 30 seconds, or `FHI_MODEL_HEALTH_TIMEOUT` when set.
- Manual runs write result rows unless `--no-persist` is given, and never send
  the email.
- Exit codes: a manual run exits 1 on any failure (or when the check could not
  run). The deploy hook exits 0, or 2 in strict mode, which
  `start-server.sh` turns into 1. In strict mode the deploy hook also exits 2
  when nothing was verified: the check itself crashed, or the leader claim hit
  a database error. A lost leader claim still exits 0.

### Credit and quota pauses

A credit or quota refusal from an outside provider, whether to a live request
or to this check (`FAIL_BILLING`), pauses that provider for every use on every
pod until 00:00 UTC (`fighthealthinsurance/ml/spend.py`). Every run of
`check_model_backends` reads and writes that shared spend ledger,
`--no-persist` included, since that flag only skips the result rows. So a
manual probe that gets a quota refusal pauses the provider fleet-wide. A probe
of a paused provider that answers lifts the pause on every pod, so after a
top-up a deploy or a manual run of the check clears it. To lift it by hand:

```bash
python manage.py unpause_spend anthropic   # typesafe, deepinfra, azure, anthropic, azure-anthropic, perplexity
```

Other pods follow at their next ledger refresh (about 30 seconds). A provider
still out of credit is paused again by its next refusal.

## Alerting

When any enabled backend fails, the deploy hook sends **one** consolidated
email to `support42@fighthealthinsurance.com` listing every failing backend
(provider, model, internal key, failure category, sanitized error, registry
state) plus the deployment id, environment, timestamp, and where to look next.
Backends that work but are not registered are listed too, but only when at
least one real failure triggered the email.

`FHI_MODEL_HEALTH_ALERT_EMAIL` controls it:

| Value | Effect |
| --- | --- |
| unset (or anything unrecognised) | On in production; off when `settings.DEBUG` is true or `TESTING=True`. |
| `1`, `true`, `yes`, `on` | On anywhere. |
| `0`, `false`, `no`, `off` | Off everywhere. |

Only the leader can send it, and only for `--deploy-hook` runs, so it has no
effect on a local `run_local.sh` session, which never runs the hook. Error text
is sanitized (API keys, Authorization/x-api-key headers, and secret-looking
environment values are redacted) before logging, storing, or emailing.

## Strict mode

By default a failing backend does NOT fail the deployment (healthy backends
keep serving; the failure is logged and emailed). `FHI_MODEL_HEALTH_STRICT=1`
makes the first attempt of the `web-actor-launch` Job fail. It does not block
or roll back a deploy today:

- The Job has `restartPolicy: OnFailure`. The retry finds the leader claim
  already taken, skips the check, and exits 0, so the Job completes. (When the
  first attempt failed because the claim itself could not be made, nothing
  holds the claim, so the retry runs the check.)
- `scripts/build.sh` does not wait on this Job.
- The shell test in `start-server.sh` honors only the exact value `1`. The
  Python side also accepts `true`, `yes` and `on`, but then the command's
  exit code 2 is reported as non-blocking.

## Where to inspect results

- **Deployment logs:** search for `MODEL_BACKEND_HEALTH_SUMMARY` in the
  `web-actor-launch` Job output: a header line (run, deployment, environment,
  checked and failed counts), then one line per backend with category,
  latency, and sanitized detail. The Job is deleted 10 seconds after it
  finishes (`ttlSecondsAfterFinished: 10`), so read this from your log
  aggregator or the staff page, not `kubectl logs`.
- **Staff dashboard:** `/timbit/help/model_backends` lists every backend the
  code knows about, configured or not. For each it shows the kind, quality and
  tier, which request paths this pod routes to it, the configuration and
  registration state, the latest check result with the deploy and environment
  it ran under, and the last stored generation. A panel above the table lists
  each path's models with external models off and on. The page makes no model
  calls.
  - A context-only backend (Perplexity) reads "n/a (citations only)" under
    "Last stored generation": it builds citations and never drafts.
  - A chat-only roster model reads "n/a (chat only)" under "Last stored
    generation": it answers chat and never drafts.
  - The "Live (this pod)" column shows what this pod's own calls have found
    since the check: a model not served, a key or account refused, or an
    endpoint unreachable. Those three are held in this pod's memory, so other
    pods can differ, and they clear on their own. The column also shows a
    provider paused on every pod for credit or quota until 00:00 UTC.
  - A registered backend that no request path picks, such as an external model
    outside the router's top 3, reads "registered, not picked by any path".
  - "Last stored generation" counts drafts and chooser candidates, not the
    copies made when a user picks a draft.
  - A disabled or unconfigured backend reads "not checked". Its stored
    classification row is not shown as a failed check. Once the backend is
    configured, that row shows as a grey pill flagged "config changed since"
    until a real check runs.
  - The healthy count is out of the enabled backends only. A backend counts
    as healthy when its latest check passed and it is not failing live on
    this pod. The page also gives the number that are failing live.
  `/timbit/help/model_usage` shows which models users actually pick.
- **Database:** `ModelBackendHealthCheckResult` keeps one row per backend per
  run (including `NOT_CONFIGURED` and `DISABLED`). Skipped runs and
  `--no-persist` runs write nothing.

## Backfilling historical metadata

`python manage.py backfill_model_metadata` normalizes legacy `model_name`
values on `ProposedAppeal`/`ChooserCandidate` rows to the canonical registry
names the dashboard aggregates: old object reprs (only when the backend class
has a single model), `ClassName(model)` descriptors, and unambiguous bare wire
ids. Dry-run by default; `--apply` to write. Ambiguous or unrecognized values
are reported and left untouched. NULL rows stay unattributed on the dashboard:
`(unattributed)` for picks made after model tracking began, and
`legacy-unattributed` for older rows.
