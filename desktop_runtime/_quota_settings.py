"""Opt-in quota settings schema, TelemetryLoop hot-reload forwarding, and Claude statusLine bridge."""
from __future__ import annotations

from dataclasses import dataclass
import inspect
import json
import os
from pathlib import Path
import re

from collector.telemetry_loop import TelemetryLoop, enqueue_passive_prefix
from collector.usage_probe_common import find_cli_binary

from ._agent_hooks import HookConflict, config_dir
from ._agent_hooks_dsh import resolve_dsh_home
from ._agent_hooks_extended import resolve_multi_env_dir
from ._claude_bridge_ops import apply_claude_statusline_bridge, is_claude_statusline_bridge_active

ONLINE_QUOTA_SOURCES = (
    "codex_cli",
    "antigravity",
    "kimi_code",
    "qoder",
    "zcode",
    "deepseek_harness",
)
KIMI_QUOTA_SECRET_SLOT = "kimi_code_quota_key"
_MAX_KIMI_KEY_LEN = 512
MIN_ONLINE_QUOTA_INTERVAL_S = 300
MAX_ONLINE_QUOTA_INTERVAL_S = 86400


@dataclass(frozen=True)
class QuotaSettings:
    online_quota_enabled: bool = False
    online_quota_sources: tuple[str, ...] = ()
    online_quota_interval_s: int = MIN_ONLINE_QUOTA_INTERVAL_S
    claude_statusline_bridge_enabled: bool = False

    def to_public_dict(self) -> dict:
        return {
            "online_quota_enabled": self.online_quota_enabled,
            "online_quota_sources": list(self.online_quota_sources),
            "online_quota_interval_s": self.online_quota_interval_s,
            "claude_statusline_bridge_enabled": self.claude_statusline_bridge_enabled,
        }


def clamp_online_quota_interval(value: object) -> int:
    if type(value) is not int:
        return MIN_ONLINE_QUOTA_INTERVAL_S
    return max(MIN_ONLINE_QUOTA_INTERVAL_S, min(MAX_ONLINE_QUOTA_INTERVAL_S, value))


def normalize_online_quota_sources(raw_sources: object, *, strict: bool = False) -> tuple[str, ...]:
    if raw_sources is None:
        return ()
    if not isinstance(raw_sources, (list, tuple)):
        if strict:
            raise ValueError("Invalid online_quota_sources list.")
        return ()
    seen: set[str] = set()
    for item in raw_sources:
        if type(item) is not str or item not in ONLINE_QUOTA_SOURCES:
            if strict:
                raise ValueError(f"Unsupported online quota source: {item!r}")
            continue
        seen.add(item)
    return tuple(src for src in ONLINE_QUOTA_SOURCES if src in seen)


def load_quota_settings(settings_dict: dict | None) -> QuotaSettings:
    """Load QuotaSettings from persisted desktop-settings.json with safe defaults for older configs."""
    data = settings_dict if isinstance(settings_dict, dict) else {}
    raw_interval = data.get("online_quota_interval_s", MIN_ONLINE_QUOTA_INTERVAL_S)
    interval = clamp_online_quota_interval(raw_interval) if type(raw_interval) is int and raw_interval > 0 else MIN_ONLINE_QUOTA_INTERVAL_S
    return QuotaSettings(
        online_quota_enabled=data.get("online_quota_enabled") is True,
        online_quota_sources=normalize_online_quota_sources(data.get("online_quota_sources"), strict=False),
        online_quota_interval_s=interval,
        claude_statusline_bridge_enabled=data.get("claude_statusline_bridge_enabled") is True,
    )


