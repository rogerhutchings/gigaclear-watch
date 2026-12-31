FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev && mkdir /data && chown 10001:10001 /data
COPY watch.py ./
COPY gigaclear_watch ./gigaclear_watch
USER 10001:10001
ENTRYPOINT ["/app/.venv/bin/python","-u","watch.py","--data","/data"]
CMD ["--twice-daily"]
