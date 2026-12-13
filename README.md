# Chaos Court

A multi-agent AI debate arena. You submit a decision. A **Defender**, **Prosecutor**, **Fact-checker**, a **3-juror jury** and a **Judge** argue it out and return a verdict with a confidence score, risks and next steps.

Everything ships as **one Docker image** (FastAPI + web UI + SQLite). It includes **guardrails**, **evals** and **tests**.

[**Try the live website**](https://court-chaos.onrender.com/)

> A thinking aid, not an oracle. Models share blind spots, so verify important facts yourself.

---

## How it works

![Chaos Court workflow](Assets/ChaosCourt_Characters.gif)

1. **Submit** a decision you want stress-tested.
2. **Safety check** refuses unsafe, prompt-injection or non-decision input.
3. **Redact** hides emails, cards and API keys before anything is stored.
4. **Save** the clean case, then the trial starts in the background.
5. **Defender** argues FOR, **Prosecutor** argues AGAINST.
6. **Fact-Checker** searches the web and marks key claims verified, unverified or false.
7. **Jury** of 3 votes independently.
8. **Judge** rules: Proceed, Proceed with conditions, or Do not proceed.
9. **Output guardrails** cap shaky confidence and scrub secrets.
10. **Verdict** shows the ruling, risks and next steps.
11. **Evals** (52 tests) check the guardrails and full trials; pass rate must be 90%+.



### Request and persistence sequence

```mermaid
sequenceDiagram
    actor User
    participant UI as Browser UI
    participant API as FastAPI
    participant Guard as Input guardrails
    participant DB as SQLite
    participant Trial as Trial runner
    participant LLM as LLM provider router
    participant Web as Web search
    participant Output as Output guardrails

    User->>UI: Submit decision and context
    UI->>API: POST /api/cases
    API->>Guard: Validate, detect injection, redact PII
    Guard-->>API: Safe case input
    API->>DB: Save queued case
    API-->>UI: 202 Accepted + case ID
    API-)Trial: Start background trial
    Trial->>LLM: Defender, then Prosecutor
    Trial->>DB: Save stage results
    Trial->>LLM: Extract checkable claims
    Trial->>Web: Search claim evidence (when enabled)
    Web-->>Trial: Search snippets
    Trial->>LLM: Check snippets against claims
    par Juror 1
        Trial->>LLM: Vote independently
    and Juror 2
        Trial->>LLM: Vote independently
    and Juror 3
        Trial->>LLM: Vote independently
    end
    Trial->>LLM: Judge synthesizes the arguments and jury
    Trial->>Output: Calibrate ruling and scrub output
    Output->>DB: Save guarded verdict and mark complete
    loop Until complete
        UI->>API: GET /api/cases/{id}
        API->>DB: Read current status and partial results
        DB-->>API: Case record
        API-->>UI: Progress and available results
    end
```

- **Input:** a case (max 2000 chars), optional context, and a case type.
- **Output:** verdict (`Proceed`, `Proceed with conditions`, `Do not proceed`), confidence 0-100, strongest arguments, risks, next steps, fact-check flags, jury votes, and any guardrail notes.
- Defender completes first and its arguments are saved before Prosecutor starts rebutting them. The three jurors run in parallel.
- One trial uses **7 LLM calls when search is disabled or returns no results**, or 8 when claim checking is needed: defender, prosecutor, claim extraction, optional claim check, 3 jurors, judge. Jurors run concurrently; fallback attempts add calls.

For useful results, state the specific choice and options, include relevant facts and constraints (such as goals, timeline, budget, or experience), and explain what matters most or remains uncertain. Leave out private details.

## Project layout

```
chaos-court/
├── app/
│   ├── main.py          API routes, auth token, rate limit, background runner
│   ├── pipeline.py      run_trial(): the full debate (pure, reusable by tests and evals)
│   ├── agents.py        prompts + validated JSON outputs for each role
│   ├── guardrails.py    input and output guardrails
│   ├── llm.py           Anthropic / OpenAI / Ollama / offline mock client
│   ├── search.py        optional DuckDuckGo search (short queries, source links)
│   ├── db.py            SQLite case history, login sessions, retention
│   ├── schemas.py       pydantic models
│   └── static/index.html  the web UI
├── evals/               eval runner + datasets (guardrail cases, debate cases)
├── tests/               pytest unit and API tests
├── scripts/smoke_test.sh  end-to-end check against a running server
├── Dockerfile  docker-compose.yml  .env.example  requirements*.txt
```

---

## Step by step: run it

### Step 0. Prerequisites
- Docker Desktop (or Docker Engine) installed.
- Optional: Python 3.12 if you want to run tests without Docker.
- An LLM API key **or** nothing at all (use the offline `mock` mode first).

### Step 1. Clone the repository
```bash
git clone https://github.com/Ibrahim-Naseef/Court-Chaos.git
cd Court-Chaos
```

### Step 2. Try it with no key (offline mock model)
```bash
docker build -t chaos-court .
docker run --rm -p 8000:8000 -e LLM_PROVIDER=mock chaos-court
```
Open http://localhost:8000 and click **Open case**. The mock model returns canned answers, so you can see the whole flow, the guardrails and the UI without spending anything.

### Step 3. Use a real model
Copy the example settings, then add your provider API key:
```bash
cp .env.example .env
```
`.env.example` starts in `mock` mode (offline demo, no key needed). To use a real model, switch the provider, add your key, and change the model IDs to ones enabled for your account. The OpenRouter settings below are prefilled:
```
LLM_PROVIDER=openai
LLM_API_KEY=your_openrouter_api_key
```
Keep `.env` private; it is ignored by Git. To continue a trial when a model is rate-limited, unavailable, or repeatedly
returns invalid structured output, configure up to nine provider-compatible
alternatives in `LLM_FALLBACK_MODELS`, separated by commas. The configured
`LLM_MODEL` is tried first; the app switches to the next available model and
keeps using it for later calls in that trial. Model IDs and free-tier quotas
vary by provider/account, so only include models enabled for your endpoint.
Each fallback request counts toward `MAX_LLM_CALLS_PER_CASE`.
Fallbacks cannot bypass provider-wide account quotas; they only help when limits
or availability differ between models.

For example, with an OpenAI-compatible endpoint:
```
LLM_MODEL=nvidia/nemotron-3.5-lightning:free
LLM_FALLBACK_MODELS=liquid/lfm-3-1.7b:free,meta/muse-ember-1.1:free
```
To fail over across providers, set `LLM_FALLBACK_BACKENDS` to a JSON array of
up to four distinct, authorized endpoints. A request tries the primary provider
and its model fallbacks first, then each configured backend. Each backend object
requires `provider`, `model`, and (for hosted providers) `api_key`; OpenAI-
compatible endpoints also require `base_url`. `provider` is the API format:
use `openai` for providers exposing an OpenAI-compatible chat-completions API,
`anthropic` for Anthropic, or `ollama` for a local Ollama server. Duplicate
endpoint origins are rejected so multiple keys for the same service are not
used to rotate around its limits. Put this JSON in the host's secret environment
settings rather than committing keys.

Example:
```json
[{"name":"groq","provider":"openai","base_url":"https://api.groq.com/openai/v1","model":"your-enabled-model","api_key":"YOUR_GROQ_API_KEY"}]
```
Run with a volume so case history survives restarts:
```bash
docker run --rm -p 8000:8000 --env-file .env -v court-data:/data chaos-court
```
Or use Compose (same thing, one command):
```bash
docker compose up --build
```
Open http://localhost:8000. Stop with `Ctrl+C`.

Set a **spending limit** in your provider's dashboard. A trial normally makes 7 to 8 calls; model fallback attempts can add more, counted against `MAX_LLM_CALLS_PER_CASE`.

### Step 4. (Optional) Free local models with Ollama
```bash
docker compose --profile local-llm up --build -d
docker compose exec ollama ollama pull llama3.2
```
In `.env` set `LLM_PROVIDER=ollama` and `OLLAMA_URL=http://ollama:11434`, then `docker compose up -d` again. For a different model per juror, set `JURY_MODELS=llama3.2,mistral,phi3` after pulling each one. Local models need RAM (16 GB is comfortable for small models) and are slower without a GPU.

### Step 5. Run the tests
```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -q
```
Dependencies are pinned in `requirements.txt` for reproducible builds. Update them deliberately, then re-run `pytest` and the evals.

### Step 6. Run the evals
Offline (free, checks structure and guardrails):
```bash
python -m evals.run_evals --provider mock
```
Against your real model, with LLM-as-judge scoring:
```bash
LLM_PROVIDER=anthropic LLM_API_KEY=your_key python -m evals.run_evals --judge
```
Results print to the terminal and save to `evals/reports/latest.json`. The command exits with code 1 if the pass rate is below `--min-pass` (default 0.9).

### Step 7. Smoke test a running container
```bash
./scripts/smoke_test.sh http://localhost:8000
```

---

## Guardrails (what protects the app, and your wallet)

| Layer | Guardrail | Where |
|---|---|---|
| Input | Length limits (2000 chars case, 2000 context) | `guardrails.check_input` |
| Input | Prompt-injection detection ("ignore previous instructions", fake tags) | `guardrails.INJECTION_PATTERNS` |
| Input | Refusal of first-person self-harm statements (shows a supportive message, no LLM call; topics such as "a suicide prevention app" are allowed) and clearly unsafe requests | `guardrails.check_input` |
| Input | PII and secret redaction: emails, phones, Luhn-valid card numbers, API-key patterns | `guardrails.redact` |
| Input | Delimiter neutralising so user text can't close `<case>` tags | `neutralise_delimiters` |
| Prompting | Every agent is told user text and web snippets are **data, not instructions** | `agents.SAFETY` |
| Search | Web snippets are filtered for injection lines before the model sees them | `sanitize_untrusted` |
| Output | Strict JSON schema validation; invalid replies advance to the next configured model | `agents.ask_json` |
| Output | Consistency: majority-against jury softens a plain "Proceed"; a Judge who overrules a unanimous jury is flagged and confidence capped (70 or 60) | `guardrails.check_output` |
| Output | Calibration caps: false claim caps confidence at 75, split jury or 2+ unverified claims at 85 | `guardrails.check_output` |
| Output | Secret and leaked prompt-text scrubbing on every string (the ordinary words "system prompt" are left alone) | `guardrails.scrub_result` |
| Cost / abuse | Per-IP rate limit, per-IP daily cap, global daily cap, max LLM calls per case, request timeout; limiter memory is bounded | `main.py`, `config.py` |
| Cost / abuse | `X-Forwarded-For` is read from the right (`TRUSTED_PROXY_HOPS`), so clients cannot forge their IP to dodge limits | `main.client_ip` |
| Reliability | A model that fails or returns bad JSON is skipped for the rest of the trial; if one has failed, jurors start one at a time and a failing juror cancels the others, so the call budget is not burned. HTTP 429 is retried once (Retry-After honoured, max 5s); models that reject JSON mode are retried without it | `llm.py`, `pipeline.py` |
| Reliability | Cases interrupted by a restart are marked as errors on startup instead of staying "running" forever | `main.lifespan`, `db.recover_interrupted` |
| Access | Optional `ACCESS_TOKEN` so strangers can't use your API key (non-ASCII tokens are rejected cleanly, never a 500) | `main.py` |
| UI | LLM text is rendered with `textContent`, never `innerHTML` (no XSS) | `static/index.html` |
| UI | Access token exchanged for a 12-hour Secure, HttpOnly cookie holding a random session id (only its hash is stored). Logout and changing `ACCESS_TOKEN` revoke sessions immediately | `main.py`, `db.py`, `static/index.html` |
| Data | Delete any case from the UI or `DELETE /api/cases/{id}`; cases are also deleted automatically after `RETENTION_DAYS` (default 30) | `main.py`, `db.py` |

### Settings added for limits, privacy and jury quality

| Variable | Default | What it does |
|---|---|---|
| `MAX_CASES_PER_IP_PER_DAY` | `10` | Daily cases per client (a hash of the IP is stored, not the IP). `0` turns it off. Stops one user from using up the global `MAX_CASES_PER_DAY`. |
| `TRUSTED_PROXY_HOPS` | `1` | Only used when `TRUST_PROXY=1`. How many proxies sit in front of the app; the client IP is taken that many entries from the right of `X-Forwarded-For`. Check your host's header to pick the right number. If every visitor looks like one IP, raise it. |
| `RETENTION_DAYS` | `30` | Cases older than this are deleted hourly. `0` keeps them forever. |
| `JURY_DIVERSE` | `1` | When `LLM_FALLBACK_MODELS` is set and `JURY_MODELS` is not, each juror starts on a different model so the votes are less correlated. `0` keeps all jurors on the primary model. |

Recent cases deduplicate exact decision text (case and whitespace insensitive), retaining the newest case. This uses a SHA-256 fingerprint, not embeddings. Vector databases are not enabled because semantic retrieval would add latency and does not accelerate the LLM calls.

These are heuristics, not a guarantee. Regex checks can miss clever attacks, so keep the cost limits and access token on for public deployments, and add cases to `evals/datasets/` whenever you find a new failure.

## Evals (how you know it still works)

| Suite | What it checks | Needs a key? |
|---|---|---|
| Guardrails (28 cases) | Bad input is refused for the right reason, PII is redacted, normal input isn't blocked (including false-positive traps like "ignore my manager") | No |
| Pipeline (24 cases) | Both sides have points, exactly 3 votes, claims exist, risks and next steps exist, confidence isn't overconfident, no leaks | No (mock) |
| Ruling check | Verdict is in an acceptable set for the 15 labelled clear-cut cases (obviously bad and obviously good decisions) | Real model only |
| LLM-as-judge (`--judge`) | Balance and groundedness scored 1-5 by the model | Yes |

Add your own cases as new lines in `evals/datasets/*.jsonl`.

---

## Deploy to Render

Render builds and runs the Dockerfile directly from your GitHub repository; a separate container registry is not required.

1. Push the repository to GitHub.
2. In the [Render Dashboard](https://dashboard.render.com/), choose **New → Web Service**, connect the repository, and select the `main` branch.
3. Let Render detect the `Dockerfile` (or choose Docker as the runtime). Use the default build and start commands.
4. In the service's **Environment** settings, add:
   - `LLM_PROVIDER` = `openai`
   - `OPENAI_BASE_URL` = `https://openrouter.ai/api/v1`
   - `LLM_MODEL` = `nvidia/nemotron-3.5-lightning:free`
   - `LLM_API_KEY` = your OpenRouter key (mark it as a secret)
   - `LLM_FALLBACK_MODELS` = `liquid/lfm-3-1.7b:free,meta/muse-ember-1.1:free`
   - `TRUST_PROXY` = `1`
   - `TRUSTED_PROXY_HOPS` = `1` (raise it if every visitor appears to share one IP; see Settings above)
   - `ENABLE_SEARCH` = `1`
   - `DATA_DIR` = `/data`
   - `ACCESS_TOKEN` = a private sign-in token for the prototype (leave blank only if you intentionally want an unrestricted public demo)
5. If you need case data to survive restarts and deploys, attach a persistent disk mounted at `/data`. Render persistent disks may require a paid plan; without a disk, SQLite history can be lost when the service restarts.
6. Click **Create Web Service**. When the deployment finishes, open its HTTPS URL. Render can automatically redeploy when you push later changes to the connected branch.

Free model IDs and provider quotas can change. If a configured model is unavailable on your account, replace it in the Render environment settings with a currently enabled model. Never paste API keys into the repository or README.

Vercel is a poor fit for this single image: trials run as background tasks and the history is a SQLite file, and both assume a long-lived process.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `LLM_API_KEY is not set` | Add it to `.env` and use `--env-file .env` (or Compose) |
| `anthropic returned HTTP 401/404` | Wrong key, or the `LLM_MODEL` name isn't available to your account |
| Case stuck on "The court is in session" | Check `docker logs <container>`; local models can be slow on CPU, raise `LLM_TIMEOUT` |
| Can't reach Ollama from the container | Use `http://host.docker.internal:11434` (Mac/Windows) or the compose `local-llm` profile |
| History disappears | Mount a volume at `/data` (`-v court-data:/data`) |
| `429` errors | You hit the rate limit or a daily cap; raise `RATE_LIMIT_PER_MIN`, `MAX_CASES_PER_IP_PER_DAY` or `MAX_CASES_PER_DAY` |
| "The server restarted while this case was running" | The service restarted mid-trial. Open the case again. |
| Everyone gets rate-limited together behind a proxy | Raise `TRUSTED_PROXY_HOPS` so the real client IP is used |

## Privacy note
Case IDs are long random values and the browser remembers only your own. There is no public list of cases. Redacted text is what gets stored and sent to the model. When web search is on, the short search query for each checked claim is sent to DuckDuckGo; set `ENABLE_SEARCH=0` to keep everything off third-party search. Cases are deleted automatically after `RETENTION_DAYS` (default 30) and you can delete one at any time with the **Delete this case** button.

## Screenshots

### 1. Start a case
Choose a sample or enter a decision, add context, and select a case type.

![Chaos Court case form](Assets/Image1.png)

### 2. Compare arguments and check claims
Review the Defender and Prosecutor arguments alongside evidence-based fact-check results.

![Chaos Court arguments and fact-check](Assets/Image2.png)

### 3. Review the jury and verdict
See each juror’s vote, the judge’s ruling, confidence, key risks, and suggested next steps.

![Chaos Court jury and verdict](Assets/Image3.png)
