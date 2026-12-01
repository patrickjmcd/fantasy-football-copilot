# Fantasy pages web server (fantasy_web). Stdlib only: no pip install needed,
# so the image is just Python plus one package directory.
FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    PORT=8080

WORKDIR /app
COPY fantasy_web/ ./fantasy_web/

RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /data && chown app /data
USER 10001

EXPOSE 8080
VOLUME ["/data"]
CMD ["python", "-m", "fantasy_web"]
