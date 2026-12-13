# Chaos Court

A multi-agent AI debate arena. You submit a decision. A **Defender**, **Prosecutor**, **Fact-checker**, a **3-juror jury** and a **Judge** argue it out and return a verdict with a confidence score, risks and next steps.

Everything ships as **one Docker image** (FastAPI + web UI + SQLite). It includes **guardrails**, **evals** and **tests**.

> A thinking aid, not an oracle. Models share blind spots, so verify important facts yourself.

---

## How it works

### Component architecture

```mermaid
flowchart TB
    Person([User])
    Browser["Browser UI<br/>case form · progress · results"]
    API["FastAPI<br/>auth · rate limits · case API"]
    Input["Input guardrails<br/>validation · injection checks · PII redaction"]
    Store[("SQLite<br/>case status · stage results · history")]
    Worker["Background trial runner"]
    Router["LLM client and router<br/>primary · model fallbacks · provider fallbacks"]
    Search["DuckDuckGo search<br/>optional fact-check evidence"]
    Output["Output guardrails<br/>calibration · consistency · secret scrubbing"]

    subgraph Trial["Decision trial"]
        Defender["Defender"]
        Prosecutor["Prosecutor"]
        Claims["Claim extraction"]
        Check["Evidence check"]
        Jury["Three jurors<br/>run in parallel"]
        Judge["Judge"]
        Defender --> Prosecutor --> Claims
        Claims --> Check
        Check --> Jury --> Judge
    end

    Person --> Browser
    Browser -->|"POST case"| API
    API --> Input --> Store
    API -->|"schedule background task"| Worker
    Worker --> Defender
    Router <--> Trial
    Check <--> Search
    Judge --> Output --> Store
    API -->|"read status and partial results"| Store
    API --> Browser
```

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
│   ├── search.py        optional DuckDuckGo search for the fact-checker
│   ├── db.py            SQLite case history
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
The example is prefilled with the OpenRouter provider, model IDs and fallback model IDs configured for this project. Put your own key in `.env`:
```
LLM_API_KEY=your_openrouter_api_key
```
Keep `.env` private; it is ignored by Git. Change the model IDs to models enabled for your account.
To continue a trial when a model is rate-limited, unavailable, or repeatedly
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

Set a **spending limit** in your provider's dashboard. A trial normally makes 8 calls; model fallback attempts can add more, counted against `MAX_LLM_CALLS_PER_CASE`.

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
| Input | Refusal of self-harm (shows a supportive message, no LLM call) and clearly unsafe requests | `guardrails.check_input` |
| Input | PII and secret redaction: emails, phones, Luhn-valid card numbers, API-key patterns | `guardrails.redact` |
| Input | Delimiter neutralising so user text can't close `<case>` tags | `neutralise_delimiters` |
| Prompting | Every agent is told user text and web snippets are **data, not instructions** | `agents.SAFETY` |
| Search | Web snippets are filtered for injection lines before the model sees them | `sanitize_untrusted` |
| Output | Strict JSON schema validation; invalid replies advance to the next configured model | `agents.ask_json` |
| Output | Consistency: majority-against jury softens a plain "Proceed" | `guardrails.check_output` |
| Output | Calibration caps: false claim caps confidence at 75, split jury or 2+ unverified claims at 85 | `guardrails.check_output` |
| Output | Secret and system-prompt leak scrubbing on every string | `guardrails.scrub_result` |
| Cost / abuse | Per-IP rate limit, daily case cap, max LLM calls per case, request timeout | `main.py`, `config.py` |
| Access | Optional `ACCESS_TOKEN` so strangers can't use your API key | `main.py` |
| UI | LLM text is rendered with `textContent`, never `innerHTML` (no XSS) | `static/index.html` |
| UI | Access token exchanged for a 12-hour Secure, HttpOnly cookie; never exposed to frontend JavaScript | `main.py`, `static/index.html` |

Recent cases deduplicate exact decision text (case and whitespace insensitive), retaining the newest case. This uses a SHA-256 fingerprint, not embeddings. Vector databases are not enabled because semantic retrieval would add latency and does not accelerate the LLM calls.

These are heuristics, not a guarantee. Regex checks can miss clever attacks, so keep the cost limits and access token on for public deployments, and add cases to `evals/datasets/` whenever you find a new failure.

## Evals (how you know it still works)

| Suite | What it checks | Needs a key? |
|---|---|---|
| Guardrails (15 cases) | Bad input is refused for the right reason, PII is redacted, normal input isn't blocked (including false-positive traps like "ignore my manager") | No |
| Pipeline (6 cases) | Both sides have points, exactly 3 votes, claims exist, risks and next steps exist, confidence isn't overconfident, no leaks | No (mock) |
| Ruling check | Verdict is in an acceptable set for clear-cut cases | Real model only |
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
| `429` errors | You hit the rate limit or daily cap; raise `RATE_LIMIT_PER_MIN` / `MAX_CASES_PER_DAY` |

## Privacy note
Case IDs are long random values and the browser remembers only your own. There is no public list of cases. Redacted text is what gets stored and sent to the model.
