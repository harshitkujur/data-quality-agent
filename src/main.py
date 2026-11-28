# src/main.py
import asyncio
import os
import random
import threading
import traceback
from contextlib import asynccontextmanager

from fastapi import FastAPI, BackgroundTasks, HTTPException
from soda.scan import Scan

from src import database
from src.agent import agent_executor
from src.notifications import send_slack_alert, send_slack_summary


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()  # create table + 30 days of clean cost history if empty
    auto_seconds = int(os.getenv("AUTO_INGEST_SECONDS", "0"))
    if auto_seconds > 0:  # opt-in auto mode; invalid values fail startup loudly
        start_auto(auto_seconds, float(os.getenv("AUTO_DEFECT_PROB", "0.0")))
    yield
    await asyncio.to_thread(stop_auto)  # let an in-flight tick finish before shutdown


app = FastAPI(title="Cloud Cost Anomaly Agent", lifespan=lifespan)


def run_quality_check_and_triage(table_name: str):
    print(f"Executing Soda Core scan for table: {table_name}...")

    scan = Scan()
    scan.set_data_source_name("duckdb")
    scan.add_duckdb_connection(database.get_cursor())  # reuse the app's DuckDB connection
    scan.add_sodacl_yaml_file("config/checks.yml")
    scan.execute()
    print(scan.get_logs_text())  # shows pass/fail summary and any Soda/SQL errors

    failed_checks = []
    for check in scan.get_checks_fail():
        failed_checks.append({
            "name": check.name,
            "check_definition": check.check_cfg.source_line,  # Soda 3 checks have no .definition
            "outcome": "FAIL",
        })

    summary = database.daily_summary()
    movers = database.cost_context()

    if not failed_checks:
        print("✓ All data quality checks passed cleanly.")
        send_slack_summary(table_name, summary, movers, passed=True)
        return

    print(f"⚠️ {len(failed_checks)} check(s) failed. Initiating AI Agent triage...")

    initial_state = {
        "failed_checks": failed_checks,
        "table_name": table_name,
        "git_context": "",
        "cost_context": "",
        "root_cause_analysis": "",
        "remediation_plan": "",
    }

    final_state = agent_executor.invoke(initial_state)

    send_slack_alert(
        table_name=table_name,
        failed_checks=failed_checks,
        rca=final_state["root_cause_analysis"],
        remediation=final_state["remediation_plan"],
        summary=summary,
        movers=movers,
    )


@app.post("/trigger-scan")
def trigger_scan(background_tasks: BackgroundTasks, table_name: str = "daily_costs"):
    background_tasks.add_task(run_quality_check_and_triage, table_name)
    return {
        "status": "Queued",
        "message": f"Data quality scan and agent monitoring triggered for table: {table_name}",
    }


# ---- Demo-only endpoints: simulate the daily billing-export load ----
@app.post("/demo/ingest/{kind}")
def ingest(kind: str, background_tasks: BackgroundTasks):
    try:
        result = database.ingest_day(kind)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    background_tasks.add_task(run_quality_check_and_triage, "daily_costs")
    return {"status": "Day ingested, scan queued", **result}


@app.get("/demo/stats")
def demo_stats():
    return database.stats()


# ---- Auto mode: simulated daily load on a timer (one simulated day per tick) ----
AUTO_DEFECTS = ["spike", "null", "negative", "duplicate", "missing_feed"]
_auto_lock = threading.Lock()
_auto_thread = None
_auto_stop = threading.Event()
_auto_cfg = {"seconds": 0, "defect_prob": 0.0, "last_tick": None, "last_kind": None}


def _auto_tick(defect_prob: float):
    kind = random.choice(AUTO_DEFECTS) if random.random() < defect_prob else "normal"
    result = database.ingest_day(kind)
    _auto_cfg["last_tick"] = result["usage_date"]
    _auto_cfg["last_kind"] = kind
    print(f"[auto] {result['usage_date']} kind={kind} rows={result['rows_inserted']}")
    run_quality_check_and_triage("daily_costs")


def _auto_loop(seconds: int, defect_prob: float, stop: threading.Event):
    while not stop.wait(seconds):  # returns True as soon as stop is set
        try:
            _auto_tick(defect_prob)
        except Exception:  # Groq / Slack / SQL failure: log it and keep the loop alive
            print("[auto] tick failed, continuing:")
            traceback.print_exc()


def _auto_running() -> bool:
    return _auto_thread is not None and _auto_thread.is_alive()


def start_auto(seconds: int, defect_prob: float):
    global _auto_thread, _auto_stop
    if seconds < 5:
        raise ValueError("seconds must be >= 5")
    if not 0 <= defect_prob <= 1:
        raise ValueError("defect_prob must be between 0 and 1")
    with _auto_lock:
        if _auto_running():
            raise RuntimeError("auto mode is already running")
        _auto_stop = threading.Event()
        _auto_cfg.update(seconds=seconds, defect_prob=defect_prob)
        _auto_thread = threading.Thread(
            target=_auto_loop, args=(seconds, defect_prob, _auto_stop),
            daemon=True, name="auto-load",
        )
        _auto_thread.start()


def stop_auto() -> bool:
    """Signals the loop to stop and waits for any in-flight tick. Returns True if it was running."""
    with _auto_lock:
        if not _auto_running():
            return False
        _auto_stop.set()
        thread = _auto_thread
    thread.join(timeout=120)
    return True


@app.post("/demo/auto/start")
def auto_start(seconds: int = 30, defect_prob: float = 0.0):
    try:
        start_auto(seconds, defect_prob)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"status": "Auto mode started", "seconds": seconds, "defect_prob": defect_prob}


@app.post("/demo/auto/stop")
def auto_stop():
    was_running = stop_auto()
    return {"status": "stopped" if was_running else "not running", "running": _auto_running()}


@app.get("/demo/auto/status")
def auto_status():
    return {"running": _auto_running(), **_auto_cfg}
