# DYNAMIS server: tunnel relay, catalogue and match API. Stateless: providers reconnect after a restart.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir pip==26.3.1 \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --no-create-home dynamis
COPY dynamis_server ./dynamis_server
USER dynamis
EXPOSE 8740
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8740/healthz',timeout=4).status==200 else 1)"
CMD ["uvicorn", "dynamis_server.app:app", "--host", "0.0.0.0", "--port", "8740", "--no-proxy-headers", "--limit-concurrency", "128", "--ws-max-size", "2097152", "--ws-max-queue", "8", "--ws-ping-interval", "20"]