def validate_quota_settings_patch(changes: dict) -> dict:
    """Validate and normalize incoming IPC /settings fields; clamp interval >= 300s."""
    cleaned = dict(changes)
    clear_kimi = cleaned.get("clear_kimi_quota_api_key") is True
    if "kimi_quota_api_key" in cleaned:
        if clear_kimi:
            raise ValueError("Cannot save and clear kimi_quota_api_key in the same request.")
        raw_key = cleaned["kimi_quota_api_key"]
        if type(raw_key) is not str:
            raise ValueError("Invalid kimi_quota_api_key.")
        norm_key = raw_key.strip()
        if not norm_key or len(norm_key) > _MAX_KIMI_KEY_LEN or not all(33 <= ord(c) <= 126 for c in norm_key):
            raise ValueError("Invalid kimi_quota_api_key.")
        cleaned["kimi_quota_api_key"] = norm_key
    if "online_quota_sources" in cleaned:
        norm_sources = normalize_online_quota_sources(cleaned["online_quota_sources"], strict=True)
        cleaned["online_quota_sources"] = list(norm_sources)
    if "online_quota_interval_s" in cleaned:
        val = cleaned["online_quota_interval_s"]
        if type(val) is not int or val <= 0 or val > MAX_ONLINE_QUOTA_INTERVAL_S:
            raise ValueError("Invalid online_quota_interval_s.")
        cleaned["online_quota_interval_s"] = clamp_online_quota_interval(val)
    return cleaned


def load_kimi_quota_key(secret_store) -> str | None:
    if secret_store is None:
        return None
    try:
        raw = secret_store.load(KIMI_QUOTA_SECRET_SLOT)
    except Exception:
        return None
    return _valid_kimi_key(raw)


def _valid_kimi_key(raw):
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and len(stripped) <= _MAX_KIMI_KEY_LEN and all(33 <= ord(c) <= 126 for c in stripped):
            return stripped
    return None


def has_kimi_quota_key(secret_store) -> bool:
    return load_kimi_quota_key(secret_store) is not None


def save_kimi_quota_key(secret_store, api_key: str) -> None:
    norm = api_key.strip()
    if not norm or len(norm) > _MAX_KIMI_KEY_LEN or not all(33 <= ord(c) <= 126 for c in norm):
        raise ValueError("Invalid Kimi quota API key.")
    secret_store.store(KIMI_QUOTA_SECRET_SLOT, norm)


def clear_kimi_quota_key(secret_store) -> None:
    if secret_store is not None:
        secret_store.delete(KIMI_QUOTA_SECRET_SLOT)


def probe_cli_installed(name: str, *, home_dir: Path | None = None, env: dict[str, str] | None = None) -> bool:
    """Read-only boolean check for CLI binary (`agy` / `codex`) without exposing host paths."""
    path_env = env.get("PATH") if isinstance(env, dict) and "PATH" in env else None
    resolved_home = Path(home_dir).resolve() if home_dir is not None else None
    return bool(find_cli_binary(name, path_env=path_env, home=resolved_home))


def _make_dsh_passive_callbacks(sender, resolved_data_dir: Path, board_observer=None):
    manifest_path = resolved_data_dir / "managed-hooks.json"
    cache: list = [None, False]  # [(mtime_ns, size), enabled]

    def is_enabled() -> bool:
        from ._agent_opt_out import is_agent_opted_out
        if is_agent_opted_out(resolved_data_dir, "deepseek_harness"):
            return False
        try:
            st = manifest_path.stat()
        except OSError:
            cache[0], cache[1] = None, False
            return False
        sig = (st.st_mtime_ns, st.st_size)
        if sig == cache[0]:
            return bool(cache[1])
        enabled = False
        try:
            if st.st_size <= 1024 * 1024:
                doc = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                agents = doc.get("agents") if isinstance(doc, dict) else None
                rec = agents.get("deepseek_harness") if isinstance(agents, dict) else None
                enabled = isinstance(rec, dict) and rec.get("corrupt_manifest") is not True
        except Exception:
            enabled = False
        cache[0], cache[1] = sig, enabled
        return enabled

    def active_hook_sessions() -> set[str]:
        outbox = getattr(sender, "outbox", None)
        if outbox is None or not hasattr(outbox, "open_hook_sessions"):
            return set()
        try:
            rows = outbox.open_hook_sessions(sources=("deepseek_harness",))
        except Exception:
            return set()
        sids: set[str] = set()
        for info in rows.values():
            for key in ("raw_session_id", "session_id"):
                val = info.get(key)
                if isinstance(val, str) and val.strip():
                    sids.add(val.strip())
        return sids

    def on_passive_events(events: list[dict]) -> int:
        outbox = getattr(sender, "outbox", None)
        accepted = enqueue_passive_prefix(outbox, events)
        if accepted and callable(board_observer):
            try:
                board_observer(events[:accepted])
            except Exception:
                pass
        return accepted

    return is_enabled, active_hook_sessions, on_passive_events


