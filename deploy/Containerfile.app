FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /opt/pms

COPY requirements.txt ./
RUN pip install -r requirements.txt

# The lab's model service (model.delllabs.local) is signed by an internal CA that
# certifi does not ship. Bundle that CA together with certifi and point the SSL
# env vars at it, so httpx (used by the Care Assist chat) can verify the service
# from inside the container. Without this the chat silently uses its offline
# fallback engine.
COPY deploy/lab-ca.crt ./deploy/lab-ca.crt
RUN cat "$(python -c 'import certifi; print(certifi.where())')" ./deploy/lab-ca.crt \
        > /opt/pms/ca-bundle.crt && rm -rf ./deploy
ENV SSL_CERT_FILE=/opt/pms/ca-bundle.crt \
    REQUESTS_CA_BUNDLE=/opt/pms/ca-bundle.crt

COPY app/ ./app/
COPY scripts/ ./scripts/
COPY static/ ./static/
COPY seed_export/ ./seed_export/

# Bake a fully seeded DB into /opt/pms/data (the image-local default), NOT into
# /data — /data is the orchestrator-mounted volume and must start empty so no
# root-owned files get copy-up'd into fresh volumes.
RUN python scripts/seed.py --reset \
    && find /opt/pms -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true

RUN useradd --system --uid 10001 --create-home pms \
    && chown -R pms:pms /opt/pms

USER pms
ENV PMS_DATA_DIR=/data

EXPOSE 8000
ENTRYPOINT ["python", "scripts/entrypoint.py"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]