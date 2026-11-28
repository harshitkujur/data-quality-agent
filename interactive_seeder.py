# interactive_seeder.py  -- demo remote control (only needs `requests`)
import requests

API = "http://localhost:8000"
MENU = {
    "0": "normal",        # clean day: scan should pass
    "1": "spike",         # runaway Claude Opus loop, 12x cost
    "2": "null",          # AWS export arrived with no costs
    "3": "negative",      # mis-posted credit on EC2
    "4": "duplicate",     # export loaded twice
    "5": "missing_feed",  # GCP feed missing
}

while True:
    print("\n[0] Normal day   [1] Claude cost spike   [2] NULL costs (AWS)")
    print("[3] Negative cost   [4] Duplicate load   [5] Missing GCP feed   [6] Exit")
    choice = input("Choice: ").strip()
    if choice == "6":
        break
    if choice in MENU:
        try:
            print(requests.post(f"{API}/demo/ingest/{MENU[choice]}", timeout=10).json())
            print("Scan queued. Watch the agent logs (podman logs -f dq-agent) for the RCA.")
        except requests.exceptions.ConnectionError:
            print("[Error] Agent API is not reachable at", API)
    else:
        print("Invalid choice.")
