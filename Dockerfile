FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

RUN useradd --create-home --uid 1000 app
COPY requirements.txt /app/
RUN pip install -r requirements.txt
COPY . /app/
RUN mkdir -p /app/var/mail /app/staticfiles && chown -R app:app /app/var /app/staticfiles
USER app
EXPOSE 8000
ENTRYPOINT ["/app/docker/entrypoint.sh"]
# PORT and WEB_CONCURRENCY are set by hosts such as Render; defaults match local use.
CMD ["sh", "-c", "exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers ${WEB_CONCURRENCY:-3} --timeout 60"]
