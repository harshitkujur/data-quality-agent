# src/notifications.py
import os
import requests
from dotenv import load_dotenv

load_dotenv()


def send_slack_alert(table_name: str, failed_checks: list, rca: str, remediation: str):
    webhook_url = os.getenv("SLACK_WEBHOOK_URL")

    if not webhook_url or "YOUR/WEBHOOK" in webhook_url:
        print("\n--- [CONSOLE ALERT FALLBACK: SLACK WEBHOOK NOT SET] ---")
        print(f"ALERT: Cost / data quality anomaly detected in `{table_name}`")
        print(f"\nFAILED CHECKS:\n{failed_checks}")
        print(f"\nROOT CAUSE ANALYSIS:\n{rca}")
        print(f"\nREMEDIATION PLAN:\n{remediation}")
        print("-------------------------------------------------------\n")
        return

    payload = {
        "text": f"🚨 *Cost / Data Quality Incident Triggered: `{table_name}`*",
        "attachments": [
            {
                "color": "#FF0000",
                "fields": [
                    {"title": "Failed Checks", "value": str(failed_checks), "short": False},
                    {"title": "Automated Root Cause Analysis", "value": rca, "short": False},
                    {"title": "Recommended Remediation", "value": remediation, "short": False},
                ],
            }
        ],
    }

    response = requests.post(webhook_url, json=payload, timeout=10)
    if response.status_code == 200:
        print("✓ Successfully dispatched Slack alert.")
    else:
        print(f"✗ Failed to dispatch Slack alert: {response.status_code}, {response.text}")
