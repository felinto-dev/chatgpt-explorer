# ChatGPT Explorer — image with no external dependencies (stdlib only)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CHATGPT_ARCHIVE_DIR=/data \
    CHATGPT_ARCHIVE_PORT=8765 \
    CHATGPT_ARCHIVE_HOST=0.0.0.0

WORKDIR /app

# all code is stdlib: no pip install, small image, offline-friendly build
COPY *.py index.html ./

# unprivileged user; /data is the only writable path (password, database, attachments)
RUN useradd --system --uid 10001 --home /data app \
    && mkdir -p /data \
    && chown -R app:app /data /app

USER app
VOLUME ["/data"]
EXPOSE 8765

# the root page answers 200 without a session (login is client-side)
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/', timeout=4).status==200 else 1)"

CMD ["python3", "app.py"]
