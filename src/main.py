# src/main.py
from contextlib import asynccontextmanager

from fastapi import FastAPI, BackgroundTasks, HTTPException
from soda.scan import Scan

from src import database
from src.agent import agent_executor
from src.notifications import send_slack_alert


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()  # create table + 30 days of clean cost history if empty
    yield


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
            "check_definition": check.definition,
            "outcome": "FAIL",
        })

    if not failed_checks:
        print("✓ All data quality checks passed cleanly.")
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
