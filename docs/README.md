# Agent Monitor Documentation Index

> Single-source documentation map for the public Agent Monitor repository.

| Document | Scope |
| --- | --- |
| [README.md](../README.md) · [README.zh-CN.md](../README.zh-CN.md) | User-first overview, LAN 3-step quick start, download status, support matrix & FAQ (EN / 中文) |
| [AGENTS.md](../AGENTS.md) | Core read-only invariants, verification commands, and contributor/agent rules |
| [desktop-lan/plan.md](desktop-lan/plan.md) | `v0.11.0` desktop client, LAN TLS/mDNS, Pairing v2, and migration architecture plan |
| [desktop-lan/support-matrix.md](desktop-lan/support-matrix.md) | Supported OS/architectures, local coding agents, permission invariants, and migration rules |
| [desktop-lan/verification.md](desktop-lan/verification.md) | Strict evidence-level acceptance ledger (`A01`–`R02`) and external blocker tracker |
| [desktop-lan/progress.md](desktop-lan/progress.md) | Execution progress, dual-model verification receipts, and frozen GUI↔Core IPC contract |
| [event-contract.md](event-contract.md) | V1 read-only wire schema, single-authority reducer, pagination, `/healthz` tiers, and `X-Agent-Monitor-Features` negotiation |
| [v140-relay-retention-spec.md](v140-relay-retention-spec.md) | L3 architecture spec for `v1.4.0` relay event retention, projection checkpoints, run tombstones, and `cursor_pruned` compatibility |
| [v140-todo.md](v140-todo.md) | `v1.4.0` backlog tracker (F05 L3 retention, optional F02 Phase B `liveness_state`, and Windows/endurance physical verification) |
| [android-prototype.md](android-prototype.md) | Android 13+ client architecture, build/test matrix, and verification scope |
| [android-first-scroll-jank-diagnosis.md](android-first-scroll-jank-diagnosis.md) | Dual-model root-cause diagnosis and fix plan for Android cold-start first-scroll jank |
| [ui-soft-glass-spec.md](ui-soft-glass-spec.md) | HyperOS 4 soft-glass rendering (community Miuix), 4×3 & 4×2 Glance widgets, and Live Updates spec |
| [manual-setup-guide.md](manual-setup-guide.md) | macOS collector setup, offline QR pairing, Claude/Codex/Antigravity hooks, and rollback |
| [remote-relay-runbook.md](remote-relay-runbook.md) | Step-by-step remote self-hosted relay runbook with expected outputs & troubleshooting (Human & Agent friendly, 中文) |
| [deploy/relay/README.md](../deploy/relay/README.md) | Self-hosting the V1 relay with Docker Compose (Caddy/Nginx) or Linux systemd + Nginx |
| [SECURITY.md](../SECURITY.md) | Threat model, redaction scope, credential hygiene, and vulnerability reporting |
| [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) | Open-source licenses and binary distribution notices (MIT / Apache-2.0 / BSD-3-Clause / MPL-2.0) |
