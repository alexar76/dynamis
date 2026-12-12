# The aimarket node beside the DYNAMIS server: signed well-known and manifest, invoke -> the server's market routes.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN python -m pip install --no-cache-dir pip==26.3.1 \
    && python -m pip install --no-cache-dir aimarket-hub==3.22.8 \
    && useradd --uid 10001 --create-home node
WORKDIR /app
COPY node.toml .
RUN mkdir -p /app/data && chown node /app/data
USER node
EXPOSE 9090
CMD ["aimarket", "node", "serve", "--config", "node.toml", "--host", "0.0.0.0", "--port", "9090"]
