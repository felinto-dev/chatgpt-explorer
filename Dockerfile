# ChatGPT Explorer — imagem sem dependências externas (só stdlib)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CHATGPT_ARCHIVE_DIR=/data \
    CHATGPT_ARCHIVE_PORT=8765 \
    CHATGPT_ARCHIVE_HOST=0.0.0.0

WORKDIR /app

# o código é todo stdlib: nada de pip install, imagem pequena e build offline-friendly
COPY *.py index.html ./

# usuário sem privilégios; /data é o único lugar com escrita (senha, banco, anexos)
RUN useradd --system --uid 10001 --home /data app \
    && mkdir -p /data \
    && chown -R app:app /data /app

USER app
VOLUME ["/data"]
EXPOSE 8765

# a página raiz responde 200 sem sessão (o login é client-side)
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/', timeout=4).status==200 else 1)"

CMD ["python3", "app.py"]
