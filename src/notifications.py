# src/notifications.py
import os
import requests
from dotenv import load_dotenv

load_dotenv()


def _post_to_slack(text: str, attachments: list, console_title: str):
    webhook_url = os.getenv("SLACK_WEBHOOK_URL")

    if not webhook_url or "YOUR/WEBHOOK" in webhook_url:
        print(f"\n--- [CONSOLE ALERT FALLBACK: SLACK WEBHOOK NOT SET] ---")
        print(console_title)
        for att in attachments:
            for field in att["fields"]:
                print(f"\n{field['title'].upper()}:\n{field['value']}")
        print("-------------------------------------------------------\n")
        return

    payload = {"text": text, "attachments": attachments}
    response = requests.post(webhook_url, json=payload, timeout=10)
    if response.status_code == 200:
        print("✓ Successfully dispatched Slack alert.")
    else:
        print(f"✗ Failed to dispatch Slack alert: {response.status_code}, {response.text}")


def _trend(pct) -> str:
    if pct is None:
        return "n/a"
    arrow = "▲" if pct >= 0 else "▼"
    return f"{arrow} {pct:+.1f}%"


def _summary_fields(summary: dict, movers: str) -> list:
    return [
        {"title": "Latest usage date", "value": summary["usage_date"], "short": True},
        {"title": "Total cost (USD)", "value": f"${summary['latest_total']:,.2f}", "short": True},
        {"title": "vs previous day", "value": _trend(summary["vs_prev_pct"]), "short": True},
        {"title": "vs 14-day average", "value": _trend(summary["vs_baseline_pct"]), "short": True},
        {"title": "Top movers vs baseline", "value": movers, "short": False},
    ]


def send_slack_summary(table_name: str, summary: dict, movers: str, passed: bool):
    """Sent after every scan: cost trend plus the scan result."""
    status = "✅ Scan passed" if passed else "⚠️ Scan found issues"
    trend = _trend(summary["vs_baseline_pct"])
    text = f"{status} for `{table_name}`: latest day ${summary['latest_total']:,.2f} ({trend} vs 14-day avg)"
    attachments = [{
        "color": "#36A64F" if passed else "#FFA500",
        "fields": _summary_fields(summary, movers),
    }]
    _post_to_slack(text, attachments, console_title=text)


def send_slack_alert(table_name: str, failed_checks: list, rca: str, remediation: str,
                     summary: dict | None = None, movers: str = ""):
    failed_names = "\n".join(f"• {c['name']}" for c in failed_checks)
    text = f"🚨 *Cost / Data Quality Incident: `{table_name}`* ({len(failed_checks)} check(s) failed)"

    fields = [{"title": "Failed checks", "value": failed_names, "short": False}]
    if summary:
        fields += _summary_fields(summary, movers)
    fields += [
        {"title": "Automated root cause analysis", "value": rca, "short": False},
        {"title": "Recommended remediation", "value": remediation, "short": False},
    ]
    _post_to_slack(text, [{"color": "#FF0000", "fields": fields}], console_title=text)
