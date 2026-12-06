# macOS Collector & Client Setup Guide

> [!IMPORTANT]
> **Regular macOS and Windows users should install the Agent Monitor desktop app from the [README](../README.md#download) ([简体中文](../README.zh-CN.md#下载安装)) instead.**
> This manual CLI / LaunchAgent guide is only for headless or custom developer setups. **Do NOT run this manual collector alongside `AgentMonitor.app` on the same machine** — running both simultaneously causes duplicate collectors and duplicate event delivery.

This guide covers setting up the **strictly read-only** macOS collector (shared by Claude Code, Codex, and Antigravity), terminal QR pairing (compatible with in-app offline QR scanning or system scanners), optional read-only Agent hooks, and local Android builds.

> **Security notice**: Collector hooks only observe lifecycle events and return neutral `{}`. They never approve, reject, or interrupt any running coding agent.

## 1. Python Environment Setup (macOS)

Python **3.12+** is recommended on macOS (the self-hosted relay supports Python 3.10+).

```zsh
git clone https://github.com/Zephyrmeng/AgentMonitor.git
cd AgentMonitor
python3.12 -m venv .venv
.venv/bin/pip install -e ".[relay,dev]"
```

Verify the local test suite:

```zsh
.venv/bin/pytest tests/ -q
.venv/bin/python scripts/android_test_harness.py --self-check
```

## 2. Shared macOS Collector Prerequisites (Required for All Agents)

Before enabling any agent hook (including Claude-only setups), initialize the private `0700` state directory, `0600` relay credentials, `mapping.json`, and the background sender.

### Step 2.1 — Store Private Credentials Without Shell History Leakage

Use `read -rs` so secrets are never written into your shell command history:

```zsh
STATE="$HOME/Library/Application Support/AgentMonitor-P0"
mkdir -p "$STATE/logs"
chmod 700 "$STATE" "$STATE/logs"

# Enter collector write token (amc_*) silently and write 0600 file
read -rs "AMC_TOK?Collector write token (amc_*): " && echo
(umask 077 && printf '%s\n' "$AMC_TOK" > "$STATE/relay-write.secret")
unset AMC_TOK

# Enter read-only viewer token (amv_*) silently and write 0600 file
read -rs "AMV_TOK?Read-only viewer token (amv_*): " && echo
(umask 077 && printf '%s\n' "$AMV_TOK" > "$STATE/relay-viewer-remote.secret")
unset AMV_TOK

# Configure your HTTPS relay write endpoint (root domain + /api/v1/events)
(umask 077 && printf '%s\n' 'https://monitor.example.com/api/v1/events' > "$STATE/relay-endpoint")
```

### Step 2.2 — Create Local Workspace Mapping (`mapping.json`)

Map confidential repositories to neutral public aliases if you do not want directory names sent to your relay:

```zsh
cat <<'JSON' > "$STATE/mapping.json"
{
  "workspaces": {},
  "aliases": {"project": {}},
  "codex_sessions": {},
  "max_queue_size": 4096
}
JSON
chmod 600 "$STATE/mapping.json"
```

### Step 2.3 — Verify Relay Connectivity & Start the Sender

```zsh
# Verify HTTPS/WSS, minimal anonymous /healthz, and V1 read-only enforcement
.venv/bin/python deploy/relay/verify_remote_relay.py https://monitor.example.com \
  --token-file "$STATE/relay-viewer-remote.secret"

# Start the single outbound sender (or install as a macOS LaunchAgent via Section 4)
AGENT_MONITOR_WRITE_BEARER_FILE="$STATE/relay-write.secret" \
  .venv/bin/python -IB -m collector.sender \
  --db "$STATE/outbox.sqlite" \
  --endpoint https://monitor.example.com/api/v1/events
```

### Step 2.4 — Smoke-Test End-to-End Delivery with a Synthetic Event

In a second terminal, feed one synthetic Claude Code event into `hook_cli` and verify it reaches your relay:

```zsh
printf '{"hook_event_name":"SessionStart","session_id":"smoke-01","cwd":"/tmp/demo-app"}\n' | \
  .venv/bin/python -IB -m collector.hook_cli claude_code "$STATE/outbox.sqlite" "$STATE/mapping.json"
```

## 3. Terminal Pairing QR Code (Headless Mac → Android)

> If you use the macOS / Windows desktop app instead of this headless setup, generate the remote `v=1` QR code directly inside desktop **`手机与连接` (Devices)** after saving your remote profile — no terminal command is required.

Generate a read-only `agentmonitor://pair?v=1&...` QR code directly in your terminal using your **viewer** (`amv_*`) token file (`amc_*` write tokens are rejected on both Mac and Android). Agent Monitor Android supports **on-demand offline in-app QR scanning** (CameraX + ZXing Core, Apache-2.0, zero GMS — `CAMERA` is requested only when you tap **Open Camera to Scan QR**), and still lets you scan with your phone's system scanner or paste the URI manually without granting camera permission:

```zsh
# Print masked diagnostics only (--no-qr)
.venv/bin/python -m collector.pairing \
  --endpoint https://monitor.example.com \
  --token-file "$STATE/relay-viewer-remote.secret" \
  --label "My Mac" \
  --no-qr

# Render compact UTF-8 terminal QR code
.venv/bin/python -m collector.pairing \
  --endpoint https://monitor.example.com \
  --token-file "$STATE/relay-viewer-remote.secret" \
  --label "My Mac"
```

Scan the terminal QR code inside **Agent Monitor** via **Connect Computer → Open Camera to Scan QR** (or scan with your phone's system scanner / expand the manual pairing-link fallback at the bottom of the scanner dialog to paste the URI). Always verify the target domain in the confirmation card before saving.

## 4. Register Read-Only Agent Hooks (Dry-Run & Rollback Supported)

### Claude Code (`~/.claude/settings.json`)

The declarative Claude Code installer defaults to `--dry-run`, rejects symlinks, writes a `0600` timestamped backup before applying, and preserves all unrelated user hooks:

```zsh
# 1. Preview changes (default --dry-run, writes nothing)
.venv/bin/python -m collector.hook_installer install --target "$HOME/.claude/settings.json"

# 2. Apply atomically with automatic 0600 backup
.venv/bin/python -m collector.hook_installer install --target "$HOME/.claude/settings.json" --apply

# 3. Uninstall only Agent Monitor entries
.venv/bin/python -m collector.hook_installer uninstall --target "$HOME/.claude/settings.json" --apply

# 4. Exact byte-for-byte rollback from backup
.venv/bin/python -m collector.hook_installer rollback \
  --target "$HOME/.claude/settings.json" \
  --backup "$HOME/.claude/.agentmonitor-backup-<timestamp>" \
  --apply
```

### Codex CLI / Desktop, Antigravity & macOS `LaunchAgent`

See [collector/install_plan/INSTALL_AND_ROLLBACK.md](../collector/install_plan/INSTALL_AND_ROLLBACK.md) for the staged, SHA-256 verified `stage -> install -> record-trust -> rollback` workflow and `com.agentmonitor.collector` LaunchAgent setup.

## 5. Building the Android Client from Source

Requirements:
- **JDK 21** (Temurin 21 recommended)
- Android SDK packages: `platforms;android-37.2`, `build-tools;36.0.0`, `platform-tools`

```zsh
export JAVA_HOME="/path/to/temurin-21"
export PATH="$JAVA_HOME/bin:$PATH"

# Unit tests + Debug APK (Debug allows http://127.0.0.1 for local adb reverse development)
./android/gradlew -p android :app:testDebugUnitTest --rerun :app:assembleDebug

# Release APK (HTTPS-only; supply signing env vars to produce a signed APK)
# AGENT_MONITOR_KEYSTORE_FILE=... AGENT_MONITOR_KEYSTORE_PASSWORD=... \
# AGENT_MONITOR_KEY_ALIAS=... AGENT_MONITOR_KEY_PASSWORD=... \
./android/gradlew -p android :app:assembleRelease
```

> **Debug vs Release network rules**: Release builds enforce HTTPS/WSS (`network_security_config.xml`) and reject cleartext `http://127.0.0.1`. Use a real HTTPS relay origin for Release APKs; reserve `adb reverse tcp:8765 tcp:8765` + `http://127.0.0.1:8765` for Debug builds only.
