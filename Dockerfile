FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
COPY agents ./agents
ENV OPSAGENTS_AGENTS_DIR=/app/agents \
    OPSAGENTS_DB=/data/opsagents.db
RUN useradd --create-home app && mkdir /data && chown app /data
USER app
EXPOSE 8080
CMD ["opsagents", "serve", "--host", "0.0.0.0", "--port", "8080"]
