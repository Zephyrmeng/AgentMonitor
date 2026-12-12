# Security Policy

## Security Model (Default Read-Only & Opt-In LAN Control v2)

Agent Monitor defaults to a **read-only observation model**; the V1 observation protocol and optional remote relay remain strictly read-only at all times:

1. **V1 read-only invariant & opt-in LAN Control v2 boundary**:
   - The remote relay requires authentication on `/api/v1/commands` (`401` when unauthenticated) and returns `403 READ_ONLY_V1` for every authenticated role (collector or viewer).
   - WebSocket streams (`GET /ws/v1/stream`) terminate with policy violation (`1008`) if any client attempts to send frames.
   - In the default read-only mode (and always for unsupported hosts), collector hooks return neutral observation responses (`{}`) and never approve, deny, interrupt, or mutate running coding agents.
   - Optional **LAN Control v2** (`ApprovalGate`, disabled at every desktop core startup) operates solely over direct LAN / Tailscale when explicitly enabled by the user, requires per-device `control` or `answer_only` scope authorization (never available via the remote relay), and maintains a local audit log. Disabling control or an agent, or stopping monitoring, immediately hands affected pending and unclaimed requests back to local handling; revoking or downgrading a device immediately invalidates that device's authorization and any unclaimed decision it submitted, while remaining pending requests follow any other authorized online device or the bounded 120-second reconnect-admission grace window and host lease/hook timeout lifecycle when no controllable phone remains online. Currently supported hosts: DeepSeek Harness (approve/deny/reply) and CodeBuddy CLI / Claude Code (`PermissionRequest` approve/deny).
2. **Role-separated credentials**:
   - Collector write tokens (`amc_*` recommended prefix) and viewer read-only tokens (`amv_*` recommended prefix) must be distinct.
   - Viewer tokens receive `403` on write endpoints (`/api/v1/events`, `/api/v1/heartbeat`).
   - Both `collector/pairing.py` and Android (`PairingUriParser.kt` & `RelayConfig.parse()`) reject collector write prefixes (`amc_*` / `amc1-*`) in pairing URIs and manual settings.
3. **Minimal public exposure**:
   - Anonymous `GET /healthz` checks relay readiness (returning `503` if recovery is unavailable) and otherwise returns only `{"status":"ok","read_only":true}` with `Cache-Control: no-store` and `Vary: Authorization`, without exposing `authority_id`, cursors, online status, or last heartbeat time. Detailed diagnostics require a valid Bearer token.
   - Android Release builds forbid cleartext HTTP (`network_security_config.xml`) and require trusted HTTPS/WSS origins at root path `/`.
   - Android declares optional `CAMERA` permission (`android:required="false"`), requested only on demand when the user opens the built-in CameraX/ZXing QR scanner; manual pairing link paste and deep-link import work without camera access, and manual host confirmation is always required before saving.
4. **Redaction & disclosure scope**:
   - Prompts, file contents, diff bodies, raw command arguments, common API keys/JWTs, Agent Monitor's own `amc_*`/`amv_*` tokens, and absolute paths are stripped on the collector before enqueueing.
   - **Important**: By default, the collector sends sanitized display metadata (directory/project name, task/run title, short activity summary such as file basenames or test runner names, and coarse quota/token aggregates) to the relay and stores them in the relay SQLite log. `X-Agent-Monitor-Features: display_titles` only filters read-side responses for legacy viewers. If project or repository names themselves are confidential, explicitly map those workspaces to neutral aliases in `mapping.json` (and omit explicit titles) before events leave macOS.
5. **Local credential hygiene**:
   - Collector credential readers (`collector/sender.py` and `collector/pairing.py`) and hook backup files enforce `0600` permissions, `O_NOFOLLOW`, owner checks, and bounded reads; hook updates use atomic `os.replace`.
   - Docker deployments support native `*_FILE` secrets (`/run/secrets/...`) via single-fd bounded reads so tokens never appear in `docker inspect` environment variables.
   - Android disables cloud backup (`android:allowBackup="false"`). Rotate viewer tokens individually if a device is lost or compromised.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

- Use GitHub **Security Advisories** (private vulnerability reporting) on this repository if enabled, or contact the maintainer directly before public disclosure.
- Include reproduction steps, affected component (`collector`, `relay`, `shared/protocol`, or `android`), and version/commit hash.
- Do not include real bearer tokens, private hostnames, or unredacted logs in reports.