def _expand_dsh_env_path(base: Path, raw_value: str, env: dict[str, str]) -> Path:
    value = re.sub(r"%([^%]+)%", lambda m: env.get(m[1], m[0]), raw_value)
    value = re.sub(r"\$(?:\{([^}]+)\}|([A-Za-z_]\w*))", lambda m: env.get(m[1] or m[2], m[0]), value)
    if value == "~" or value.startswith(("~/", "~\\")):
        return base / value[2:]
    cand = Path(value)
    return cand if cand.is_absolute() else (base / cand)


def _resolve_dsh_dir_unfollowed(base: Path, env: dict[str, str], config_dir=None) -> Path:
    """Locate DSH home while preserving a symlink leaf so downstream probes still reject symlinks."""
    for key in ("AGENT_MONITOR_DSH_DIR", "DSH_HOME"):
        val = (env.get(key) or "").strip()
        if val:
            raw = _expand_dsh_env_path(base, val, env)
            if raw.is_symlink():
                return raw
            return config_dir(base, val, ".dsh", env) if config_dir is not None else raw.resolve()
    raw_default = base / ".dsh"
    if raw_default.is_symlink():
        return raw_default
    return resolve_dsh_home(base, env, config_dir)


def configure_sender_telemetry(
    sender,
    data_dir: Path,
    quota: QuotaSettings | None,
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
    secret_store=None,
    board_observer=None,
    invalidate_cache: bool = False,
) -> TelemetryLoop:
    """Build or hot-update a TelemetryLoop with locked online_quota_* settings and DSH Track-A poller."""
    active_quota = quota if quota is not None else QuotaSettings()
    resolved_data_dir = Path(data_dir).resolve()
    mapping_file = resolved_data_dir / "mapping.json"
    key_provider = (lambda store=secret_store: load_kimi_quota_key(store)) if secret_store is not None else None
    dsh_enabled_cb, dsh_hooks_cb, dsh_events_cb = _make_dsh_passive_callbacks(
        sender, resolved_data_dir, board_observer=board_observer,
    )
    dsh_env = os.environ if env is None else env
    active_env = dict(dsh_env)
    base = Path(home_dir).resolve() if home_dir is not None else Path.home().resolve()
    dsh_resolved = _resolve_dsh_dir_unfollowed(base, active_env, config_dir)
    existing = getattr(sender, "telemetry", None)
    if (
        isinstance(existing, TelemetryLoop)
        and getattr(existing, "state_dir", None) == resolved_data_dir
        and getattr(existing, "dsh_dir", None) == dsh_resolved
        and getattr(existing, "usage_probe", None) is not None
        and hasattr(existing, "configure_online_quota")
    ):
        existing.online_quota.dsh_env = dsh_env
        cfg_params = inspect.signature(existing.configure_online_quota).parameters
        cfg_kw: dict = {
            "enabled": bool(active_quota.online_quota_enabled),
            "sources": tuple(active_quota.online_quota_sources),
            "interval_s": float(clamp_online_quota_interval(active_quota.online_quota_interval_s)),
        }
        if "kimi_api_key_provider" in cfg_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in cfg_params.values()
        ):
            cfg_kw["kimi_api_key_provider"] = key_provider
        elif hasattr(getattr(existing, "online_quota", None), "kimi_api_key_provider"):
            existing.online_quota.kimi_api_key_provider = key_provider
        existing.configure_online_quota(**cfg_kw)
        if hasattr(existing, "configure_dsh_passive"):
            existing.configure_dsh_passive(
                enabled=dsh_enabled_cb,
                on_passive_events=dsh_events_cb,
                active_hook_sessions=dsh_hooks_cb,
                mapping_path=mapping_file,
            )
        if invalidate_cache:
            if hasattr(existing, "online_quota") and hasattr(existing.online_quota, "invalidate"):
                existing.online_quota.invalidate()
            elif hasattr(existing, "invalidate_usage_cache"):
                existing.invalidate_usage_cache()
        return existing

    kwargs: dict = {
        "enable_default_probes": True,
        "state_dir": resolved_data_dir,
        "clock": getattr(sender, "clock", None),
    }
    if kwargs["clock"] is None:
        kwargs.pop("clock")
    accepted = inspect.signature(TelemetryLoop.__init__).parameters
    takes_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in accepted.values())
    if existing is not None:
        kwargs["usage_interval"] = existing.usage_interval
        kwargs["liveness_interval"] = existing.liveness_interval
        kwargs["stale_grace_seconds"] = existing.stale_grace_seconds
        if existing.codex_dir is not None:
            kwargs["codex_dir"] = existing.codex_dir
    if home_dir is not None:
        qoder_primary = (base / ".qoder-cn") if (base / ".qoder-cn").is_dir() and not (base / ".qoder").is_dir() else (base / ".qoder")
        workbuddy_dir = (
            resolve_multi_env_dir(base, active_env, ("WORKBUDDY_CONFIG_DIR",), ".workbuddy", config_dir)
            if env is not None else base / ".workbuddy"
        )
        codebuddy_dir = (
            resolve_multi_env_dir(base, active_env, ("CODEBUDDY_CONFIG_DIR",), ".codebuddy", config_dir)
            if env is not None else base / ".codebuddy"
        )
        dir_kwargs = {
            "codex_dir": kwargs.get("codex_dir") or (base / ".codex"),
            "antigravity_dir": base / ".gemini/antigravity",
            "claude_dir": base / ".claude",
            "kimi_dir": base / ".kimi-code",
            "workbuddy_dir": workbuddy_dir,
            "codebuddy_dir": codebuddy_dir,
            "zcode_dir": base / ".zcode",
            "qwen_dir": base / ".qwen",
            "qoder_dir": qoder_primary,
            "qoder_dirs": (base / ".qoder", base / ".qoder-cn"),
            "dsh_dir": dsh_resolved,
        }
    else:
        dir_kwargs = {"dsh_dir": dsh_resolved}
    for key, val in dir_kwargs.items():
        if takes_var_kw or key in accepted:
            kwargs[key] = val

    online_kwargs = {
        "online_quota_enabled": bool(active_quota.online_quota_enabled),
        "online_quota_sources": tuple(active_quota.online_quota_sources),
        "online_quota_interval_s": float(clamp_online_quota_interval(active_quota.online_quota_interval_s)),
        "dsh_passive_enabled": dsh_enabled_cb,
        "on_passive_events": dsh_events_cb,
        "active_hook_sessions": dsh_hooks_cb,
        "mapping_path": mapping_file,
    }
    if key_provider is not None:
        online_kwargs["kimi_api_key_provider"] = key_provider
    for key, val in online_kwargs.items():
        if takes_var_kw or key in accepted:
            kwargs[key] = val

    loop = TelemetryLoop(**kwargs)
    if hasattr(loop, "online_quota"):
        loop.online_quota.dsh_env = dsh_env
    if key_provider is not None and hasattr(getattr(loop, "online_quota", None), "kimi_api_key_provider"):
        loop.online_quota.kimi_api_key_provider = key_provider
    for key, val in online_kwargs.items():
        if key != "kimi_api_key_provider" and not hasattr(loop, key):
            setattr(loop, key, val)
    sender.telemetry = loop
    return loop


