FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PUBLIC_DEMO_MODE=1 DB_DIR=/app/data/state
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python -c "from zoneinfo import ZoneInfo; ZoneInfo('America/New_York')" \
    && useradd --create-home --uid 1000 demo \
    && install -d -o demo -g demo /app/data/state
COPY src/ src/
COPY skills/playbooks/ skills/playbooks/
COPY data/sample/ data/sample/
USER demo
EXPOSE 8000
CMD ["sh", "-ec", "mkdir -p \"$DB_DIR\" && exec uvicorn app.server:app --host 0.0.0.0 --port \"${PORT:-8000}\" --app-dir src"]
