# ML backends

The app needs at least one model backend to generate appeals. Every backend is
a class in [`fighthealthinsurance/ml/ml_models.py`](../fighthealthinsurance/ml/ml_models.py),
and the router in [`fighthealthinsurance/ml/ml_router.py`](../fighthealthinsurance/ml/ml_router.py)
registers each one whose configuration is present. A backend with no
configuration is skipped.

Early versions of the model were trained with
[healthinsurance-llm](https://github.com/fighthealthinsurance/healthinsurance-llm).
Current models are trained in a private fork of that repository.

## How the settings are read

The backend classes and the router read their settings with
`get_env_variable` (`fighthealthinsurance/env_utils.py`): the process
environment first, then the repo's `.env` for a setting the environment
lacks. `.env` is read only on a local run, never under tests (the `Test`,
`TestSync` and `TestActor` configurations, or pytest) and never in a
deployment, which takes its keys from Kubernetes. An exported value always
wins, including the ones `scripts/run_local.sh` sets.

## Which model serves which request

- **Appeals try internal models first.** With the external-models consent
  off (`Denial.use_external`), only internal models write, and with no
  internal backend configured that user gets no appeal. With it on (the
  default), our alpha model (fhi-local) and NVIDIA's Nemotron 3.5 Super
  (`ml_router.SIDE_BY_SIDE_OUTSIDE`) write side by side; the other internal
  models and the next external ones are the backup tier, used only when
  neither answers. Either one missing leaves the other alone. Nemotron's part
  stops for the day at `FHI_SPEND_SIDE_BY_SIDE_DAILY_USD`
  (`spend.SIDE_BY_SIDE_DAILY_USD`), and `FHI_APPEAL_SIDE_BY_SIDE=False`
  turns it off; either way the letter is written internal-first as before.
  See `appeal_pass_names` in `ml/ml_router.py` and `make_appeals` in
  `fighthealthinsurance/generate_appeal.py`.
- **Summaries and appeal questions try our own model first too.** The router
  asks the strongest general-purpose internal backend that looks healthy, and
  keeps DeepInfra's `google/gemma-4-26B-A4B-it` as the backup, used only when
  the caller allows external models (for patient data, that is the same
  `Denial.use_external` consent). A summary moves on to it when no internal
  is healthy or the healthy ones fail; question generation adds it only when
  no healthy general-purpose internal is left. With no internal backend
  configured, it does all of that work (`MLRouter.summarize_backends` and
  `MLRouter.full_qa_backends`).
- **The best local model chooses how to search long plan documents.** The
  plan documents a person uploads with an appeal are summarized for it
  (`MLPlanDocHelper`, `fighthealthinsurance/ml/ml_plan_doc_helper.py`).
  Documents that fit the summary's window (`MAX_CONTEXT_LENGTH`) go in whole.
  Longer ones are searched: `MLRouter.best_internal_model()` (the strongest
  healthy general-purpose internal backend, with the cheapest ones behind it)
  is told they are too long, shown their headings, and asked for search
  strings in the documents' own words, and
  `fighthealthinsurance/document_grep.py` fills the window with the
  passages that best cover those strings, labelled by page. Only internal
  models are asked, at every step: plan documents are patient data.
- **The chooser always opts into external models**, because its inputs are
  synthetic, with no patient data (`fighthealthinsurance/chooser_tasks.py`).
- **`fhi-legacy` is for appeals and prior auth.** It is an appeal-text
  fine-tune (`supports_general_instructions` returns False), so the router
  keeps it out of chat, extraction and other instruction-following work. The
  router falls back to it there, with a logged warning, only when no
  general-purpose backend is left among the candidates for that call, for
  example when the ones registered are unavailable
  (`MLRouter._general_purpose_only`). Question generation doesn't fall back
  to it when an outside model is in the same fan-out: with `use_external`,
  that is the external generalist or Perplexity, so both the generic and the
  case-specific questions get a model that can answer.

## TypeSafe (Jev)

TypeSafe's Jev is not a writer: it answers typed yes/no, multiple-choice and
scale questions about a text, for a fraction of a cent, through one client
(`ml/typesafe.py`, `TYPESAFE_API_KEY`). Every feature has its own switch,
off by default, and sends text only with the person's external-models
consent:

| Switch | What Jev does |
| --- | --- |
| `TYPESAFE_LETTER_RANKING_ENABLED` | Scores appeal drafts so the strongest shows first (`ml/letter_quality.py`). |
| `TYPESAFE_DENIAL_TRIAGE_ENABLED` | Reads the denial letter: the denial reason, the kind of plan, pre-service, urgency, the internal appeal deadline (`ml/denial_triage.py`). The review and questions pages offer the matching denial types, plan source and urgent/pre-service boxes pre-ticked, marked as read from the letter; an assistant's case, which no one reviews, takes them at a higher confidence. |
| `TYPESAFE_DEADLINE_SHOW_ENABLED` | Tells readers the deadline triage found, hedged. Off until staff labels in the Denial admin say it holds up. |
| `TYPESAFE_RESEARCH_JUDGING_ENABLED` | Judges each PubMed article against the denial's treatment; articles off topic or against it are left out of the appeal's research and offered unticked on the fax page (`ml/research_judging.py`). The Appeal Arena's evidence verdicts use it too, and fall through to our own model where Jev gives none ([chooser.md](chooser.md)); real appeals do not. |
| `FHI_CHAT_JEV_GATE_ENABLED`, `TYPESAFE_CHAT_SHADOW_ENABLED` | Checks and scores chat replies ([chat-pipeline.md](chat-pipeline.md)). |
| `TYPESAFE_FOLLOWUP_QUESTIONS_ENABLED` | In the follow-up round below, answers "are the answers enough?" for people who allowed outside models; our own model answers it for everyone else (`ml/followup_questions.py`). |

Spend is capped by `FHI_SPEND_TYPESAFE_*` (`ml/spend.py`). The model usage
dashboard's Jev panel shows whether each feature is on and working (its last
answer and last failure) and the deploy-time probe
([model-backend-health.md](model-backend-health.md)); the spend rows in its
chat routing policy panel show the month's TypeSafe spend per use.

