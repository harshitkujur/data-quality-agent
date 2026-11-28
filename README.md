# Data Quality Agent (Cloud Cost Anomaly Demo)

A FastAPI service that watches a daily cloud and AI-API billing table in DuckDB. It runs Soda Core data quality checks after each load. When a check fails, a LangGraph agent (Groq-hosted Llama 3.3 70B) writes a root-cause analysis and a remediation plan, then posts them to Slack.

The project is a demo. The billing feed is simulated, the git context is mocked, and the quality rules in `config/checks.yml` cover the defect kinds the simulator produces (see [Data quality checks](#data-quality-checks)).

---

## Contents

1. [Architecture](#architecture)
2. [Repository layout](#repository-layout)
3. [Quick start](#quick-start)
4. [Configuration](#configuration)
5. [Running](#running)
6. [Auto mode](#auto-mode)
7. [API reference](#api-reference)
8. [Data model](#data-model)
9. [Data quality checks](#data-quality-checks)
10. [Agent workflow](#agent-workflow)
11. [Concurrency and the single-writer rule](#concurrency-and-the-single-writer-rule)
12. [Cleanup](#cleanup)
13. [Troubleshooting](#troubleshooting)
14. [Known gaps](#known-gaps)

---

## Architecture

```
                    ┌───────────────────────── FastAPI process (uvicorn, one container) ─────────────────────────┐
                    │                                                                                            │
 curl / seeder ───► │  /demo/ingest/{kind}  /demo/stats  /demo/auto/*  /trigger-scan                              │
                    │        │                    │                          │                                   │
                    │        ▼                    ▼                          ▼                                   │
                    │  database.ingest_day   database.stats          background task                              │
                    │  (holds _ingest_lock)                          run_quality_check_and_triage                  │
                    │        │                                              │                                    │
                    │        │        ┌─────────────────────────────────────┤                                    │
                    │        │        │                                     │                                    │
                    │  auto thread ───┘  (every N s: ingest_day + scan)      │                                    │
                    │        │                                              ▼                                    │
                    │        ▼                                   Soda Core scan (config/checks.yml)              │
                    │  ┌─────────────────────────┐                reuses database.get_cursor()                   │
                    │  │ DuckDB  (one connection │ ◄──────────────────────────┘                                  │
                    │  │ in this process, cursors│                                 │ on failure                    │
                    │  │ per consumer)           │                                 ▼                               │
                    │  └────────────┬────────────┘                LangGraph agent: analyze_root_cause ──► generate_remediation
                    │               │                                   │ (ChatGroq, Llama 3.3 70B)                │
                    │   data/demo.duckdb (volume)                       │ calls cost_context() on DuckDB           │
                    │                                                   ▼                                          │
                    │                                        notifications.send_slack_alert ──► Slack webhook (or console fallback)
                    └────────────────────────────────────────────────────────────────────────────────────────────┘
```

### Components

| Component | File | Responsibility |
|---|---|---|
| HTTP API and scheduler | `src/main.py` | FastAPI app, lifespan hooks, scan orchestration, demo endpoints, auto-mode thread |
| Storage and simulator | `src/database.py` | Owns the single DuckDB connection, creates the table, seeds 30 days of history, generates simulated days with optional defects, computes cost context |
| Agent | `src/agent.py` | LangGraph state machine with two LLM steps (root cause, then remediation) |
| Alerts | `src/notifications.py` | Posts to Slack via webhook, or prints to the console when no webhook is set |
| Quality rules | `config/checks.yml` | SodaCL checks run against `daily_costs`: completeness, sign, duplicates, provider list, spike z-score, missing provider feed |
| Demo client | `interactive_seeder.py` | Terminal menu that calls the HTTP API. Uses only `requests` |
| Image | `Containerfile` | Python 3.11-slim image; DuckDB file lives on `/data` |

### Key design decisions

- **One process owns DuckDB.** DuckDB allows one writer per file. Only the FastAPI process opens `DUCKDB_PATH`. Soda and the agent reuse that process's connection, through `database.get_cursor()`. No script or `podman exec` should open the file.
- **Serialized writes.** `ingest_day()` holds a module-level lock. The manual menu and the auto-mode timer both go through it, so they never compute the same "next day".
- **Background scans.** Manual ingest queues the scan with FastAPI `BackgroundTasks`. Auto mode runs the scan inline on its own thread.
- **Defects are injected at the source.** `ingest_day(kind)` shapes the simulated rows (for example, 12x Opus cost for `spike`). Soda then has to detect them from the data, as it would in production.
- **Deterministic plumbing, LLM reasoning.** The graph has two fixed steps. Only the text of the RCA and the plan comes from the LLM.

---

## Repository layout

```
data-quality-agent/
├── config/
│   └── checks.yml          # SodaCL data quality checks for daily_costs
├── src/
│   ├── __init__.py         # (package marker, if present)
│   ├── agent.py            # LangGraph agent: RCA + remediation with ChatGroq
│   ├── database.py         # DuckDB connection, schema, simulator, cost context, stats
│   ├── main.py             # FastAPI app, scan orchestration, demo and auto-mode endpoints
│   └── notifications.py    # Slack webhook or console fallback
├── data/                   # local DuckDB file when running outside the container (git-ignored)
├── interactive_seeder.py   # terminal menu for demo scenarios and auto mode
├── Containerfile           # image build
├── requirements.txt        # pinned Python dependencies
├── .containerignore        # excluded from the image build context
├── .gitignore
├── .env.example            # placeholder variable names only
└── .env                    # real secrets (never committed)
```

---

## Quick start

Requirements: Podman, Python 3.10+ (only if you run outside the container), and a Groq API key.

```bash
# 1. Clone and enter the project
cd data-quality-agent

# 2. Create your local env file and fill in the values (see Configuration)
cp .env.example .env
$EDITOR .env

# 3. Build the image
podman build -t dq-agent -f Containerfile .

# 4. Start the agent with auto mode on (one simulated day every 30 s)
podman run -d --replace --name dq-agent -p 8000:8000 \
  --env-file .env -e AUTO_INGEST_SECONDS=30 -e AUTO_DEFECT_PROB=0.2 \
  -v dq-data:/data dq-agent

# 5. Watch it work
podman logs -f dq-agent
```

The script does steps 3 and 4 for you, and sends normal days only by default:

```bash
./startup.sh                # normal data only
./startup.sh --defects      # inject defects on 20% of ticks
./startup.sh --defects=0.5  # inject defects on 50% of ticks
```

Open the API docs at <http://localhost:8000/docs>.

Local run without Podman (for development):

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export DUCKDB_PATH=data/demo.duckdb
python -m uvicorn src.main:app --host 0.0.0.0 --port 8000
```

---

## Configuration

Copy `.env.example` to `.env`. Never commit `.env`; it is listed in `.gitignore`. Keep `.env.example` to placeholders only.

| Variable | Read by | Default | Purpose |
|---|---|---|---|
| `GROQ_API_KEY` | `src/agent.py` | none | Groq API key for ChatGroq. Required for triage to run |
| `SLACK_WEBHOOK_URL` | `src/notifications.py` | unset | Slack incoming webhook. If unset or still a placeholder, alerts print to the console |
| `DUCKDB_PATH` | `src/database.py` | `data/demo.duckdb` (`/data/demo.duckdb` in the image) | Path to the DuckDB file. Must be on a volume in containers |
| `AUTO_INGEST_SECONDS` | `src/main.py` | `0` (off) | If above 0, auto mode starts at app startup with this tick interval. Minimum 5 |
| `AUTO_DEFECT_PROB` | `src/main.py` | `0.0` | Probability (0 to 1) that an auto tick injects a random defect |

Invalid `AUTO_*` values stop the app at startup on purpose. A value of `AUTO_INGEST_SECONDS` between 1 and 4 is rejected.

---

## Running

### Container (recommended)

```bash
podman run -d --replace --name dq-agent -p 8000:8000 --env-file .env -v dq-data:/data dq-agent
```

Without auto mode, the app waits for manual triggers. Use the seeder or `curl`:

```bash
python interactive_seeder.py          # menu: scenarios 0 to 5, auto mode 7 to 9
curl -X POST http://localhost:8000/demo/ingest/spike
```

### Startup time

The first start takes about 1 to 2 minutes on some machines: the Soda and LangChain imports are CPU-heavy. Wait for `Application startup complete.` in `podman logs` before calling the API.

### Health check

```bash
curl http://localhost:8000/demo/stats
```

Returns the latest simulated date and its totals. A response means the app and DuckDB are up.

---

## Auto mode

Auto mode simulates the daily billing load on a timer. Each tick is one simulated day:

1. `database.ingest_day(kind)` appends the next day. `kind` is `normal`, or with probability `AUTO_DEFECT_PROB` one of `spike`, `null`, `negative`, `duplicate`, `missing_feed`.
2. `run_quality_check_and_triage("daily_costs")` runs the Soda scan and, on failure, the agent and Slack alert.
3. One line is logged: `[auto] 2026-12-05 kind=spike rows=9`.

Each tick is one simulated day, so simulated dates move forward past today's real date. This is expected. The first 30 days of history are generated ending yesterday, and each tick adds one more day.

A failed tick (for example a Groq or Slack error) logs a traceback and the loop keeps running. Starting twice returns 409. Shutdown stops the loop after the in-flight tick finishes.

Start it at runtime:

```bash
curl -X POST "http://localhost:8000/demo/auto/start?seconds=30&defect_prob=0.2"
curl http://localhost:8000/demo/auto/status
curl -X POST http://localhost:8000/demo/auto/stop
```

---

## API reference

| Method | Path | Purpose | Notes |
|---|---|---|---|
| POST | `/trigger-scan?table_name=daily_costs` | Queue a Soda scan (and triage on failure) in the background | Returns `Queued` |
| POST | `/demo/ingest/{kind}` | Ingest one simulated day with the given kind, then queue a scan | `kind` in `normal`, `spike`, `null`, `negative`, `duplicate`, `missing_feed`. Unknown kind returns 400 |
| GET | `/demo/stats` | Latest usage date, its total cost, and row count | |
| POST | `/demo/auto/start?seconds=30&defect_prob=0.0` | Start auto mode | `seconds >= 5`, `0 <= defect_prob <= 1`. 400 on bad input, 409 if running |
| POST | `/demo/auto/stop` | Stop auto mode | Waits for an in-flight tick |
| GET | `/demo/auto/status` | `running`, `seconds`, `defect_prob`, `last_tick`, `last_kind` | |

Interactive docs are served at `/docs`.

---

## Data model

One table, `daily_costs`, created by `database.init_db()` at startup if it does not exist.

| Column | Type | Notes |
|---|---|---|
| `usage_date` | DATE | One row set per simulated day |
| `provider` | VARCHAR | `ANTHROPIC`, `AWS`, `GCP`, `AZURE` |
| `service` | VARCHAR | For example `claude-opus`, `EC2`, `BigQuery` |
| `project` | VARCHAR | Owning team or workload |
| `usage_quantity` | DOUBLE | In the unit of the service (tokens in millions, instance-hours, and so on) |
| `cost_usd` | DECIMAL(12,2) | Can be NULL (defect `null`) or negative (defect `negative`) |
| `currency` | VARCHAR | Default `USD` |
| `ingested_at` | TIMESTAMP | Default `current_timestamp` |

On first start with an empty table, `init_db()` generates 30 days of clean history. Each day has nine rows, one per feed in `FEEDS` in `src/database.py`. Costs are a baseline with a weekend factor (0.7) and ±8% noise. Quantities are derived from cost and a unit price.

`cost_context()` returns the top five movers for the latest day against the 14-day average. The agent sends this to the LLM.

---

## Data quality checks

Checks live in `config/checks.yml` and are written in SodaCL. The scan connects to the same DuckDB connection the app uses:

```python
scan.set_data_source_name("duckdb")
scan.add_duckdb_connection(database.get_cursor())
scan.add_sodacl_yaml_file("config/checks.yml")
```

The current rules, and the simulator defect each one catches:

| Check in `checks.yml` | Type | Catches defect |
|---|---|---|
| `row_count > 0` | SodaCL metric | Empty load |
| `missing_count(cost_usd) = 0` | SodaCL metric | `null` (AWS export without costs) |
| `min(cost_usd) >= 0` | SodaCL metric | `negative` (mis-posted EC2 credit) |
| `duplicate_count(usage_date, provider, service, project) = 0` | SodaCL metric | `duplicate` (export loaded twice) |
| `invalid_count(provider) = 0` against `ANTHROPIC, AWS, GCP, AZURE` | SodaCL metric | Unknown provider |
| Failed-rows query: cost z-score > 3 and cost > 1.5x the 14-day baseline, latest date only | Custom SQL | `spike` (Opus cost 12x) |
| Failed-rows query: providers with no rows for the latest usage date | Custom SQL | `missing_feed` (GCP absent) |

The spike check needs baseline history to compute a z-score. The 30-day seed provides it. Each check has a `name:` that appears in the Slack alert and the agent prompt.

---

## Agent workflow

`src/agent.py` builds a LangGraph `StateGraph` over this state:

```
failed_checks, table_name, git_context, cost_context, root_cause_analysis, remediation_plan
```

```
analyze_root_cause ──► generate_remediation ──► END
```

1. **analyze_root_cause**: gathers `git_context` from `mock_git_context_retriever` (a fixed sample deploy message) and `cost_context` from DuckDB, then asks the LLM whether the incident is a real cost event or a data defect.
2. **generate_remediation**: turns the RCA into a three-step plan: data action, cost containment, and a preventive rule.

The result goes to `send_slack_alert`. With no webhook configured, the RCA and plan print to the container log.

The LLM is `llama-3.3-70b-versatile` on Groq, `temperature=0.0`, `max_retries=2`.

---

## Concurrency and the single-writer rule

| Rule | Where it is enforced |
|---|---|
| Only the app process opens the DuckDB file | `database.py` opens one connection at import; all users take cursors from it |
| Soda reuses the app connection | `run_quality_check_and_triage` calls `scan.add_duckdb_connection(database.get_cursor())` |
| No two writers compute the same next day | `_ingest_lock` in `database.py` wraps `ingest_day()` |
| Auto-mode state changes are atomic | `_auto_lock` in `main.py` guards start and stop |
| A failed tick cannot kill the loop | `_auto_loop` catches exceptions per tick |

Do not run scripts that open the `.duckdb` file while the container is running. Use the HTTP API instead.

---

## Cleanup

These commands remove demo state. Read each one before running it.

```bash
# Stop auto mode without stopping the container
curl -X POST http://localhost:8000/demo/auto/stop

# Stop and remove the container (keeps the image and data volume)
podman stop dq-agent && podman rm dq-agent

# Remove the image
podman rmi dq-agent

# Remove the data volume. DESTROYS the simulated billing history; the next start regenerates 30 days
podman volume rm dq-data

# Remove local build artifacts (not your .env)
rm -rf .venv __pycache__ src/__pycache__ data/
```

To reset the demo to a clean state: stop and remove the container, remove the volume, then start again as in [Quick start](#quick-start).

Keep `.env` unless you want to rotate keys. To rotate, change the values in `.env`, then recreate the container with `--replace`. Do not commit `.env`.

---

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `curl` gets no response for 1 to 2 minutes after start | Normal on first start (heavy imports). Check `podman logs dq-agent` for `Application startup complete.` |
| `400 seconds must be >= 5` on auto start | Use `seconds` of 5 or more |
| `409 auto mode is already running` | Call `/demo/auto/stop` first, or check `/demo/auto/status` |
| `ValueError` at startup mentioning auto env | `AUTO_INGEST_SECONDS` is between 1 and 4, or `AUTO_DEFECT_PROB` is outside 0 to 1 |
| Scan log shows a SodaCL parse error | A check in `config/checks.yml` is malformed. The file is copied into the image at build time, so after editing it, rebuild with `podman build` and recreate the container with `--replace` |
| Defect injected but no triage | Check the scan log: a defect that does not break any rule (for example a `spike` too small for the z-score threshold) passes. Adjust the threshold in `checks.yml` |
| `[CONSOLE ALERT FALLBACK]` in the logs | `SLACK_WEBHOOK_URL` unset or still a placeholder. Expected in demo mode |
| Groq errors in an auto tick | Check `GROQ_API_KEY`. The tick logs a traceback and the loop continues |
| "database is locked" or a similar DuckDB error | Another process has the `.duckdb` file open. Stop it; only the app should touch the file |

---

## Known gaps

- `mock_git_context_retriever` returns a fixed sample, not real deploy history.
- The billing feed is simulated. There is no real cloud billing export.
- `.env.example` is currently empty, so copy the variable names from the Configuration table.
- Slack alerts are delivered only on triage. There is no alert for a clean scan.
