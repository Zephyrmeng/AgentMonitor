# Agent Monitor V1 Relay — Self-Hosting Guide

This directory provides two production-hardened deployment paths for the **strictly read-only, single-authority (`workers=1`)** V1 relay:

1. **Docker Compose + Caddy / Nginx** (recommended fastest path)
2. **Linux `systemd` + Nginx** (bare-metal / VM path)

> Need a full step-by-step operational runbook covering DNS pre-checks, exact expected outputs, desktop/Android setup, 5G verification, credential rotation, and troubleshooting (structured for both humans and AI agents)? See [docs/remote-relay-runbook.md](../../docs/remote-relay-runbook.md).

---

## 1. Deployment Invariants

1. **Dedicated root-path HTTPS subdomain (`/`)**: e.g. `https://monitor.example.com`. The Android Release client requires trusted HTTPS/WSS at root `/` and disables redirects (do not mount under a subpath or add HTTPS 301/302 redirects).
2. **Loopback-only relay port**: Bind the relay to `127.0.0.1:8765` and expose only port `443` publicly via Nginx or Caddy.
3. **Single process, single authority**: Always keep `workers=1` and never attach two relay containers/processes to the same SQLite database (`relay/store.py` enforces an exclusive `flock` on `<db>.lock` so a second instance fails fast).
4. **Role-separated high-entropy tokens**: Generate distinct collector (`amc_*`) and viewer (`amv_*`) tokens. Never reuse local dev tokens or commit secrets to Git.
5. **Minimal anonymous `/healthz`**: Unauthenticated `GET /healthz` returns only `{"status":"ok","read_only":true}` (never exposing `authority_id`, online status, or heartbeat timestamps). Authenticated requests with `Authorization: Bearer <token>` return full authority diagnostics.

---

## 2. Option A: Docker Compose (Recommended)

### Step 1 — Generate Private Secret Files (No Tokens in `docker inspect`)

```bash
mkdir -p deploy/relay/secrets && chmod 700 deploy/relay/secrets
printf 'amc_%s\n' "$(openssl rand -hex 24)" > deploy/relay/secrets/collector_token.secret
printf 'amv_%s\n' "$(openssl rand -hex 24)" > deploy/relay/secrets/viewer_tokens.secret

# Ensure container UID 10001 can read the secret files on Linux hosts:
sudo chown 10001:10001 deploy/relay/secrets/*.secret
sudo chmod 0600 deploy/relay/secrets/*.secret
```

Multiple read-only viewer tokens (e.g., one per phone) can be placed on separate lines or comma-separated in `viewer_tokens.secret` for independent revocation.

### Step 2 — Start the Hardened Single-Authority Container

```bash
docker compose -f deploy/relay/docker-compose.yml up -d --build
docker compose -f deploy/relay/docker-compose.yml ps
```

The Compose configuration runs as non-root UID `10001`, mounts the root filesystem read-only, drops all Linux capabilities, reads credentials from `/run/secrets/*` via `*_FILE`, persists SQLite in the named volume `relay_data`, and binds only `127.0.0.1:8765`.

### Step 3 — Terminate HTTPS/WSS with Caddy or Nginx

- **Caddy** (automatic Let's Encrypt TLS): adapt [Caddyfile.example](Caddyfile.example) with your domain.
- **Nginx**: adapt [nginx-agent-monitor-relay.conf.template](nginx-agent-monitor-relay.conf.template).

---

## 3. Option B: Linux `systemd` + Nginx

1. Create a dedicated system user and directories:
   ```bash
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin agentmonitor
   sudo install -d -o root -g agentmonitor -m 0750 /etc/agent-monitor-relay
   sudo install -d -o agentmonitor -g agentmonitor -m 0700 /var/lib/agent-monitor-relay
   sudo install -d -o root -g root -m 0755 /opt/agent-monitor-relay
   ```
2. Copy `relay/`, `shared/`, `platform_adapters/`, and `deploy/relay/requirements-relay.txt` to `/opt/agent-monitor-relay/`, then create a venv (Python >= 3.10, recommended 3.12):
   ```bash
   sudo python3 -m venv /opt/agent-monitor-relay/.venv
   sudo /opt/agent-monitor-relay/.venv/bin/pip install --upgrade pip
   sudo /opt/agent-monitor-relay/.venv/bin/pip install -r /opt/agent-monitor-relay/requirements-relay.txt
   ```
3. Generate role-separated tokens in `/etc/agent-monitor-relay/relay.env` (`0640`):
   ```bash
   sudo sh -c 'umask 027; printf "AGENT_MONITOR_COLLECTOR_TOKEN=amc_%s\nAGENT_MONITOR_VIEWER_TOKENS=amv_%s\n" \
     "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" > /etc/agent-monitor-relay/relay.env'
   sudo chown root:agentmonitor /etc/agent-monitor-relay/relay.env
   sudo chmod 0640 /etc/agent-monitor-relay/relay.env
   ```
4. Install and start `systemd`:
   ```bash
   sudo cp deploy/relay/agent-monitor-relay.service.template /etc/systemd/system/agent-monitor-relay.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now agent-monitor-relay.service
   sudo systemctl status agent-monitor-relay.service --no-pager
   ```
5. Configure Nginx from [nginx-agent-monitor-relay.conf.template](nginx-agent-monitor-relay.conf.template) (for Nginx >= 1.25.1, split `listen 443 ssl;` + `http2 on;`; never log `$http_authorization`).

---

## 4. End-to-End Verification

Save your viewer token (`amv_*`) into a local `0600` file and run:

```zsh
.venv/bin/python deploy/relay/verify_remote_relay.py https://monitor.example.com \
  --token-file "$HOME/Library/Application Support/AgentMonitor-P0/relay-viewer-remote.secret"
```

Pass criteria: JSON output contains `"wss_verified": true` and `"read_only_verified": true` (verifies minimal anonymous `/healthz`, authenticated `/healthz`, `401` unauthenticated snapshot, `200` snapshot with `Vary: X-Agent-Monitor-Features`, `403 READ_ONLY_V1` on `/api/v1/commands`, `403` viewer write block, and WSS initial `snapshot` frame).
