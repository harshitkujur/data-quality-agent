FROM python:3.11-slim

WORKDIR /app

# Logs show up immediately in `podman logs`; DuckDB file lives on the mounted volume
ENV PYTHONUNBUFFERED=1 \
    DUCKDB_PATH=/data/demo.duckdb

COPY requirements.txt .
RUN pip install --upgrade pip wheel "packaging>=24.0"
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY config ./config
COPY interactive_seeder.py .

EXPOSE 8000
CMD ["python", "-m", "uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]