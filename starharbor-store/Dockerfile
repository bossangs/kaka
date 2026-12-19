FROM python:3.12.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd -g 10001 shop \
    && useradd -u 10001 -g shop -M -s /usr/sbin/nologin shop \
    && mkdir -p /app/data \
    && chown shop:shop /app/data
COPY --chown=shop:shop shop ./shop
COPY --chown=shop:shop templates ./templates
COPY --chown=shop:shop static ./static
USER shop
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=20s --start-period=60s --retries=5 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=15)"
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "4", "--timeout", "45", "--access-logfile", "-", "--error-logfile", "-", "shop:create_app()"]
