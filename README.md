<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="#quick-start">Quick Start</a> · <a href="#architecture">Architecture</a> · <a href="#verification-scope">Verification</a> · <a href="https://github.com/Zephyrmeng/AgentMonitor/releases">Releases</a>
</p>

<p align="center">
  <img src="./assets/readme/hero-en.svg" width="100%" alt="Agent Monitor: strictly read-only Android monitor and self-hosted relay for Codex, Antigravity, and Claude Code on macOS">
</p>

# Agent Monitor

Track long-running local AI coding agents (**Codex CLI / Desktop**, **Antigravity / Swarm**, and **Claude Code**) from your Android phone — **without exposing a remote control plane**. When an agent waits for approval, hits a failure, or finishes a turn, you get sanitized run status, live activity state, and local quota windows on your overview deck, Android 17 Live Updates notifications, and Glance home-screen widgets.

---

## Real Interface Preview (Synthetic Emulator Data)

<table>
  <tr>
    <td align="center" width="25%"><img src="docs/assets/overview-light.png" width="210" alt="Agent Monitor Android overview deck and quota bars in light mode"/><br/><sub>Overview &amp; Quota (Light)</sub></td>
    <td align="center" width="25%"><img src="docs/assets/overview-dark.png" width="210" alt="Agent Monitor Android overview deck with soft-glass dark styling"/><br/><sub>Soft-Glass Overview (Dark)</sub></td>
    <td align="center" width="25%"><img src="docs/assets/attention-light.png" width="210" alt="Agent Monitor attention inbox showing approval requested, awaiting reply, and failed runs"/><br/><sub>Attention Inbox</sub></td>
    <td align="center" width="25%"><img src="docs/assets/detail-light.png" width="210" alt="Agent Monitor run detail screen with Git worktree attribution and parent-child lineage"/><br/><sub>Run Detail &amp; Lineage</sub></td>
  </tr>
</table>

---

## Why Strictly Read-Only

Agent Monitor enforces read-only isolation at the protocol, credential, relay, and OS-permission boundaries rather than relying on UI-only hiding:

