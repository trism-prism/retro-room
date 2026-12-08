FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir .
EXPOSE 8000
# Worker count comes from WEB_CONCURRENCY (uvicorn reads it); any number of workers is safe because fan-out goes
# through the op log and LISTEN/NOTIFY (PRD §4.3). --ws-max-size caps frames well above the 16 KB app limit.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--ws-max-size", "65536", "--proxy-headers"]
