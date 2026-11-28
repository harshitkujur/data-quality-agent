# src/database.py
import os
import random
import threading
from datetime import date, timedelta

import duckdb

DB_PATH = os.getenv("DUCKDB_PATH", "data/demo.duckdb")
os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

_conn = duckdb.connect(DB_PATH)  # this app is the only writer of the file

HISTORY_DAYS = 30

# provider, service, project, baseline daily cost (USD), approx USD per usage unit
FEEDS = [
    ("ANTHROPIC", "claude-sonnet", "support-bot",    420, 9.00),   # unit: 1M tokens
    ("ANTHROPIC", "claude-haiku",  "doc-classifier",  85, 1.20),
    ("ANTHROPIC", "claude-opus",   "research-agent", 310, 30.00),
    ("AWS",       "EC2",           "platform",       640, 0.10),   # unit: instance-hours
    ("AWS",       "S3",            "data-lake",      120, 0.023),  # unit: GB-months
    ("AWS",       "Bedrock",       "ml-platform",    210, 9.00),
    ("GCP",       "BigQuery",      "analytics",      260, 6.25),   # unit: TB scanned
    ("GCP",       "Vertex AI",     "ml-platform",    180, 9.00),
    ("AZURE",     "Azure OpenAI",  "search",         150, 10.00),
]

INSERT_SQL = """
    INSERT INTO daily_costs (usage_date, provider, service, project, usage_quantity, cost_usd)
    VALUES (?, ?, ?, ?, ?, ?)
"""


def get_cursor():
    """Each consumer gets its own cursor on the shared database."""
    return _conn.cursor()


def _generate_day(d: date):
    weekend = 0.7 if d.weekday() >= 5 else 1.0
    rows = []
    for provider, service, project, base, unit_price in FEEDS:
        cost = round(base * weekend * random.uniform(0.92, 1.08), 2)
        rows.append((d, provider, service, project, round(cost / unit_price, 2), cost))
    return rows


def init_db():
    cur = get_cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS daily_costs (
            usage_date     DATE,
            provider       VARCHAR,
            service        VARCHAR,
            project        VARCHAR,
            usage_quantity DOUBLE,
            cost_usd       DECIMAL(12,2),
            currency       VARCHAR DEFAULT 'USD',
            ingested_at    TIMESTAMP DEFAULT current_timestamp
        );
    """)
    if cur.execute("SELECT count(*) FROM daily_costs").fetchone()[0] == 0:
        today = date.today()
        for i in range(HISTORY_DAYS, 0, -1):
            cur.executemany(INSERT_SQL, _generate_day(today - timedelta(days=i)))


_ingest_lock = threading.Lock()  # auto-mode timer and manual menu must not pick the same date


def ingest_day(kind: str = "normal") -> dict:
    """Simulates the daily billing-export load, optionally with a defect."""
    with _ingest_lock:
        return _ingest_day_locked(kind)


def _ingest_day_locked(kind: str) -> dict:
    cur = get_cursor()
    d = cur.execute("SELECT max(usage_date) + 1 FROM daily_costs").fetchone()[0]
    rows = _generate_day(d)

    if kind == "spike":           # runaway Claude Opus agent loop: 12x cost
        rows = [(*r[:4], round(r[4] * 12, 2), round(r[5] * 12, 2)) if r[2] == "claude-opus" else r
                for r in rows]
    elif kind == "null":          # AWS billing export arrived without costs
        rows = [(*r[:5], None) if r[1] == "AWS" else r for r in rows]
    elif kind == "negative":      # mis-posted credit against EC2
        rows = [(*r[:5], -abs(r[5])) if r[2] == "EC2" else r for r in rows]
    elif kind == "duplicate":     # export loaded twice
        rows = rows + rows
    elif kind == "missing_feed":  # GCP feed never arrived
        rows = [r for r in rows if r[1] != "GCP"]
    elif kind != "normal":
        raise ValueError(f"unknown kind: {kind}")

    cur.executemany(INSERT_SQL, rows)
    return {"usage_date": str(d), "rows_inserted": len(rows), "kind": kind}


def cost_context() -> str:
    """Real context handed to the agent: biggest movers vs the 14-day baseline."""
    cur = get_cursor()
    latest = cur.execute("SELECT max(usage_date) FROM daily_costs").fetchone()[0]
    movers = cur.execute(f"""
        SELECT provider, service, project, latest_cost, baseline_avg, rows_latest
        FROM (
            SELECT provider, service, project,
                   round(sum(cost_usd) FILTER (WHERE usage_date = DATE '{latest}'), 2) AS latest_cost,
                   round(sum(cost_usd) FILTER (WHERE usage_date < DATE '{latest}'
                         AND usage_date >= DATE '{latest}' - INTERVAL 14 DAY) / 14, 2) AS baseline_avg,
                   count(*) FILTER (WHERE usage_date = DATE '{latest}') AS rows_latest
            FROM daily_costs
            GROUP BY provider, service, project
        )
        ORDER BY coalesce(latest_cost, 0) - coalesce(baseline_avg, 0) DESC
        LIMIT 5
    """).fetchall()
    lines = [f"Latest usage_date: {latest}. Top movers vs 14-day baseline:"]
    for provider, service, project, latest_cost, baseline, n in movers:
        lines.append(
            f"- {provider}/{service}/{project}: latest={latest_cost} "
            f"baseline_avg={baseline} rows_latest={n}"
        )
    return "\n".join(lines)


def daily_summary() -> dict:
    """Latest day's total cost vs the previous day and the 14 days before it."""
    cur = get_cursor()
    rows = cur.execute("""
        SELECT usage_date, sum(cost_usd) AS total
        FROM daily_costs
        GROUP BY usage_date
        ORDER BY usage_date DESC
        LIMIT 15
    """).fetchall()

    def pct(now, before):
        return round((now - before) / before * 100, 1) if before else None

    latest_date, latest = rows[0][0], float(rows[0][1] or 0)
    prev = float(rows[1][1] or 0) if len(rows) > 1 else None
    history = [float(t or 0) for _, t in rows[1:15]]
    baseline = sum(history) / len(history) if history else None
    return {
        "usage_date": str(latest_date),
        "latest_total": round(latest, 2),
        "vs_prev_pct": pct(latest, prev) if prev is not None else None,
        "vs_baseline_pct": pct(latest, baseline) if baseline else None,
    }


def stats() -> dict:
    cur = get_cursor()
    latest = cur.execute("SELECT max(usage_date) FROM daily_costs").fetchone()[0]
    total, rows = cur.execute(
        "SELECT sum(cost_usd), count(*) FROM daily_costs WHERE usage_date = ?", [latest]
    ).fetchone()
    return {
        "latest_usage_date": str(latest),
        "latest_day_cost_usd": float(total or 0),
        "rows": rows,
    }
