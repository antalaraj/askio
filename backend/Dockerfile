FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN useradd --create-home --shell /bin/bash appuser

COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -c requirements.lock -r requirements.txt

COPY . .
RUN mkdir -p /var/lib/askio/geoip && chown -R appuser:appuser /app /var/lib/askio/geoip

USER appuser

EXPOSE 5000

CMD ["sh", "-c", "alembic upgrade head && python -m services.geoip_updater --ensure && gunicorn -c gunicorn.conf.py app:app"]
