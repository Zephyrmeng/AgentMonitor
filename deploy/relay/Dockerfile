# Agent Monitor V1 Read-Only Single-Authority Relay
# Build from repository root:
#   docker build -f deploy/relay/Dockerfile -t agent-monitor-relay:v0.10.2 .
# For reproducible production deployments, pin the base image to an explicit @sha256 digest.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --gid 10001 --system agentmonitor \
    && useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin agentmonitor \
    && mkdir -p /opt/agent-monitor-relay /var/lib/agent-monitor-relay \
    && chown 10001:10001 /var/lib/agent-monitor-relay \
    && chmod 0700 /var/lib/agent-monitor-relay

WORKDIR /opt/agent-monitor-relay

COPY deploy/relay/requirements-relay.txt ./requirements-relay.txt
RUN pip install --no-cache-dir -r requirements-relay.txt

COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY shared/protocol ./shared/protocol
COPY platform_adapters ./platform_adapters
COPY relay ./relay

RUN chown -R root:root /opt/agent-monitor-relay \
    && chmod -R u=rwX,go=rX /opt/agent-monitor-relay

USER 10001:10001

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-B", "-c", "import json, urllib.request; r = json.loads(urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3).read()); assert r.get('status') == 'ok' and r.get('read_only') is True"]

# Single authority invariant: MUST stay single-process / workers=1.
CMD ["python", "-B", "-m", "relay", "serve", "--host", "0.0.0.0", "--port", "8765", "--db", "/var/lib/agent-monitor-relay/relay.sqlite"]
