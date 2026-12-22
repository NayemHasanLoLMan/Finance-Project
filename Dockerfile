FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=5000 \
    DASHBOARD_MAX_WORKERS=8

WORKDIR /app

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /app/data /app/inputs/CITY /app/outputs \
    && chown -R app:app /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=app:app app.py main.py test_graph_api.py /app/
COPY --chown=app:app engine /app/engine
COPY --chown=app:app parsers /app/parsers
COPY --chown=app:app templates /app/templates
COPY --chown=app:app static /app/static

USER app
EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/api/stats', timeout=4)" || exit 1

CMD ["python", "-B", "app.py", "--host", "0.0.0.0", "--port", "5000"]
