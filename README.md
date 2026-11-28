# Data Quality Agent (Cloud Cost Anomaly Demo)

A FastAPI service that watches a daily cloud and AI-API billing table in DuckDB. After each load it runs Soda Core data quality checks and posts a cost summary to Slack. When a check fails, a LangGraph agent (Groq-hosted `openai/gpt-oss-120b`) writes a root-cause analysis and a remediation plan, and posts them to Slack as an alert.

The project is a demo. The billing feed is simulated, the git context is mocked, and the rules in `config/checks.yml` cover the defect kinds the simulator produces (see [Data quality checks](#data-quality-checks)).

---

## Contents

1. [Architecture](#architecture)
2. [Repository layout](#repository-layout)
3. [Quick start](#quick-start)
4. [Configuration](#configuration)
5. [Running](#running)
6. [Auto mode](#auto-mode)
7. [Slack messages](#slack-messages)
8. [API reference](#api-reference)
9. [Data model](#data-model)
10. [Data quality checks](#data-quality-checks)
11. [Agent workflow](#agent-workflow)
12. [Concurrency and the single-writer rule](#concurrency-and-the-single-writer-rule)
13. [Cleanup](#cleanup)
14. [Troubleshooting](#troubleshooting)
15. [Known gaps](#known-gaps)

---

## Architecture

```
Clients: curl, interactive_seeder.py, startup.sh
    |  HTTP :8000
    v
FastAPI app (src/main.py): one process, the only DuckDB writer
    |
    |-- POST /demo/ingest/{kind}        -->  database.ingest_day()  (holds _ingest_lock)
    |-- auto timer thread (every N s)   -->  database.ingest_day()  (same lock)
    |
    v
DuckDB file (data/demo.duckdb): one connection, per-consumer cursors
    |
    v
Soda Core scan (config/checks.yml), reuses database.get_cursor()
    |
    |-- all checks pass --> Slack: "Scan passed" + cost summary
    |
    `-- any check fails --> LangGraph agent
                              1. analyze_root_cause    (Groq, openai/gpt-oss-120b)
                              2. generate_remediation  (Groq, openai/gpt-oss-120b)
                              --> Slack: failure alert + cost summary
```

### Components

| Component | File | Responsibility |
|---|---|---|
| HTTP API and scheduler | `src/main.py` | FastAPI app, lifespan hooks, scan orchestration, demo endpoints, auto-mode thread |
| Storage and simulator | `src/database.py` | Owns the single DuckDB connection, creates the table, seeds 30 days of history, generates simulated days with optional defects, computes the cost summary and cost movers |
| Agent | `src/agent.py` | LangGraph state machine with two LLM steps (root cause, then remediation) |
| Alerts | `src/notifications.py` | Posts the per-scan cost summary and failure alerts to Slack, or prints them to the console when no webhook is set |
| Quality rules | `config/checks.yml` | SodaCL checks run against `daily_costs`: completeness, sign, duplicates, provider list, spike z-score, missing provider feed |
| Demo client | `interactive_seeder.py` | Terminal menu that calls the HTTP API. Uses only `requests` |
| Start and stop | `startup.sh`, `cleanup.sh` | Build, run and wait for the container; stop and remove it, with confirmation for destructive steps |
| Image | `Containerfile` | Python 3.11-slim image; DuckDB file lives on `/data` |

### Key design decisions

- **One process owns DuckDB.** DuckDB allows one writer per file. Only the FastAPI process opens `DUCKDB_PATH`. Soda and the agent reuse that process's connection through `database.get_cursor()`. No script or `podman exec` should open the file.
- **Serialized writes.** `ingest_day()` holds a module-level lock. The manual menu and the auto-mode timer both go through it, so they never compute the same "next day".
- **Background scans.** Manual ingest queues the scan with FastAPI `BackgroundTasks`. Auto mode runs the scan inline on its own thread.
- **Defects are injected at the source.** `ingest_day(kind)` shapes the simulated rows (for example, 12x Opus cost for `spike`). Soda then has to detect them from the data, as it would in production.
- **Rules decide, the model explains.** Pass or fail comes only from the SodaCL rules. The LLM is called only after a failure, and it writes the analysis and plan. It never changes data or stops a service.

---

## Repository layout

```
data-quality-agent/
├── config/
│   └── checks.yml          # SodaCL data quality checks for daily_costs
├── src/
│   ├── agent.py            # LangGraph agent: RCA + remediation with ChatGroq
│   ├── database.py         # DuckDB connection, schema, simulator, cost context, daily summary, stats
│   ├── main.py             # FastAPI app, scan orchestration, demo and auto-mode endpoints
│   └── notifications.py    # Slack summary and failure alerts, or console fallback
├── data/                   # local DuckDB file when running outside the container (git-ignored)
├── interactive_seeder.py   # terminal menu for demo scenarios and auto mode
├── startup.sh              # build and start the container (normal data by default)
├── cleanup.sh              # stop and remove the container and image (optional volume and local files)
├── Containerfile           # image build
├── requirements.txt        # pinned Python dependencies
├── .containerignore        # excluded from the image build context
├── .gitignore
├── .env.example            # placeholder variable names only
└── .env                    # real secrets (never committed)
```

---

## Quick start

Requirements: Podman, a Groq API key, and Python 3.10+ only if you run outside the container.

```bash
# 1. Enter the project
cd data-quality-agent

# 2. Create your local env file and fill in the values (see Configuration)
cp .env.example .env
$EDITOR .env

# 3. Build the image and start the agent (builds, runs, waits until the API responds)
./startup.sh                # normal data only (default)
./startup.sh --defects      # inject defects on 20% of ticks
./startup.sh --defects=0.5  # inject defects on 50% of ticks

# 4. Watch it work
podman logs -f dq-agent
```

`startup.sh` runs with auto mode on, one simulated day every 30 seconds. Override the tick with `AUTO_INGEST_SECONDS=60 ./startup.sh`. It stops with an error if `.env` is missing, the build fails, or the API doesn't respond within 5 minutes.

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
| `SLACK_WEBHOOK_URL` | `src/notifications.py` | unset | Slack incoming webhook. If unset or still a placeholder, messages print to the console |
| `DUCKDB_PATH` | `src/database.py` | `data/demo.duckdb` (`/data/demo.duckdb` in the image) | Path to the DuckDB file. Must be on a volume in containers |
| `AUTO_INGEST_SECONDS` | `src/main.py` | `0` (off) | If above 0, auto mode starts at app startup with this tick interval. Minimum 5 |
| `AUTO_DEFECT_PROB` | `src/main.py` | `0.0` | Probability (0 to 1) that an auto tick injects a random defect |

`startup.sh` passes `AUTO_DEFECT_PROB` through and sets it to `0.0` unless you pass `--defects`. Its `AUTO_INGEST_SECONDS` default is 30.

Invalid `AUTO_*` values stop the app at startup on purpose. A value of `AUTO_INGEST_SECONDS` between 1 and 4 is rejected.

---

## Running

### Container

```bash
./startup.sh
```

Or run the container directly:

```bash
podman run -d --replace --name dq-agent -p 8000:8000 --env-file .env -v dq-data:/data dq-agent
```

Without auto mode, the app waits for manual triggers. Use the seeder or `curl`:

```bash
python interactive_seeder.py          # menu: scenarios 0 to 5, auto mode 7 to 9
curl -X POST http://localhost:8000/demo/ingest/spike
```

### Startup time

The first start takes about 1 to 2 minutes on some machines: the Soda and LangChain imports are CPU-heavy. `startup.sh` waits for the API. If you start the container yourself, wait for `Application startup complete.` in `podman logs` before calling the API.

### Health check

```bash
curl http://localhost:8000/demo/stats
```

Returns the latest simulated date and its totals. A response means the app and DuckDB are up.

---

## Auto mode

Auto mode simulates the daily billing load on a timer. Each tick is one simulated day:

1. `database.ingest_day(kind)` appends the next day. `kind` is `normal`, or with probability `AUTO_DEFECT_PROB` one of `spike`, `null`, `negative`, `duplicate`, `missing_feed`.
2. `run_quality_check_and_triage("daily_costs")` runs the Soda scan. It sends a Slack summary, and on failure it runs the agent and sends the alert.
3. One line is logged: `[auto] 2026-12-05 kind=spike rows=9`.

A tick costs no model calls unless a check fails. A scan is plain SQL. With `AUTO_DEFECT_PROB=0.0`, the agent never runs.

Each tick is one simulated day, so simulated dates move forward past today's real date. This is expected. The first 30 days of history are generated ending yesterday, and each tick adds one more day.

A failed tick (for example a Groq or Slack error) logs a traceback and the loop keeps running. Starting twice returns 409. Shutdown stops the loop after the in-flight tick finishes.

Start and control it at runtime:

```bash
curl -X POST "http://localhost:8000/demo/auto/start?seconds=30&defect_prob=0.2"
curl http://localhost:8000/demo/auto/status
curl -X POST http://localhost:8000/demo/auto/stop
```

---

## Slack messages

Slack receives two kinds of message. Both are sent through `src/notifications.py`.

**Every scan (pass or fail): cost summary.** A one-line status, for example `✅ Scan passed for daily_costs: latest day $1,234.50 (▼ -3.1% vs 14-day avg)`. Attached fields:

- Latest usage date and total cost (USD)
- Change vs the previous day, as ▲ or ▼ with a percentage
- Change vs the 14-day average
- Top five cost movers against the baseline (`database.cost_context()`)

**Failing scan: failure alert.** Same cost fields, plus:

- The names of the failed checks, one per line
- The agent's root cause analysis
- The remediation plan

The alert is sent only if the agent finishes. If the model call fails, no alert is sent (see [Known gaps](#known-gaps)).

With no `SLACK_WEBHOOK_URL`, the same text prints to the container log under `[CONSOLE ALERT FALLBACK]`.

Check delivery in the logs:

```bash
podman logs dq-agent 2>&1 | grep -E "Successfully dispatched|Failed to dispatch|CONSOLE ALERT"
```

`✓ Successfully dispatched` means Slack returned HTTP 200. `✗ Failed to dispatch` shows the status code and body. Confirm in the Slack channel as well.

---

## API reference

| Method | Path | Purpose | Notes |
|---|---|---|---|
| POST | `/trigger-scan?table_name=daily_costs` | Queue a Soda scan (summary, and triage on failure) in the background | Returns `Queued` |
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

Two helpers read this table:

- `daily_summary()` returns the latest day's total, its change vs the previous day, and its change vs the 14-day average. It feeds the Slack cost summary.
- `cost_context()` returns the top five movers for the latest day against the 14-day average. It feeds the Slack message and the agent prompt.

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

The spike rule looks only at the latest usage date. Once a normal day is ingested after the spike, the spike is no longer in the window and the check passes again.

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

The LLM is `openai/gpt-oss-120b` on Groq, `temperature=0.0`, `max_retries=2`. It replaces `llama-3.3-70b-versatile`, which Groq removed for this key (it returned `404 model_not_found`).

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

`cleanup.sh` does the cleanup. By default it stops auto mode, removes the container and the image, and keeps the data volume and local files.

```bash
./cleanup.sh                 # stop auto mode, remove container and image; keep dq-data
./cleanup.sh --volume        # also delete dq-data. DESTROYS the simulated billing history
./cleanup.sh --local         # also delete .venv, __pycache__ and data/ in this project
./cleanup.sh -y --volume     # same, without the confirmation prompts
./cleanup.sh -h              # help
```

`--volume` and `--local` ask for confirmation unless you pass `-y`. `.env` is never touched.

To reset the demo: `./cleanup.sh --volume`, then `./startup.sh`.

To rotate keys: change the values in `.env`, then run `./startup.sh` again. It recreates the container with `--replace`. Do not commit `.env`.

---

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `curl` gets no response for 1 to 2 minutes after start | Normal on first start (heavy imports). `startup.sh` waits for it; otherwise check `podman logs dq-agent` for `Application startup complete.` |
| `400 seconds must be >= 5` on auto start | Use `seconds` of 5 or more |
| `409 auto mode is already running` | Call `/demo/auto/stop` first, or check `/demo/auto/status` |
| `ValueError` at startup mentioning auto env | `AUTO_INGEST_SECONDS` is between 1 and 4, or `AUTO_DEFECT_PROB` is outside 0 to 1 |
| `groq.NotFoundError: 404 ... model_not_found` in the logs | The configured model is not available to your key. The model is set in `src/agent.py`. Rebuild after changing it |
| Scan log shows a SodaCL parse error | A check in `config/checks.yml` is malformed. The file is copied into the image at build time, so after editing it, run `./startup.sh` again to rebuild |
| Defect injected but no failure | A defect that does not break any rule passes. For example, a `spike` too small for the z-score threshold. Adjust the threshold in `checks.yml` |
| Scan passed but no Slack message | Check for `Successfully dispatched` or `CONSOLE ALERT FALLBACK` in the logs. If neither appears, the scan may have crashed before the summary (see the logs for a traceback) |
| `[CONSOLE ALERT FALLBACK]` in the logs | `SLACK_WEBHOOK_URL` unset or still a placeholder. Expected in demo mode |
| Groq errors in an auto tick | Check `GROQ_API_KEY` and the model name. The tick logs a traceback and the loop continues |
| "database is locked" or a similar DuckDB error | Another process has the `.duckdb` file open. Stop it; only the app should touch the file |

---

## Known gaps

- If the agent fails (for example a model error), the failure alert is not sent. The error appears only in the logs. Sending the cost summary and an "agent unavailable" notice in that case is not implemented yet.
- `mock_git_context_retriever` returns a fixed sample, not real deploy history.
- The billing feed is simulated. There is no real cloud billing export.
- `.env.example` is currently empty, so copy the variable names from the Configuration table.
- Auto mode with a webhook set posts a cost summary on every tick. At the 30-second default that is about 120 messages an hour. There is no throttle yet.
