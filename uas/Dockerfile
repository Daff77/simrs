FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY uas/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt
COPY uas ./uas
COPY services ./services
RUN useradd --system --uid 10001 simrs
USER simrs
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 30 --graceful-timeout 25 uas.runtime:app"]
