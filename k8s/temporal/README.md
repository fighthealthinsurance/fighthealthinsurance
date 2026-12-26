# Self-hosting Temporal on the FHI cluster

This directory holds everything needed to run Temporal **on the existing
Kubernetes cluster** (namespace `totallylegitco`) alongside the web pods and the
Ray cluster. No Temporal Cloud account required.

## Can we self-host on our current servers? Yes.

The footprint is modest because we reuse infrastructure we already run:

| Temporal needs | What we use | Notes |
| --- | --- | --- |
| A SQL datastore | **The existing PostgreSQL** | Add two databases: `temporal` and `temporal_visibility`. |
| Advanced visibility (search/list workflows) | **PostgreSQL 12+** | Postgres ≥ 12 provides advanced visibility natively, so no Elasticsearch. That covers filtering on custom search attributes, and it does **not** cover ordering: every SQL-backed visibility store rejects `ORDER BY` with "operation is not supported", and only Elasticsearch implements it. Write list queries without `ORDER BY` (see #990, where this row read as a licence to add one and took the fax panel down). Still the big saving on a small cluster. |
| Server services (frontend/history/matching/worker) | One combined Deployment via Helm | Start at `replicaCount: 1`; split/scale later. |
| Workers (our code) | `fhi-fax-worker` (`worker.yaml`) + `fhi-appeal-worker` (`appeal-worker.yaml`) Deployments | Both run `manage.py run_temporal_worker` on the existing app image; `TEMPORAL_WORKER_QUEUES` picks the role (`fax` / `appeal`), so the two queues share no failure domain. The appeal Deployment is safe to apply dark: with the journey flags off it idles and hosts nothing. (Named `fhi-*-worker` because the Helm chart itself owns a Deployment called `temporal-worker` — Temporal's internal worker service.) |
| Web UI | Temporal Web (chart `web.enabled`) | Optional; expose through the existing nginx ingress. |

Rough resource ask for the server at our scale: ~0.5–1 vCPU and ~1–2 GiB. That
fits comfortably next to the Ray heads (which already request 6 GiB each).

**Ray stays.** This is coexistence: Temporal takes over fax orchestration and
(later) the other polling/refresh actors; Ray keeps doing genuine ML work.

## One-time setup

1. **Create the databases and a user** on the existing Postgres:

   ```sql
   CREATE USER temporal WITH PASSWORD '...';
   CREATE DATABASE temporal OWNER temporal;
   CREATE DATABASE temporal_visibility OWNER temporal;
   ```

   Ownership (not `GRANT ALL`) is required: on PostgreSQL 15+ `GRANT ALL
   PRIVILEGES ON DATABASE` no longer allows creating tables in the `public`
   schema, so the chart's schema job would fail. `values.yaml` sets
   `createDatabase: false` accordingly — the databases must exist first.

2. **Store the DB password** as a secret the chart reads:

   ```sh
   kubectl -n totallylegitco create secret generic temporal-postgres \
     --from-literal=password='...'
   ```

3. **Install the server** (the chart runs the schema setup job against Postgres):

   ```sh
   helm repo add temporal https://go.temporal.io/helm-charts
   helm repo update
   # values.yaml has two ${...} placeholders Helm does NOT substitute
   # (TEMPORAL_PG_HOST is the CNPG read-write Service of the app Postgres):
   TEMPORAL_PG_HOST=fhi-pg-main-9-rw.totallylegitco.svc \
   TEMPORAL_PG_USER=temporal \
   envsubst '${TEMPORAL_PG_HOST} ${TEMPORAL_PG_USER}' < values.yaml > /tmp/temporal-values.yaml
   helm install temporal temporal/temporal --version 1.6.0 \
     -n totallylegitco -f /tmp/temporal-values.yaml
   ```

   The chart version is pinned to **1.6.0** — the version `values.yaml` was
   validated against on the live cluster. Newer chart releases may change the
   values layout again (pre-1.0 → 1.x did); re-validate before bumping the pin. The chart
   does not create the `default` namespace — after install:

   ```sh
   kubectl -n totallylegitco exec -i deploy/temporal-admintools -- \
     temporal operator namespace create --address temporal-frontend:7233 --retention 720h default
   ```

   This creates the in-cluster `temporal-frontend:7233` service the worker and
   the app connect to. Shared plan documents run in a second namespace,
   `fhi-research`, created once by hand the same way (see "Shared plan
   documents" below). Every other workflow stays in `default` for now.

4. **Deploy the worker:**

   ```sh
   # ${FHI_BASE}/${FHI_VERSION} are substituted the same way as the other k8s/ manifests.
   envsubst < worker.yaml | kubectl apply -f -
   envsubst < appeal-worker.yaml | kubectl apply -f -
   kubectl apply -f worker-pdb.yaml
   # The PodMonitor and PrometheusRule need the Prometheus operator's CRDs.
   # scripts/build.sh skips each when its CRD is absent; do the same by hand
   # so these commands work on a cluster without the operator.
   kubectl get crd podmonitors.monitoring.coreos.com >/dev/null 2>&1 \
     && kubectl apply -f worker-podmonitor.yaml \
     || echo "no PodMonitor CRD -- worker metrics will not be scraped"
   kubectl get crd prometheusrules.monitoring.coreos.com >/dev/null 2>&1 \
     && kubectl apply -f worker-alerts.yaml \
     || echo "no PrometheusRule CRD -- worker alerts not installed"
   ```

## What `scripts/build.sh` does with these manifests

A normal prod deploy applies all of the above for you — `worker.yaml`,
`appeal-worker.yaml`, `worker-pdb.yaml`, both PodMonitors, both
PrometheusRules, `intake-outbox-cronjob.yaml` and
`backfill-fingerprints-job.yaml` — so the hand commands above are for a
first bring-up or a one-off repair, not for every release.

Three things to know before you run it:

- **It can wait a long time.** Worst case is about two hours: 15m per
  Deployment rollout (`web`, `fhi-fax-worker`, `fhi-appeal-worker`), then up
  to 10m each waiting for the old `web` and `fhi-appeal-worker` pods to
  actually exit, up to 25m for the Ray cluster (old pods gone, new pods
  appear, and as many pods Ready as the RayCluster spec calls for — head plus
  each worker group's `replicas` clamped up to its `minReplicas`, which is how
  KubeRay sizes it), then up to 30m for the strict fingerprint backfill Job. In practice it is far shorter — the drains are mostly done by the time
  the rollouts report, and the backfill on an already-clean table takes a
  couple of minutes.
- **Rolling out is not the same as draining, and the script waits for both.**
  `kubectl rollout status` returns as soon as the new replicas are available
  and the old ones stop being *counted* — a pod stops counting the moment it
  is marked for deletion, while its process keeps running preStop and
  finishing in-flight work. `web` allows 420s plus a 15s preStop and
  `fhi-appeal-worker` 360s, and both write `ProposedAppeal` rows, so the
  script additionally waits for those pods to be gone before the strict
  backfill runs. `fhi-fax-worker` is rolled but deliberately not drained: it
  polls the fax queue only, writes no `ProposedAppeal`, and its 1860s grace
  period would add half an hour to every deploy for nothing.
- **A stalled rollout or a failed backfill Job ends the deploy non-zero, on
  purpose.** The Job failing means it found rows a pre-fingerprint writer
  produced; look at it before rerunning:

  ```sh
  kubectl -n totallylegitco logs job/fhi-backfill-appeal-fingerprints
  ```

  Every apply happens before every wait, so a failure here still leaves the
  new image, the PDBs, the monitors, the alerts and the relay CronJob in
  place.

Two escape hatches when the waiting is not what you want:

| Flag | Effect |
| --- | --- |
| `--skip-journey-gates` | Applies everything including the backfill Job, but blocks on nothing — no rollout wait, no drain, no Job wait. You check the Job yourself. |
| `--skip-backfill` | Does not apply or wait for the backfill Job, nor for the writer drain that only that Job needs. Rollout waits still run, because a Deployment that never finishes rolling is a broken deploy either way. |

Neither changes what image ships. What the gate buys you, if you skip it:
`ProposedAppeal.text_fingerprint` can carry NULLs or stale values written by a
pod that had not finished draining, which only matters once the journey flags
are on.

## Turning it on

Fax sending only routes through Temporal when `TEMPORAL_ENABLED=true`. Until
then everything stays on the Ray fax actor, so this can be deployed dark and
flipped on later.

Every Temporal switch lives in the **`fhi-feature-flags` ConfigMap**
(`k8s/feature-flags.yaml`), which the web pods, the Ray cluster pods, the
workers and the cronjobs all load via `envFrom`, after the Secrets, so the
committed value wins over any copy a Secret still carries. Change it there and
redeploy (`scripts/build.sh` applies it). Pods read it only at start-up, so
the web and worker Deployments carry its hash as the `fhi/feature-flags-sha`
pod annotation, and a flags-only change still rolls them. The Ray cluster
needs no annotation: `scripts/build.sh` deletes and recreates it on every
deploy. Staging loads its own copy, `fhi-feature-flags-staging`, so the prod
ConfigMap only changes once the prod deploy is approved.
Do **not** flip `TEMPORAL_ENABLED` only on the web pods: the Ray
`FaxPollingActor` sweep gates itself off by reading `TEMPORAL_ENABLED` *in its
own process*, so if the Ray pods don't see the flag the sweep keeps running and
races the Temporal delay timer on the same paid fax (both would try to send
it). The atomic `vendor_send_completed` claim in `fax_send_core` prevents an
actual double transmission, but the correct configuration is one shared flag.

| Env var | Value | Where |
| --- | --- | --- |
| `TEMPORAL_ENABLED` and the `TEMPORAL_*_ENABLED` flows | `true` | `fhi-feature-flags` |
| `TEMPORAL_HOSTNAME` | `temporal-frontend` (port 7233 implied; `host:port` also works) | `fhi-feature-flags` |
| `TEMPORAL_TASK_QUEUE` | `fhi-fax` | `fhi-feature-flags` |
| `TEMPORAL_INTAKE_TASK_QUEUE` | `fhi-intake` | settings default |
| `TEMPORAL_NAMESPACE` | `default` | settings default; pinned in both worker manifests |
| `TEMPORAL_PAYLOAD_KEY` / `TEMPORAL_RESEARCH_PAYLOAD_KEY` | Fernet key(s) | `fight-health-insurance-secret` |

`TEMPORAL_HOST`, the older name for the address, is still read when
`TEMPORAL_HOSTNAME` is unset. The `TEMPORAL_FRONTEND_*` / `TEMPORAL_WEB_*`
variables in a pod's environment are Kubernetes service links; nothing reads
them.

`TEMPORAL_TLS=true` enables (server-side) TLS to the cluster. For **mTLS**,
additionally set **both** `TEMPORAL_CLIENT_CERT_PATH` and
`TEMPORAL_CLIENT_KEY_PATH` — if either is missing the client silently falls
back to plain TLS.

## Pre-flight checklist (verify before flipping the flag)

1. **Fax documents** — the worker deliberately mounts **no** documents PVC:
   fax activities read stored PDFs through the external `COMBINED_STORAGE`
   layers (object storage, credentials via the shared secrets) and regenerate
   the document if it isn't found. Confirm the worker's boot log shows the
   external storage check passing.

2. **Fax SSH key + user** — the worker mounts the `faxymcfaxface-ssh` secret
   with the key renamed to `id_ed25519` (SSH libraries only auto-offer keys
   with standard filenames — a `ssh-auth` secret's raw `ssh-privatekey` name
   is never searched), and sets `USER`/`LOGNAME=ray` so asyncssh/paramiko
   connect as the account the fax host trusts even though the process runs as
   root. If reusing this pattern elsewhere, keep both halves: standard key
   filename **and** the right username.

3. **Smoke test** — after deploying the worker but before flipping the flag,
   exercise the exact library calls the fax code makes:

   ```sh
   kubectl -n totallylegitco exec deploy/fhi-fax-worker -- python -c \
     "import asyncio, os, asyncssh; \
      asyncio.new_event_loop().run_until_complete(asyncssh.connect(os.environ['FAXYMCFAXFACE_HOST'], known_hosts=None)); \
      print('ssh ok')"
   ```

   Note this is a **connectivity + authentication check only**: `known_hosts=None`
   mirrors what `fax_utils` itself does for this VPN-internal host, and means
   neither the code nor this test validates the server's identity. If that
   posture ever changes in `fax_utils`, mount a trusted `known_hosts` (e.g.
   from a secret) and point both at it. (The plain `ssh` binary ignores `USER`,
   so for a CLI check use `ssh ray@$FAXYMCFAXFACE_HOST` explicitly.)

4. **Drain the pre-flag backlog** — faxes queued before the flip
   (`should_send=True, sent=False`) have no Temporal workflow. The Ray delayed
   sweep only goes idle in a process that actually sees `TEMPORAL_ENABLED=true`,
   so this holds **only if the flag is set on the Ray pods** (via the shared
   secret above) — otherwise the sweep keeps running alongside Temporal. Before
   (or right after) flipping, send any stragglers via
   `SendFaxHelper.blocking_dosend_all` or confirm none exist. It sends only faxes
   requested in the last 30 days; the fax queue on the staff status page lists
   older ones, each with its own send button. Also kill the old detached
   `fax_polling_actor` if one is still running from a pre-flag deploy
   (`launch_polling_actors --force` relaunch excludes it under Temporal, but
   does not kill a live one).

5. **Worker observability (review-9)** — before relying on the alert
   rules in `worker-alerts.yaml`, verify against the LIVE Prometheus:
   the PodMonitor selector actually produces `up{pod=~"fhi-(fax|appeal)-worker-.*"}`
   targets (operator `podMonitorSelector` caveat), kube-state-metrics is
   scraped (`kube_deployment_status_replicas_available`), the SDK series
   carry `namespace="default"` or `namespace="fhi-research"` (the Temporal
   namespace, not the Kubernetes one; the operator's own `namespace` label
   can push it to `exported_namespace`, as it does for the server's series, and then the
   worker-side rules need the same relabel), and the server's own series arrive through the ServiceMonitors
   with a `temporal_namespace` label (see "Server metrics" below). The
   server-side metric names and units are checked against the server
   source for the deployed version. Worker-side series vanish when the
   last worker dies, so only the worker-loss and server-side rules can page
   on "zero workers"; promote their severity once verified.

## Applying a values.yaml change

Editing `values.yaml` does **not** change anything by itself, and neither does
restarting the Temporal pods — Kubernetes re-reads the ConfigMap Helm already
rendered, not this file. Changes land only via `helm upgrade`:

```sh
TEMPORAL_PG_HOST=fhi-pg-main-9-rw.totallylegitco.svc \
TEMPORAL_PG_USER=temporal \
envsubst '${TEMPORAL_PG_HOST} ${TEMPORAL_PG_USER}' < values.yaml > /tmp/temporal-values.yaml
helm upgrade temporal temporal/temporal --version 1.6.0 \
  -n totallylegitco -f /tmp/temporal-values.yaml
```

Datastore changes restart the four Temporal server pods, so the cluster is
briefly unavailable (~30-60s). FHI's own pods (web, `fhi-fax-worker`) are not
restarted, but a fax dispatched during that window fails over to the Ray path
— pick a quiet moment. Verify after:

```sh
kubectl -n totallylegitco exec -i deploy/temporal-admintools -- \
  temporal operator cluster health --address temporal-frontend:7233
```

## Server metrics

The Temporal server serves Prometheus metrics on port 9090 of every server
pod. That endpoint is the chart's default, and `values.yaml` writes it out
(`server.config.metrics`) so a chart bump cannot move it. The cluster's
Prometheus scrapes it through the chart's ServiceMonitors, which
`values.yaml` turns on (`server.metrics.serviceMonitor`), one each for the
frontend, history, matching and worker services. The
`fhi-temporal-server-side` group in `worker-alerts.yaml` reads these
series, and it is the group that can still fire when every worker is gone.

Two things in `values.yaml` the rules depend on:

- The Prometheus operator labels every series with the Kubernetes
  `namespace`, so the server's own `namespace` label (the Temporal
  namespace) arrives as `exported_namespace`. A `metricRelabelings` entry
  copies it to `temporal_namespace`, and the server-side rules match
  `temporal_namespace=~"default|fhi-research"`. A series scraped some
  other way (for example through the chart's `prometheus.io` annotations,
  still on by default) never gets that label, so the rules never count a
  copy twice.
- No metrics `framework` is set, so the server uses its tally reporter:
  counters keep their plain names (`no_poller_tasks`, not
  `no_poller_tasks_total`) and timers are histograms in seconds.

The names, labels and units were checked against the source of
`temporalio/temporal` v1.31.2, the server image chart 1.6.0 ships. If the
chart pin moves, check them again.

### Applying it

Check the cluster has the operator's ServiceMonitor CRD first. Without it
`helm upgrade` fails on the new objects; add
`--set server.metrics.serviceMonitor.enabled=false` to skip them.

```sh
kubectl get crd servicemonitors.monitoring.coreos.com
```

Then the usual `helm upgrade` (see "Applying a values.yaml change"). Rendered
with `helm template` against chart 1.6.0, the only difference this change
makes is the four new ServiceMonitors: the server ConfigMap and the
Deployments render identically, so no Temporal pod restarts.

Afterwards:

```sh
# The four ServiceMonitors exist and carry app: fight-health-insurance. If
# the operator's serviceMonitorSelector wants a different label, add it under
# server.metrics.serviceMonitor.additionalLabels and upgrade again.
kubectl -n totallylegitco get servicemonitor -l app.kubernetes.io/instance=temporal
# The names the rules use are on the endpoint. The backlog gauges appear
# once a task queue has been used; no_poller_tasks appears only with its
# first count, so a healthy cluster may not show it at all.
kubectl -n totallylegitco port-forward deploy/temporal-matching 9090:9090 &
curl -s localhost:9090/metrics | grep -E '^(no_poller_tasks|approximate_backlog_(count|age_seconds))'
kubectl -n totallylegitco port-forward deploy/temporal-history 9091:9090 &
curl -s localhost:9091/metrics | grep -E '^(activity_task_timeout|task_schedule_to_start_latency_bucket)'
```

In Prometheus, `approximate_backlog_count{temporal_namespace="default"}`
should return series. When it does, the server-side rules are live.

## Web UI

The Temporal Web UI (`temporal-web`, a ClusterIP Service) has no auth of its
own and gets no ingress. Staff reach it at **`/timbit/temporal/`** on the app,
which is a read-only reverse proxy in Django (`TemporalUIProxyView` in
`staff_views.py`) behind the usual `staff_member_required` login. Two chart
env vars in `values.yaml` make that work: `TEMPORAL_UI_PUBLIC_PATH` so the
UI's assets and API calls use the proxied prefix, and
`TEMPORAL_DISABLE_WRITE_ACTIONS` so the UI offers no terminate/signal/reset
buttons (the proxy also forwards only GET/HEAD). Changing either is a
`helm upgrade` (above). Direct access for debugging still works with
`kubectl -n totallylegitco port-forward svc/temporal-web 8080:8080`, but note
the UI then expects to be served under the public path, i.e.
`http://localhost:8080/timbit/temporal/`. Shared plan documents run in the
`fhi-research` namespace: pick it in the UI's namespace menu, or open
`/timbit/temporal/namespaces/fhi-research/workflows`. The proxy passes every
namespace's pages through.

## Seeing one case at a time

Each kind of work has its own task queue, so the UI's list can show one kind at a
time. These links list every run on that queue:

| Case | Queues | Link |
| --- | --- | --- |
| Create the appeal letter: intake | `fhi-intake` | `/timbit/temporal/namespaces/default/workflows?query=TaskQueue%3D%22fhi-intake%22` |
| Create the appeal letter: generation | `fhi-appeals` | `/timbit/temporal/namespaces/default/workflows?query=TaskQueue%3D%22fhi-appeals%22` |
| Submit the letter by fax | `fhi-fax` | `/timbit/temporal/namespaces/default/workflows?query=TaskQueue%3D%22fhi-fax%22` |
| Evals | `fhi-eval` | `/timbit/temporal/namespaces/default/workflows?query=TaskQueue%3D%22fhi-eval%22` |
| Evals: served writes | `fhi-eval-writer` | `/timbit/temporal/namespaces/default/workflows?query=TaskQueue%3D%22fhi-eval-writer%22` |

To follow one denial, open `intake-<denial uuid>` and `generate-appeal-<denial uuid>`
by workflow id; a child's page links to its parent. Fax ids are `send-fax-<fax uuid>`.
Email isn't a Temporal workflow.

Journeys that started before `fhi-intake` existed finish on `fhi-appeals`, so
both queues stay hosted while any are open.

To move new journeys back to `fhi-appeals`, set `TEMPORAL_INTAKE_TASK_QUEUE` on the
web pods only. Change the worker's only once no journey is open on `fhi-intake`: a
worker that stops polling it strands them.

## Rollback

Set `TEMPORAL_ENABLED=false` (or scale the worker to 0). Fax dispatch falls
straight back to the Ray path — no code change or redeploy of the app image
required.

## Files

- `values.yaml` — Helm values (validated against chart `temporal-1.6.0`, which
  the install command pins): Postgres-backed, no Cassandra/Elasticsearch, with
  the server's metrics endpoint and its ServiceMonitors (see "Server metrics").
- `worker.yaml` — the `fhi-fax-worker` Deployment.
- `appeal-worker.yaml` — the `fhi-appeal-worker` Deployment (dark-safe; idles until the journey flags flip).
- `worker-pdb.yaml` — PodDisruptionBudgets (minAvailable: 1) for both worker Deployments.
- `worker-podmonitor.yaml` — scrapes the SDK's Prometheus endpoint (`TEMPORAL_METRICS_BIND`, port 9464) on both workers.
- `worker-alerts.yaml`: a PrometheusRule for worker loss (scrape targets, kube-state), worker-side SDK metrics (schedule-to-start latency, slot exhaustion, activity failures, frontend RPC failures), and server-side metrics (no poller, work waiting, backlog, pickup latency, activity attempt timeouts).

## What runs here today vs. next

- **Now:** `SendFaxWorkflow` (immediate fax send; durable 1-hour delay timer
  available via `delay_send`).
- **Behind its own flag:** the `chat-routing-policy` Schedule (below), the
  first Temporal Schedule here.
- **Behind its own flag:** reading shared plan documents and the hourly
  `plan-documents-sweep` Schedule (below).
- **Next:** point fax creation at `delay_send=True` to retire the
  `FaxPollingActor`; then convert the refresh/prefetch actors to Temporal
  Schedules and the email-polling actor to a workflow. See the migration notes
  in the PR description.

> **HIPAA note:** workflow inputs/outputs here are deliberately limited to a
> hashed email + fax uuid + booleans — **no PHI** is written to Temporal
> history. Any future workflow that must carry PHI should add an encryption
> `PayloadCodec` (see the Temporal data-handling reference) before doing so.

## The chat routing policy Schedule

`ChatRoutingPolicyWorkflow` runs once a day. It reads ChatTurn metadata
over the last week, computes a chat routing policy and appends one
`ChatRoutingPolicy` row: the same row `manage.py compute_chat_policy` writes
by hand (see `docs/chat-pipeline.md` §4). Chat reads the newest row through a
short cache and follows it only while `FHI_CHAT_POLICY_APPLY` is on. Temporal
is never on the chat path, so chat behaves the same with all of this off.

| Setting | Default | Where |
| --- | --- | --- |
| `TEMPORAL_CHAT_POLICY_ENABLED` | off (on in `fhi-feature-flags`) | `fhi-feature-flags`, next to the journey flags |
| `TEMPORAL_CHAT_POLICY_TASK_QUEUE` | `fhi-chat-policy` | `appeal-worker.yaml` |

- **Flag:** takes effect only with `TEMPORAL_ENABLED`, and does not need the
  journey flags.
- **Where it runs:** the `fhi-appeal-worker` pods host the policy queue as a
  Worker of its own with one activity slot, so a run never waits behind an
  appeal generation. With the journey flags off and this flag on, those
  pods host only the policy queue. The fax worker never hosts it. The
  queue-labelled alerts in `worker-alerts.yaml` (schedule-to-start, activity
  failures, the `fhi-.*` backlog) cover it with no change.
- **The Schedule:** id `chat-routing-policy`; an interval of one day;
  overlap SKIP; a catch-up window of one day, so an outage makes up at most
  one run; each run has a 5-minute execution timeout. A row stays fresh for
  36 hours (`FHI_CHAT_POLICY_MAX_AGE_MINUTES`), so one missed run changes
  nothing chat does. A run makes
  up to three attempts at its one activity, and after that the next run is
  the retry. The row carries the run's id, unique in the table, so however
  often an attempt is retried, or finishes after Temporal gave up on it, a
  run writes one row at most.
- **Kept in step at start-up:** after connecting, each `fhi-appeal-worker`
  pod creates the Schedule, or updates it in place and unpauses it, when
  the flag is on, and pauses it when the flag is off. Both replicas doing
  this at once is harmless. If Temporal refuses, the pod logs the error
  class and goes on hosting. `manage.py ensure_temporal_schedules` does the
  same by hand from any pod that has the Temporal settings.
- **Turning it off:** set the flag to false and restart `fhi-appeal-worker`,
  or run `ensure_temporal_schedules`. Runs show in the Temporal UI at
  `/timbit/temporal/`, which is read-only, so the flag is the control.
- **Appeal work is not held up:** the activity reads ChatTurn and writes the
  row on a thread and database connection of its own, each statement ending
  after 30s on PostgreSQL, not on the executor the appeal activities in the
  same process share.
- **History:** a number of minutes and the run's id in, the new row's id
  out. No chat text.

## Shared plan documents

`SharedPlanDocumentsWorkflow` reads the files of one share of plan
documents: from the share page, or a ticked box on Explain Policy or the
appeal's plan documents step. For each row still waiting it pulls out the
text with the bounded readers (a PDF in a child process with page,
character and time caps, a Word file in one pass, a text file decoded),
takes out personal details as best it can (`plan_document_scrub.py`), and
stores the cleaned text on the row as ready for review. A row with no text
to read, such as a scanned PDF, is marked unreadable. The raw text is never
stored. Staff read the cleaned text from the admin.

The request that saved a share starts its reading once the rows commit, as
`shared-plan-documents-{share batch}`. That start is best effort: it waits
three seconds at most and never fails the share. `PlanDocumentsSweepWorkflow`,
on the `plan-documents-sweep` Schedule, makes up for a lost start, and sends
the share page's 30-day reminders in place of the Ray email loop.

| Setting | Default | Where |
| --- | --- | --- |
| `TEMPORAL_PLAN_DOCUMENTS_ENABLED` | off (on in `fhi-feature-flags`) | `fhi-feature-flags`, next to the journey flags |
| `TEMPORAL_PLAN_DOCUMENTS_TASK_QUEUE` | `fhi-plan-documents` | `appeal-worker.yaml` |
| `TEMPORAL_RESEARCH_NAMESPACE` | `fhi-research` | `appeal-worker.yaml`; the web pods use the settings default |
| `TEMPORAL_RESEARCH_PAYLOAD_KEY` | unset | shared app secret; required for this flag |

- **A namespace of their own:** these runs, the sweep Schedule and the
  readings it starts all live in the `fhi-research` Temporal namespace,
  apart from everything in `default`. That gives them their own
  retention, their own payload key, their own limits on the server, and a
  view of their own in the Temporal UI. The web pods start readings there,
  and the `fhi-appeal-worker` pods reach it over the same connection they
  use for `default`. Every other workflow stays in `default` for now.
- **Their own payload key:** `TEMPORAL_RESEARCH_PAYLOAD_KEY` is a Fernet
  key, or a comma-separated list for rotation, the same format and the
  same rotation rule as `TEMPORAL_PAYLOAD_KEY` (see "Protecting user data"
  below). The research client encrypts and decrypts with these keys
  alone, so the shared key can't read research history and this key can't
  read the history in `default`. Generate a new key for it; a malformed
  key, or one that also appears in `TEMPORAL_PAYLOAD_KEY`, keeps the flag
  off, and so does a `TEMPORAL_RESEARCH_NAMESPACE` equal to
  `TEMPORAL_NAMESPACE`.
- **Flag:** takes effect only with `TEMPORAL_ENABLED` and
  `TEMPORAL_RESEARCH_PAYLOAD_KEY` also set, so these runs only ever exist
  in encrypted history. It does not need the journey flags. With the flag
  on and no usable research key, the worker logs a warning at start-up,
  and the paused Schedule's note names all three settings. With the flag
  on and no `fhi-research` namespace, the worker logs an error and hosts
  the rest of its queues without this one.
- **Where it runs:** the `fhi-appeal-worker` pods host the queue as a
  Worker of its own with one activity slot, so reading a file never takes
  an appeal generation's slot, and only one PDF child process (capped at
  1GB) runs for it at a time inside the appeal worker. A reading waiting
  for the slot is not counted against its time limit. The reader threads
  and child processes are its own too. The fax worker never hosts it. The
  `fhi-.*` queue alerts in `worker-alerts.yaml` cover it, since their
  namespace matchers include `fhi-research`.
- **Turning it on,** in this order:
  1. Deploy, so migration 0242 has added the reading's columns.
  2. Create the namespace, once, with a retention of 30 days, through the
     admin tools pod:

     ```sh
     kubectl -n totallylegitco exec -i deploy/temporal-admintools -- \
       temporal operator namespace create --address temporal-frontend:7233 \
       --namespace fhi-research --retention 720h
     ```

  3. Set `TEMPORAL_RESEARCH_PAYLOAD_KEY` (a new Fernet key) in the shared
     `fight-health-insurance-secret`, and
     `TEMPORAL_PLAN_DOCUMENTS_ENABLED: "true"` in `k8s/feature-flags.yaml`.
  4. Redeploy, or restart `fhi-appeal-worker`, the web pods and the Ray
     pods: each reads the Secret and the ConfigMap only when it starts. Until the namespace exists, the
     share page's reminders stop, so create it before setting the flag and
     restarting.

  The worker then hosts the queue and creates the Schedule in
  `fhi-research`, the web pods start readings there, and the Ray email
  loop stops sending the share page's reminders. Shares saved while it was
  off are still waiting, and the sweep reads up to 50 of them an hour. To
  turn it off, set the flag to false and restart the same pods; the worker
  pauses the Schedule.
- **Retries:** a reading gets three tries; after that the row is marked
  unreadable, and staff still have the original file. In the admin, staff
  can select such rows and choose "Read again": they go back to waiting,
  and the next hourly sweep starts a new reading for their share, even
  though an earlier run used the same workflow id.
- **The sweep Schedule:** id `plan-documents-sweep`; an interval of one
  hour; overlap SKIP; a catch-up window of one hour, so an outage makes up
  at most one run; each run has a 30-minute execution timeout. A run sends
  up to 50 due reminders, one activity each, run once and never retried,
  then starts readings, as children it does not wait for, for up to 50
  shares still waiting 15 minutes after they were saved. A share whose
  reading is already running is left to it. Each `fhi-appeal-worker` pod
  creates or updates the Schedule at start-up when the flags allow, and
  pauses it when they don't; `manage.py ensure_temporal_schedules` does the
  same by hand.
- **Reminders:** the activity claims a reminder by deleting its row, reads
  the address from that row and sends one email, so the address never
  reaches history and a reminder goes at most once. While
  `plan_documents_enabled()` is true the Ray `EmailPollingActor` leaves
  these reminders alone; while it is false it sends them as before. If the
  Ray pods and the worker disagree about the flags for a while, the claim
  still sends each reminder once.
- **Deletion:** remove-my-data deletes each shared file with its cleaned
  text. A row with facts about the plan, such as its insurer or premium,
  keeps them, loses its scrambled email and is marked removed; a row with
  none is deleted. Every activity looks its row up by id when it runs and
  writes only to a row still waiting, so a run that finds its rows gone or
  removed writes nothing.
- **History:** the share's uuid, the rows' ids and their statuses; for the
  sweep, its three numbers, the reminders' row ids, true or false for
  each, the shares' uuids and two counts. No text, file names, emails,
  insurers or employers.

## Protecting user data in workflow history

Workflow payloads are claim-check style by contract: opaque
`(hashed_email, uuid)` identifiers only, never case content (enforced by
`tests/temporal/test_temporal_codec.py`). Two further layers:

- **Retention is the storage bound.** The `default` namespace is created
  with `--retention 720h`, so closed-workflow histories are deleted by the
  server after 30 days, and `fhi-research` is created the same way.
  History is a debugging window, not a data store (the durable data lives
  in Django); raise it deliberately, not by default.
- **Payload encryption.** Set `TEMPORAL_PAYLOAD_KEY` (a Fernet key) in the
  app/worker environment and every payload in `default` is encrypted
  client-side; `fhi-research` uses `TEMPORAL_RESEARCH_PAYLOAD_KEY` instead
  (`fighthealthinsurance/temporal_codec.py`): the Temporal database and UI
  hold ciphertext only. Destroying or rotating the key renders all
  existing histories unreadable at once, an immediate backstop if any
  history ever needs to be expunged ahead of retention. Decoding passes pre-key plaintext histories
  through, so the key can be introduced without draining workflows.