### Follow-up questions

An extra round between the questions page and the appeal, on by default
(set `FHI_FOLLOWUP_QUESTIONS_ENABLED=false` to turn it off; the test
configurations pin it off). Once the person has answered the questions page,
a yes/no comes first: do those answers give the appeal enough? Jev answers
it for people who allowed outside models (with
`TYPESAFE_FOLLOWUP_QUESTIONS_ENABLED`, off by default); otherwise, or when
Jev is off or fails, one of our own models does (`answers_are_enough`). On a
no, our own model writes at most two follow-up questions
(`get_followup_questions`, which can still say nothing is missing), and the
appeal is written from both rounds' answers.

It runs once per procedure and diagnosis (recorded in
`Denial.followup_questions`), never for someone who answered nothing, and
within 18 seconds: running out of time or any failure goes straight on to
the appeal.

## Options

1. **Hosted API (simplest).** Export `ANTHROPIC_API_KEY` (or `DEEPINFRA_API`,
   `OPENROUTER_API_KEY`, or one of the Azure pairs below). Keep the routing above in mind: hosted
   models serve appeals as the backup tier, apart from Nemotron's side-by-side
   draft (with `DEEPINFRA_API`).

2. **Self-hosted model.** Serve the model with an OpenAI-compatible server
   (the team uses vLLM), then point the legacy internal backend at it:

   ```bash
   export HEALTH_BACKEND_HOST=localhost
   export HEALTH_BACKEND_PORT=8001
   # Only if the served model name is not the default
   # (totallylegitco/fighthealthinsurance_model_v0.5):
   export HEALTH_BACKEND_MODEL=your-served-model-name
   ```

   - The app calls `http://HOST:PORT/v1/chat/completions`, so the server must
     expose the OpenAI `/v1` API.
   - That call is plain HTTP (there is no TLS option), and a request carries
     patient and plan details. Run the server on the same machine, or on a
     private network you trust, as production does inside its cluster. To
     reach one anywhere else, use an encrypted tunnel (SSH or WireGuard)
     rather than exposing the port.
   - `HEALTH_BACKEND_PORT` defaults to `80` when unset.
   - Do not use port 8000: `scripts/run_local.sh` serves the web app there.
   - The default model is a 7B fine-tune. Serving it needs a GPU; the
     project's guidance has been an RTX 3090 (24 GB) or equivalent.
   - The current internal models use two more backends with the same shape:
     `NEW_HEALTH_BACKEND_HOST` / `_PORT` / `_MODEL` and
     `ALPHA_HEALTH_BACKEND_HOST` / `_PORT` / `_MODEL`.
   - A model on the retired list (`fighthealthinsurance/ml/retired_models.py`)
     is never registered or called, even with its host set. The
     `NEW_HEALTH_BACKEND_*` default, the May fine-tune, is on it, so that slot
     serves a model only when `NEW_HEALTH_BACKEND_MODEL` names another one.
   - On a machine where `kubectl` can see the team's cluster,
     `scripts/run_local.sh` port-forwards the cluster backends and sets
     `HEALTH_BACKEND_*` and `NEW_HEALTH_BACKEND_*` itself, overriding what
     you exported or put in `.env` (see
     [local-development.md](local-development.md)).
   - Local model platforms such as [Ollama](https://ollama.com/) and
     [Lemonade](https://lemonade-server.ai/) serve the OpenAI API under `/v1`
     too, so the same variables can point at them. For example, Lemonade on
     its default port:

     ```bash
     export HEALTH_BACKEND_HOST=localhost
     export HEALTH_BACKEND_PORT=13305   # Ollama's default is 11434
     export HEALTH_BACKEND_MODEL=full_model_name
     ```

     Set `HEALTH_BACKEND_MODEL` to the model's full name, exactly as the
     server lists it at `/v1/models`, tag or quantization suffix included.
     The health sweep marks the backend unhealthy when that name is not in
     the list (`model_is_ok` in `ml_models.py`).
   - A general model served this way still fills the `fhi-legacy` slot, so
     chat and extraction use it only as the fallback described in
     [Which model serves which request](#which-model-serves-which-request).

3. **Hosted generative models (Azure, Anthropic, and others).** Set the
   relevant API keys (see the next section). These models are used when the
   user leaves the external-models consent on: Nemotron writes beside our
   model, and the rest are the fallback after the internal models.

## External and Azure generative models

The router auto-discovers any external backend whose API key (and, for Azure,
endpoint) is configured. Each model is registered under a friendly name that is
recorded for usage tracking in both the regular appeal workflow and the chooser
(for example `azure-openai/gpt-5.5`, `azure-anthropic/claude-opus-4-8`,
`anthropic/claude-opus-4-8`). Configured names are printed in the
`All loaded models` log line when a process first builds the router. The
router is built lazily, on the first model call or by
`python manage.py check_model_backends`, not at import. Context-only models
such as `sonar` are not listed in that line.

| Provider | Class in `ml_models.py` | Required env vars | Friendly name (or prefix) |
| --- | --- | --- | --- |
| Azure OpenAI (GPT) | `RemoteAzureOpenAI` | `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT` | `azure-openai/` |
| Azure AI Foundry (Claude) | `RemoteAzureClaude` | `AZURE_ANTHROPIC_API_KEY`, `AZURE_ANTHROPIC_ENDPOINT` | `azure-anthropic/` |
| Anthropic (direct) | `RemoteAnthropic` | `ANTHROPIC_API_KEY` | `anthropic/` |
| Anthropic (Appeal Arena only) | `AnthropicArena` | `ANTHROPIC_API_KEY` | `anthropic-arena/` |
| DeepInfra | `DeepInfra` | `DEEPINFRA_API` | the model id |
| Fireworks (our fine-tune) | `FireworksFineTune` | `FIREWORKS_API_KEY`, `FIREWORKS_FHI_MODEL` | `fireworks/fhiv0.9` (`FIREWORKS_FHI_MODEL_NAME`) |
| Perplexity (citations only) | `RemotePerplexity` | `PERPLEXITY_API` | `sonar` |
| LunaRoute (Appeal Arena only) | `LunaRoute` | `LUNA_ROUTE_KEY` | `lunaroute/` |
| OpenRouter | `OpenRouter` | `OPENROUTER_API_KEY` | `openrouter/` |
| OpenRouter (Appeal Arena only) | `OpenRouterArena` | `OPENROUTER_API_KEY` | `openrouter-arena/` |
| OpenRouter web search (context only) | `OpenRouterWebSearch` | `OPENROUTER_API_KEY` | `openrouter-web-search` |

`FireworksFineTune` serves our own fine-tune (a LoRA trained on Fireworks,
`FIREWORKS_FHI_MODEL` being its `accounts/<account>/models/<model>` id) as a
serverless LoRA. The weights are ours, but Fireworks hosts them, so it is an
external model, asked only when the person allows outside models. It is
registered as `fireworks/fhiv0.9`.

The same fine-tune on our own GPU is `FineTuneInternal`, registered as plain
`fhiv0.9` when `FINE_TUNE_HEALTH_BACKEND_HOST` is set (`_PORT` defaults to
8001, `_MODEL` to `fhiv0.9`). It is internal, so it needs no consent. Its vLLM
also serves the base model without the fine-tuning (`_BASE_MODEL`, default
`muse-glimmer-30b-nvfp4`), which `FineTuneBaseInternal` offers to the Appeal
Arena only. A name is never shared by an internal and an external backend: if
both register one, the router keeps the internal backend, leaves the external
one out and logs an error.

Perplexity is context-only: it finds citations and never generates an appeal
by itself. LunaRoute (`https://gw.lunaroute.com/v1`, OpenAI-compatible)
offers `lunaroute/deepseek-4.1-flash` and `lunaroute/glm-5.3` for synthetic
text only (`synthetic_only`): they are registered by name outside every
general pool, and chat refuses them even if `FHI_CHAT_OUTSIDE_MODELS` names
one, so no appeal, summary, question or conversation of a person's reaches
LunaRoute, and the privacy policy need not name it. The Appeal Arena tries
them on its synthetic cases (`CHOOSER_FORCE_MODEL`, see
[chooser.md](chooser.md)). Like every remote model they also need to be on
`ENABLED_REMOTE_MODELS` when that allow-list is set. When DeepInfra or
Perplexity has no key, building the router logs a `Skipping model ... No
token found` warning; without `LUNA_ROUTE_KEY` it logs `Skipping chat model
lunaroute/<model> (<model id>) of LunaRoute: not_configured: LUNA_ROUTE_KEY
not set` for each LunaRoute model. Either is expected, not a fault. Every
model the router left out, and why (no key, not on `ENABLED_REMOTE_MODELS`,
retired, failed to build), is listed on one INFO line, `MLRouter: skipped
models: ...`, next to `MLRouter: chat/arena-only models: ...` for the ones it
did register; a `CHOOSER_FORCE_MODEL` name that is not registered repeats its
reason in the arena's warning. So when the arena's LunaRoute models are
missing, those lines say whether the key or the allow-list kept them out.

`AnthropicArena` and `OpenRouterArena` are the same arrangement for the
arena's default hosted models: `anthropic-arena/claude-opus-5-5`, called with
our own `ANTHROPIC_API_KEY`, and `openrouter-arena/openai/gpt-6.1-sol`, over
OpenRouter. Both are registered outside every general pool, synthetic-only,
and seated by `CHOOSER_FORCE_MODEL`. The OpenRouter requests carry the same
provider preferences as OpenRouter's other models (no data collection, zero
data retention).

LunaRoute serves one request at a time per model and hard-fails the rest, so
each process lets only `LUNA_ROUTE_MAX_PARALLEL` (default 1; 0 for no limit)
LunaRoute calls per model be in flight at once. A call over that is never
made: it fails at once (counted as `skipped_busy` in
`fhi_ml_call_failures_total`), like a backend backing off after a 429, and
the caller moves on to the next backend as it would from any failure. The
count is per process only; a call that collides with another pod's is
refused by LunaRoute and fails over the same way.

**OpenRouter.** One key reaches many hosted models through
OpenRouter's OpenAI-compatible API (`https://openrouter.ai/api/v1`). By
default it registers `openrouter/google/gemini-3.8-flash` (speed tier) and
`openrouter/anthropic/claude-sonnet-5.5` (quality tier), both ranked below
the frontier models already in the external fan-out, so OpenRouter is a
backup to them; `OPENROUTER_MODELS` (comma-separated OpenRouter ids)
replaces that list. OpenRouter passes each request on to an upstream
provider, so every request asks it to use only providers that do not
collect the data (`provider.data_collection: "deny"`) and only
zero-data-retention endpoints (`provider.zdr: true`). A model with no such
endpoint fails rather than going somewhere that keeps the text. Set
`OPENROUTER_REQUIRE_ZDR=false` to drop the ZDR requirement (the
data-collection one stays). Requests also carry OpenRouter's attribution
headers (`HTTP-Referer`, `X-OpenRouter-Title`), which name the site, never
the request. A credit refusal (HTTP 402) pauses OpenRouter for the day like
the other providers (`manage.py unpause_spend openrouter`); its spend is not
budgeted here, so set a credit limit on the key itself.

**Web search for extra citations.** With `OPENROUTER_API_KEY` set,
OpenRouter's web search (the `openrouter:web_search` server tool, run by
`anthropic/claude-haiku-5.5`, or `OPENROUTER_WEB_SEARCH_MODEL`) adds
citations to an appeal ([`ml/web_search_context.py`](../fighthealthinsurance/ml/web_search_context.py)):

- **Only the treatment.** It is sent the procedure and diagnosis, never the
  letter, the history or anything about the person: the same terms the
  PubMed search sends, so like that search it runs whether or not the
  person left the external-models consent on.
- **Non-blocking.** It runs beside the citation backends, inside the
  citation step's existing time box (at most 25 seconds), and a failure,
  timeout or missing key just means no web citations.
- **Results are judged before they are used.** The model's own answer is
  thrown away; only the pages the search returned (title, URL, excerpt) are
  kept. A page that is only a "verify you're not a robot" check is left out
  by a pattern match, before any model is asked. Each of the rest is asked the same three questions research judging asks of a
  PubMed article (on topic? supports the treatment? argues against it?), by
  Jev when `TYPESAFE_RESEARCH_JUDGING_ENABLED` is on and the person allowed
  outside models (`Denial.use_external`, read again first), else by our own
  best general-purpose model. Pages judged off topic or against the treatment are
  dropped, and so are pages nobody could judge in time. With no judge at
  all (no model of our own and Jev off) the search is not run. At most three are
  kept, strongest support first, and added after the CMS citations.
- **The Appeal Arena too.** Its synthetic cases get the same judged web
  pages as evidence beside their PubMed articles, marked "web page" for
  voters, with the verdict that kept them (`CHOOSER_WEB_SEARCH`, see
  [chooser.md](chooser.md)).
- **Settings.** `OPENROUTER_WEB_SEARCH_ENABLED=false` turns it off;
  `OPENROUTER_WEB_SEARCH_ENGINE` picks OpenRouter's search engine (`exa`,
  `native`, `parallel`, ...; OpenRouter chooses when unset);
  `OPENROUTER_WEB_SEARCH_MAX_RESULTS` (1-25, default 5) sets how many pages
  a search returns. Each search costs OpenRouter's search fee on top of the
  model's tokens (about a cent).