def build_public_quota_settings(core) -> dict:
    store = core.secret_store
    if hasattr(store, "load_with_storage_kind"):
        try:
            value, storage_kind = store.load_with_storage_kind(KIMI_QUOTA_SECRET_SLOT)
        except (OSError, RuntimeError, ValueError):
            value, storage_kind = None, "unavailable"
        has_key = _valid_kimi_key(value) is not None
    else:
        has_key = has_kimi_quota_key(store)
        storage_kind = "unknown" if has_key else "none"
    return {
        **load_quota_settings(core.settings).to_public_dict(),
        "agy_cli_installed": probe_cli_installed("agy", home_dir=core.home, env=core.env),
        "codex_cli_installed": probe_cli_installed("codex", home_dir=core.home, env=core.env),
        "has_kimi_quota_key": has_key,
        "kimi_key_storage": storage_kind,
    }


def disable_core_claude_bridge(core) -> bool:
    clear_kimi_quota_key(core.secret_store)
    removed = apply_claude_statusline_bridge(
        data_dir=core.data_dir,
        claude_settings_path=core.agents.paths["claude"],
        claude_installed=core.agents._installed("claude"),
        enabled=False,
    )
    if core.settings.get("claude_statusline_bridge_enabled"):
        core._save_settings(claude_statusline_bridge_enabled=False)
    return removed


