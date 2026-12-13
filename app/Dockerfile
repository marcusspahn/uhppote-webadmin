FROM python:3.12-alpine
ARG VERSION=dev
LABEL org.opencontainers.image.title="uhppote-webadmin" org.opencontainers.image.licenses="MIT" org.opencontainers.image.source="https://github.com/marcusspahn/uhppote-webadmin" org.opencontainers.image.version="${VERSION}"
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY uhppote.py app.py VERSION ./
COPY templates ./templates
RUN adduser -D -u 1000 app && mkdir -p /data && chown app /data
USER app
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
CMD ["gunicorn", "-w", "1", "--threads", "4", "-b", "0.0.0.0:8080", "--access-logfile", "-", "app:app"]