**Serpent API, and searching for the insurer.** With `APISERPANT_KEY`
(spelled that way) or `SERPENT_API_KEY` set, [Serpent API](https://apiserpent.com/docs) is asked up to three
searches per appeal: the treatment (procedure and diagnosis, as OpenRouter's
search is), the insurance company with the procedure, and the insurance
company with the diagnosis
([`ml/serpent_search.py`](../fighthealthinsurance/ml/serpent_search.py)).
It works with or without OpenRouter's search and runs beside it, in the same
time box. The results are judged together under the rules above: up to eight
are judged instead of five, and still at most three are kept.

- The insurer's name is sent only once the denial is matched to an
  `InsuranceCompany`, and as that table spells it. The free text in
  `Denial.insurance_company` can hold anything, so it is never sent; an
  insurer we have no match for is not searched for. The match can still be
  being made when a speculative run starts, so it is waited for, up to six
  seconds, beside the other searches.
- No search runs without a procedure, since there would be nothing to judge
  the results against.
- After HTTP 401, 402 or 403 the process stops asking for 15 minutes, and
  after a 429 for one minute.
- Serpent's privacy policy says it stores the first 200 characters of each
  query and deletes them after 90 days (read 2026-12-23).
- The Appeal Arena's cases have no insurer, so they get the treatment search
  only.
- The searches run at once. An account that has never paid is allowed one at a
  time, so expect 429s on one.

**Fallback keys.** Every key above except LunaRoute's can be paired with a
second key for the same provider, set as `SECONDARY_<name>` (`SECONDARY_ANTHROPIC_API_KEY`,
`SECONDARY_OPENROUTER_API_KEY`,
`SECONDARY_DEEPINFRA_API`, `SECONDARY_AZURE_OPENAI_API_KEY`, and so on). The
primary key is sent until the provider refuses it: for a rate limit (HTTP
429), for credit or quota that ran out, or as a revoked key or disabled
account (HTTP 401/403). That request is then sent again with the fallback key
before anything is filed against the provider, and the fallback key keeps
serving while the refused key is passed over: for the response's
`Retry-After` (60s without one) after a rate limit, for an hour after a
quota refusal (`FHI_KEY_QUOTA_COOLDOWN_SECONDS`), or for the auth refusal
cooldown (`FHI_AUTH_REFUSAL_COOLDOWN_SECONDS`, 15 minutes) after a 401/403.
A key answering 2xx ends its cooldown at once. While every configured key is
passed over, the model is skipped until the first cooldown ends, and the last
refusal is filed as it was with one key: a credit refusal pauses the provider
for the day, and a 429 backs the model off on Anthropic and Azure (DeepInfra
and Perplexity do not back off after a 429). The fallback key is optional and
never registers a backend on its own: the primary variable must be set.

**Set up Azure-hosted models (Claude and OpenAI):**

1. In the [Azure AI Foundry](https://ai.azure.com/) / Azure OpenAI portal,
   create a resource and **deploy** the model(s) you want (for example
   `gpt-5.5`, `claude-opus-4-8`). Note the *deployment name*: that is the
   model id sent on the wire.
2. Copy the resource's **API key** and endpoint. The two providers use
   different API surfaces:
   - **Azure OpenAI (GPT)** is OpenAI-compatible. Use the v1 base URL, for
     example `https://my-resource.openai.azure.com/openai/v1`. A trailing
     `/chat/completions` is tolerated and stripped.
   - **Azure AI Foundry (Claude)** uses the native Anthropic **Messages API**.
     Use the base URL ending in `/anthropic`, for example
     `https://my-resource.services.ai.azure.com/anthropic`. The
     `/v1/messages` path is appended automatically. The bare resource host
     and a URL ending in `/v1/messages` are normalized to the same thing.
3. Set the variables in the environment that starts the server, or in `.env`
   for a local run (see [How the settings are read](#how-the-settings-are-read)):

   ```bash
   # Azure OpenAI (GPT family)
   export AZURE_OPENAI_API_KEY=...
   export AZURE_OPENAI_ENDPOINT=https://my-resource.openai.azure.com/openai/v1

   # Azure AI Foundry (Claude family)
   export AZURE_ANTHROPIC_API_KEY=...
   export AZURE_ANTHROPIC_ENDPOINT=https://my-resource.services.ai.azure.com/anthropic
   ```

4. By default the deployments provisioned on the project's Azure resource are
   registered. The lists live in `DEFAULT_MODELS` on `RemoteAzureOpenAI` and
   `RemoteAzureClaude`; today they are `gpt-5.5` for Azure OpenAI, and
   `claude-opus-4-8` and `claude-fable-5` for Azure Claude. If your deployment
   names differ, list them explicitly with `AZURE_OPENAI_MODELS` /
   `AZURE_ANTHROPIC_MODELS` (comma-separated).
   - The override **replaces** the default list.
   - A listed deployment that is also in `DEFAULT_MODELS` keeps its default
     cost and routing tier, so re-listing a default model through the
     override does not change which models the default fan-out picks
     (`MLRouter.best_external_models`). A name the table does not know gets
     the `custom` tier, which ranks below `frontier` and `premium`; routing
     ranks by tier before cost.
   - A name listed twice registers once.

**Restricting which remote models load:** set `ENABLED_REMOTE_MODELS` to a
comma-separated list of names to enable *only* those **remote** generation
models.

- Friendly names and internal names (for example an Azure deployment name)
  both match.
- A name that matches nothing is silently ignored, so check the
  `All loaded models` line.
- **Always enabled** regardless of this setting: local/internal models (for
  example `fhi-legacy` and the other self-hosted backends) and context-only
  models (for example Perplexity `sonar`, used for citations).
- When the variable is unset or blank (the default), every configured model
  is enabled.

```bash
# Of the remote providers, load only Azure Opus and Azure GPT-5.5
# (local models still load):
export ENABLED_REMOTE_MODELS="azure-anthropic/claude-opus-4-8,azure-openai/gpt-5.5"
```

**Testing remote model features with local models:** Azure OpenAI uses the
standard OpenAI API format, so its settings can point at a locally hosted,
OpenAI-compatible server (such as the ones in option 2). The app then calls
that model through its remote-model code, which allows more testing without
token costs.

```bash
export AZURE_OPENAI_ENDPOINT=http://localhost:13305/v1   # your server's /v1 base URL
export AZURE_OPENAI_API_KEY=your-local-key-or-dummy-value
export AZURE_OPENAI_MODELS=full_local_model_name
```

- The key must be set even if your local server does not check one: the
  backend does not register without it (`RemoteAzureOpenLike.__init__`). It
  is sent as a Bearer token.
- The endpoint is used as given, apart from a trailing `/chat/completions`,
  so include `/v1`.
- The model registers as `azure-openai/<name>` in the `custom` tier, and it
  counts as an external model. Chat and appeals call external models only
  while the external-models consent is on: "Allow external AI models" on the
  chat consent page, or "Increase the number of possible appeals and use
  external models" on the first appeal page. Both start checked. With it
  off, they call only the internal backends
  (`HEALTH_BACKEND_*` and the others in option 2).
- In chat, external models are asked alongside the internal ones. For
  appeals they are only the backup tier, so leave the internal backends
  unset if you want appeals to reach this model.

To check that each enabled backend actually answers, see
[model-backend-health.md](model-backend-health.md).
