# Ingestion service: downloads Divvy trips and loads them into raw.divvy_trips.

# Small official Python image (Debian slim)
FROM python:3.12-slim

# Print logs immediately (no buffering) and don't write .pyc files
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Install dependencies first: this layer is cached and only rebuilt
# when requirements.txt changes, not on every code change
COPY scripts/requirements.txt scripts/requirements.txt
RUN pip install --no-cache-dir -r scripts/requirements.txt

# Then copy the code and the table definitions it runs
COPY scripts/ scripts/
COPY sql/ sql/

# Run as a normal user, not root
RUN useradd --create-home ingest && mkdir -p data/raw && chown -R ingest data
USER ingest

# Arguments from docker-compose `command:` are appended here
ENTRYPOINT ["python", "scripts/ingest.py"]