async def update_core_settings(core, changes: dict, ipc_error_cls) -> dict:
    changed = validate_quota_settings_patch(changes)
    new_kimi_key = changed.pop("kimi_quota_api_key", None)
    clear_kimi = changed.pop("clear_kimi_quota_api_key", False) is True
    startup = changed.pop("autostart", None)
    bridge = changed.get("claude_statusline_bridge_enabled")
    previous_startup = core.autostart.is_enabled()
    bridge_mutated = False
    if startup is not None and startup != previous_startup:
        core._set_autostart(startup)
    if bridge is not None:
        try:
            bridge_mutated = apply_claude_statusline_bridge(
                data_dir=core.data_dir,
                claude_settings_path=core.agents.paths["claude"],
                claude_installed=core.agents._installed("claude"),
                enabled=bridge,
            )
        except FileNotFoundError:
            if startup is not None and startup != previous_startup:
                core._set_autostart(previous_startup)
            raise ipc_error_cls(
                409, "claude_not_installed", "Claude Code is not installed.",
                "Install Claude Code before enabling the statusLine quota bridge.", False,
            ) from None
        except (HookConflict, OSError, ValueError):
            if startup is not None and startup != previous_startup:
                core._set_autostart(previous_startup)
            raise ipc_error_cls(
                409, "claude_statusline_conflict", "Could not update Claude Code settings.json.",
                "Verify ~/.claude/settings.json is valid JSON and writable.", True,
            ) from None
    try:
        if new_kimi_key is not None:
            save_kimi_quota_key(core.secret_store, new_kimi_key)
        elif clear_kimi:
            clear_kimi_quota_key(core.secret_store)
        if "display_name" in changed and changed["display_name"] != core.display_name:
            await core._change_lan(host=core.lan.host, alias=changed["display_name"], **changed)
        elif changed:
            core._save_settings(**changed)
        core.controller.apply_quota_settings(
            load_quota_settings(core.settings),
            invalidate_cache=bool(new_kimi_key is not None or clear_kimi),
        )
    except Exception:
        if bridge_mutated:
            try:
                apply_claude_statusline_bridge(
                    data_dir=core.data_dir,
                    claude_settings_path=core.agents.paths["claude"],
                    claude_installed=core.agents._installed("claude"),
                    enabled=not bridge,
                )
            except Exception:
                pass
        if startup is not None and startup != previous_startup:
            core._set_autostart(previous_startup)
        raise
    return core.public_settings()