| Boundary | Enforced Mechanism |
| --- | --- |
| **No remote command path** | `POST /api/v1/commands` returns `401 Unauthorized` when unauthenticated and `403 READ_ONLY_V1` for every authenticated caller (`amv_*` or `amc_*`). Local agent hooks always emit neutral `{}`. |
| **Collector vs. viewer token split** | macOS posts events with an `amc_*` collector token (`POST /api/v1/events`); Android accepts read-only viewer tokens (`amv_*` recommended; legacy unprefixed viewer tokens also supported) and both `collector.pairing` and Android `RelayConfig.parse()` reject `amc_*` / `amc1-*` prefixes. |
| **Zero-`CAMERA` QR pairing** | Pure Python stdlib prints a compact UTF-8 QR code (`agentmonitor://pair?v=1&...`) in your terminal; scan with the phone's system scanner and confirm the target domain in Settings. Source `AndroidManifest.xml` keeps **6 exact permissions** (9 merged in APK, zero `CAMERA`). |
| **Single-authority relay** | FastAPI + SQLite runs strictly at `workers=1` guarded by a canonicalized `flock` process lock. Anonymous `GET /healthz` returns minimal `{"status":"ok","read_only":true}` (or `503` if recovery is unavailable) without leaking uptime or host metadata. |
| **Multi-agent macOS telemetry** | Automatic Git linked-worktree attribution, fail-safe `lsof` stale Codex process cleanup, 8 sanitized `ActivityKind` states (`thinking` through `delegating`), and local read-only Codex 5h/7d quota & daily token summaries. |
| **Android 13+ Compose client** | Tuned for Android 17 Live Updates and HyperOS 4 soft-glass surfaces (built with the community Apache-2.0 [Miuix](https://github.com/compose-miuix-ui/miuix) library — not affiliated with or endorsed by Xiaomi), 4×3 & 4×2 Glance widgets, off-main-thread IO, and `@Immutable` list projections. |

---

## Architecture

<p align="center">
  <img src="./assets/readme/architecture-en.svg" width="100%" alt="One-way architecture diagram: macOS Collector posts redacted events with an amc_* write token to a single-authority FastAPI and SQLite relay behind TLS, which streams read-only updates with an amv_* viewer token over HTTPS and WSS to the Android 13+ client">
</p>

All telemetry flows strictly left to right: local hooks redact paths/credentials into a bounded SQLite outbox (`collector/redactor.py`, `collector/outbox.py`), `collector.sender` drains batches over HTTPS with `amc_*`, the single-authority relay negotiates optional capabilities via `X-Agent-Monitor-Features: display_titles,live_telemetry`, and Android receives snapshots plus `/ws/v1/stream` deltas with `amv_*`.

---

## Quick Start

### Path A — Try the Android App Offline in 2 Minutes (No Server Needed)

1. Download the signed Release APK from [GitHub Releases](https://github.com/Zephyrmeng/AgentMonitor/releases) (verify checksums against `SHA256SUMS.txt`) and install it on an Android 13+ phone.
2. Open **Settings → System Material & Sample Preview**, enable a built-in sample scenario, and explore the overview deck, attention inbox, run detail lineage, and notifications completely offline.

### Path B — Self-Hosted End-to-End Setup (~10 Minutes)

**Prerequisites**: A Linux host with Docker Compose and a dedicated HTTPS subdomain mounted at root `/` (e.g., `https://monitor.example.com`). Signed Release APKs enforce trusted HTTPS/WSS and reject cleartext `http://127.0.0.1`.

#### 1. Start the hardened single-authority relay (Linux server)

See [deploy/relay/README.md](deploy/relay/README.md) for full `Caddyfile.example` and `systemd` options:

```bash
git clone https://github.com/Zephyrmeng/AgentMonitor.git
cd AgentMonitor

mkdir -p deploy/relay/secrets && chmod 700 deploy/relay/secrets
printf 'amc_%s\n' "$(openssl rand -hex 24)" > deploy/relay/secrets/collector_token.secret
printf 'amv_%s\n' "$(openssl rand -hex 24)" > deploy/relay/secrets/viewer_tokens.secret
sudo chown 10001:10001 deploy/relay/secrets/*.secret && sudo chmod 0600 deploy/relay/secrets/*.secret

docker compose -f deploy/relay/docker-compose.yml up -d --build
```

Terminate TLS `:443` in front of `127.0.0.1:8765` using [deploy/relay/Caddyfile.example](deploy/relay/Caddyfile.example) or [deploy/relay/nginx-agent-monitor-relay.conf.template](deploy/relay/nginx-agent-monitor-relay.conf.template).

#### 2. Configure the shared macOS collector & pair your phone (required for all agents)

All macOS agents (including Claude Code–only setups) share one local state directory, one `mapping.json`, and one `collector.sender` loop:

```zsh
git clone https://github.com/Zephyrmeng/AgentMonitor.git
cd AgentMonitor
python3.12 -m venv .venv && .venv/bin/pip install -e ".[relay]"

STATE="$HOME/Library/Application Support/AgentMonitor-P0"
mkdir -p "$STATE/logs" && chmod 700 "$STATE" "$STATE/logs"

# Save tokens with 0600 permissions without putting secrets in shell history
read -rs "AMC?Paste collector amc_* token: " && echo
(umask 077 && printf '%s\n' "$AMC" > "$STATE/relay-write.secret"); unset AMC
read -rs "AMV?Paste viewer amv_* token: " && echo
(umask 077 && printf '%s\n' "$AMV" > "$STATE/relay-viewer-remote.secret"); unset AMV
(umask 077 && printf '{"workspaces":{},"aliases":{"project":{}},"codex_sessions":{},"max_queue_size":4096}\n' > "$STATE/mapping.json")

# Pair your phone via zero-CAMERA terminal QR code (scan with system scanner)
.venv/bin/python -m collector.pairing \
  --endpoint https://monitor.example.com \
  --token-file "$STATE/relay-viewer-remote.secret" \
  --label "My Mac"
```

Start the outbox sender (foreground smoke test first; install the LaunchAgent from [docs/manual-setup-guide.md](docs/manual-setup-guide.md) once verified), then enqueue one synthetic event from a second terminal:

```zsh
# Terminal 1: start the single outbound sender
AGENT_MONITOR_WRITE_BEARER_FILE="$STATE/relay-write.secret" \
  .venv/bin/python -IB -m collector.sender \
  --db "$STATE/outbox.sqlite" \
  --endpoint https://monitor.example.com/api/v1/events

# Terminal 2: send one synthetic smoke event, then confirm the run appears in the Android app (or authenticated /api/v1/snapshot)
cd AgentMonitor
STATE="$HOME/Library/Application Support/AgentMonitor-P0"
printf '{"hook_event_name":"SessionStart","session_id":"smoke-01","cwd":"/tmp/demo-app"}\n' | \
  .venv/bin/python -IB -m collector.hook_cli claude_code "$STATE/outbox.sqlite" "$STATE/mapping.json"
```

#### 3. Connect your local coding agents (dry-run first, one-command rollback)

- **Claude Code**: Preview changes first with `.venv/bin/python -m collector.hook_installer install --target ~/.claude/settings.json`, then re-run with `--apply` (creates a `0600` backup and supports `uninstall`).
- **Codex CLI / Desktop & Antigravity**: Follow the step-by-step templates and synthetic smoke checks in [docs/manual-setup-guide.md](docs/manual-setup-guide.md) and [collector/install_plan/INSTALL_AND_ROLLBACK.md](collector/install_plan/INSTALL_AND_ROLLBACK.md).

---

## Verification Scope

We separate verification levels explicitly rather than extrapolating across targets:

| Layer | Status | Scope & Notes |
| --- | --- | --- |
| Protocol, Relay & Collector (`v0.10.2`) | Unit + loopback HTTPS/WSS + wheel smoke verified | `568` Python `pytest` cases (cross-process `flock`, symlink lock, minimal `/healthz`, `amc_*`/`amv_*` redaction), 8-fixture `android_test_harness.py --self-check`, outside-checkout wheel `hook_cli` enqueue |
| Android JVM Tests & APK (`v0.10.2`) | Unit tests (`343/343`) + Debug/Release builds verified | `lintVitalRelease` passed; exact 6 source / 9 merged permissions (zero `CAMERA`); all `.kt <= 500` lines; zero `rememberInfiniteTransition`; R8 disabled for initial public stability |
| Android 17 ARM64 Emulator | `v0.10.1` parity & `gfxinfo` verified | Verified 8-screen light/dark visual parity, sample toggle, stop-service notification teardown, and reduced `Slow UI thread` / Java Heap |
| Physical Device (HyperOS 4) | `v0.9.6` verified | Public 5G/Wi-Fi relay, Live Updates, lock-screen card, and 4×3 / 4×2 Glance widgets verified on Xiaomi 17 Pro / HyperOS 4; Release-signed `v0.10.2` physical regression tracked separately |

---

## Documentation & Legal

- **Docs**: [Documentation Index](docs/README.md) · [V1 Event Contract](docs/event-contract.md) · [macOS Setup Guide](docs/manual-setup-guide.md) · [Relay Self-Hosting](deploy/relay/README.md) · [Android Prototype](docs/android-prototype.md)
- **Project**: [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
- **License**: Original code is licensed under the [MIT License](LICENSE). Third-party runtime, binary, and test notices (Apache-2.0, BSD-3-Clause, PSF-2.0, EPL-1.0, and MPL-2.0 notices for OkHttp's bundled Public Suffix List and Python `certifi`) are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
