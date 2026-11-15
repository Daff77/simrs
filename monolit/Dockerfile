FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

COPY monolit/requirements.txt .
RUN pip install -r requirements.txt

COPY monolit/app_monolit.py ./monolit/app_monolit.py
COPY services/service-pasien/app.py ./services/service-pasien/app.py
COPY services/service-dokter/app.py ./services/service-dokter/app.py
COPY services/service-jadwal/app.py ./services/service-jadwal/app.py
COPY services/service-apotek/app.py ./services/service-apotek/app.py
COPY services/service-rawat-inap/app.py ./services/service-rawat-inap/app.py
COPY services/service-billing/app.py ./services/service-billing/app.py

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=3s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/pasien/health', timeout=2)" || exit 1

CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "2", "--threads", "4", "--timeout", "30", "monolit.app_monolit:app"]
