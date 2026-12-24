FROM python:3.12-slim
WORKDIR /srv
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir -e .
COPY alembic.ini ./
COPY migrations ./migrations
ENV ENVIRONMENT=production RAW_DATA_DIR=/data/raw
RUN useradd --create-home app && mkdir -p /data/raw && chown -R app /data
USER app
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
