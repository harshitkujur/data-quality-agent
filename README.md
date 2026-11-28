# Data Quality Agent

An agent that runs data quality checks against a database, reports the results, and sends notifications. It is packaged as a container image.

> This README describes the planned layout. Several files are still empty, so the setup and run steps below are placeholders until the code is written.

## Project structure

```
data-quality-agent/
├── config/
│   └── checks.yml          # Data quality rules to run
├── src/
│   ├── agent.py            # Agent logic that runs the checks
│   ├── database.py         # Database connection and queries
│   ├── main.py             # Entry point
│   └── notifications.py    # Alert/notification delivery
├── interactive_seeder.py   # Helper for seeding data interactively
├── Containerfile           # Container image definition
├── requirements.txt        # Python dependencies
├── .containerignore        # Files excluded from the container build
├── .env.example            # Template for environment variables (committed)
└── .env                    # Real environment variables (not committed)
```

## Prerequisites

- Python 3.10+ (for local runs)
- Podman (for container runs)

## Configuration

1. Copy the environment template and fill in your values:

   ```bash
   cp .env.example .env
   ```

2. Keep real keys only in `.env`. Do not commit it.

3. Define the data quality checks in `config/checks.yml`.

## Local setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Running

```bash
python src/main.py
```

## Container

```bash
podman build -t data-quality-agent -f Containerfile .
podman run --rm --env-file .env data-quality-agent
```

## Security

- `.env` holds secrets and must stay out of version control. Confirm it is listed in `.gitignore`.
- `.env.example` should contain placeholders only.
