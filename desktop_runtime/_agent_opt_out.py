"""Canonical agent opt-out sentinels and Antigravity native-plugin semantic hook cleanup."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat

from platform_adapters.atomic_fs import atomic_write

from ._agent_hooks import HookConflict, NAMES, digest, json_bytes, plain_file, read_document, read_raw_file
from ._agent_ownership import is_instance_handler
from .profiles import _json_object

AGY_PLUGIN_ID = "agent-monitor"
AGY_PLUGIN_DESCRIPTION = "Agent Monitor observation hooks for Antigravity"
_MAX_PLUGIN_FILE_BYTES = 1024 * 1024

AGENT_ALIASES: dict[str, str] = {
    "claude_code": "claude",
    "codex_cli": "codex",
    "codex_desktop": "codex",
    "cbc": "codebuddy",
    "kimi": "kimi_code",
    "qwen": "qwen_code",
    "qcode": "qwen_code",
    "qoder_cli": "qoder",
    "qoder-cn": "qoder",
    "qoder_cn": "qoder",
    "qodercn": "qoder",
    "qoderclicn": "qoder",
    "dsh": "deepseek_harness",
    "deepseek": "deepseek_harness",
    "deepseek-harness": "deepseek_harness",
}


def canonical_agent_id(source_or_agent: object) -> str | None:
    """Map any CLI/hook `--source` or agent alias to one of the 10 canonical `NAMES` keys."""
    if not isinstance(source_or_agent, str):
        return None
    raw = source_or_agent.strip().lower()
    if not raw:
        return None
    mapped = AGENT_ALIASES.get(raw, raw)
    return mapped if mapped in NAMES else None


def opt_out_sentinel_path(data_dir: Path, agent: str) -> Path:
    canonical = canonical_agent_id(agent) or agent
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", canonical)
    return Path(data_dir).resolve() / "opt-out" / f"{safe}.off"


def is_agent_opted_out(data_dir: Path, agent: str) -> bool:
    try:
        return opt_out_sentinel_path(data_dir, agent).is_file()
    except OSError:
        return False


def is_source_opted_out(data_dir: Path | None, source: object) -> bool:
    if data_dir is None:
        return False
    agent = canonical_agent_id(source)
    if agent is None:
        return False
    return is_agent_opted_out(data_dir, agent)


def set_agent_opt_out(data_dir: Path, agent: str, opted_out: bool) -> None:
    sentinel = opt_out_sentinel_path(data_dir, agent)
    try:
        if opted_out:
            sentinel.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(sentinel, (datetime.now(timezone.utc).isoformat() + "\n").encode("utf-8"))
        else:
            sentinel.unlink(missing_ok=True)
    except OSError:
        pass


def _strip_event_items(items: list, state_file: Path, expected_cmd: str) -> tuple[list, bool]:
    retained = []
    changed = False
    for item in items:
        if isinstance(item, dict) and "hooks" not in item and is_instance_handler(
            "antigravity", item, state_file, expected_cmd,
        ):
            changed = True
            continue
        handlers = item.get("hooks") if isinstance(item, dict) else None
        if isinstance(handlers, list):
            kept = [
                h for h in handlers
                if not (isinstance(h, dict) and is_instance_handler("antigravity", h, state_file, expected_cmd))
            ]
            if kept != handlers:
                changed = True
                if not kept and set(item.keys()) <= {"matcher", "hooks"}:
                    continue
                item = {**item, "hooks": kept}
        retained.append(item)
    return retained, changed


def _strip_group_handlers(group: dict, state_file: Path, expected_cmd: str) -> tuple[dict, bool]:
    updated: dict = {}
    changed = False
    for key, value in group.items():
        if key != "enabled" and isinstance(value, list):
            retained, ev_changed = _strip_event_items(value, state_file, expected_cmd)
            if ev_changed:
                changed = True
                if retained:
                    updated[key] = retained
                continue
        updated[key] = value
    return updated, changed


def strip_antigravity_instance_handlers(doc: dict, state_file: Path, expected_cmd: str = "") -> tuple[dict, bool]:
    """Surgically strip only handlers targeting `state_file` across named groups and flat legacy layouts."""
    top_stripped, changed = _strip_group_handlers(doc, state_file, expected_cmd)
    result: dict = {}
    for key, value in top_stripped.items():
        if key != "enabled" and isinstance(value, dict):
            sub_updated, sub_changed = _strip_group_handlers(value, state_file, expected_cmd)
            if sub_changed:
                changed = True
                if not (set(sub_updated.keys()) - {"enabled"}):
                    continue
                result[key] = sub_updated
                continue
        result[key] = value
    return result, changed


def doc_has_instance_antigravity_hooks(doc: object, state_file: Path, expected_cmd: str = "") -> bool:
    if not isinstance(doc, dict):
        return False
    _, changed = strip_antigravity_instance_handlers(doc, state_file, expected_cmd)
    return changed


def _raw_mentions_instance_state(raw: bytes, state_file: Path) -> bool:
    state_str = str(state_file)
    if state_str.encode("utf-8", errors="ignore") in raw or state_str.encode("utf-16-le", errors="ignore") in raw:
        return True
    escaped = re.sub(r"['‘’‚‛]", lambda m: m[0] * 2, state_str)
    return escaped.encode("utf-8", errors="ignore") in raw or escaped.encode("utf-16-le", errors="ignore") in raw


def _is_standard_plugin_manifest(raw: bytes | None) -> bool:
    if raw is None:
        return False
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return False
    return (
        isinstance(doc, dict)
        and set(doc.keys()) == {"name", "version", "description"}
        and doc.get("name") == AGY_PLUGIN_ID
        and doc.get("description") == AGY_PLUGIN_DESCRIPTION
    )


def _inspect_live_symlink_conflict(hooks_json: Path, *, owned: bool, state_file: Path, expected_cmd: str) -> None:
    try:
        resolved = hooks_json.resolve(strict=True)
    except FileNotFoundError:
        return  # Dangling symlink has no live hooks; preserve unowned anchor as in v1.3.1.
    except OSError as exc:
        if owned:
            raise HookConflict("Antigravity plugin hooks.json symlink cannot be verified safely.") from exc
        return
    try:
        st = resolved.lstat()
        if not stat.S_ISREG(st.st_mode):
            return
        if st.st_size > _MAX_PLUGIN_FILE_BYTES:
            if owned:
                raise HookConflict("Antigravity plugin hooks.json symlink target exceeds the supported size.")
            return
        raw = resolved.read_bytes()
    except OSError as exc:
        if owned:
            raise HookConflict("Could not inspect Antigravity plugin hooks.json symlink target.") from exc
        return
    try:
        doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_json_object)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        if owned or _raw_mentions_instance_state(raw, state_file):
            raise HookConflict("Antigravity plugin hooks.json symlink points to invalid JSON.") from exc
        return
    if doc_has_instance_antigravity_hooks(doc, state_file, expected_cmd):
        raise HookConflict("Antigravity plugin hooks.json is a symbolic link with active managed hooks.")


def _safe_read_plugin_manifest(plug_json: Path) -> bytes | None:
    try:
        return read_raw_file(plug_json)
    except (HookConflict, OSError):
        return None


def cleanup_antigravity_plugin_on_disable(
    hooks_json: Path,
    plug_json: Path,
    record: object,
    *,
    owned: bool,
    state_file: Path,
    expected_cmd: str,
    data_dir: Path,
    owns_plugin_file_fn,
    backup_fn,
) -> None:
    """Remove or surgically strip only THIS instance's hooks; raise HookConflict if live hooks cannot be cleared."""
    rec_dict = record if isinstance(record, dict) else {}
    if hooks_json.is_symlink():
        _inspect_live_symlink_conflict(hooks_json, owned=owned, state_file=state_file, expected_cmd=expected_cmd)
        return
    try:
        lst = os.lstat(hooks_json)
    except FileNotFoundError:
        if owned:
            plug_raw = _safe_read_plugin_manifest(plug_json)
            if owns_plugin_file_fn(plug_json, plug_raw, rec_dict):
                backup_fn(data_dir, "antigravity", plug_json, plug_raw)
                plug_json.unlink(missing_ok=True)
        return
    except OSError as exc:
        if owned:
            raise HookConflict("Could not inspect Antigravity plugin hooks.json.") from exc
        return

    if stat.S_ISDIR(lst.st_mode):
        return  # Preserve unowned directory anchor (v1.3.1 contract); no active JSON hooks exist.

    try:
        hooks_raw = read_raw_file(hooks_json)
    except (HookConflict, OSError) as exc:
        if owned:
            raise HookConflict("Antigravity plugin hooks.json cannot be safely read or removed.") from exc
        return
    if hooks_raw is None:
        return

    if owned and owns_plugin_file_fn(hooks_json, hooks_raw, rec_dict):
        plug_raw = _safe_read_plugin_manifest(plug_json)
        backup_fn(data_dir, "antigravity", hooks_json, hooks_raw)
        hooks_json.unlink(missing_ok=True)
        if owns_plugin_file_fn(plug_json, plug_raw, rec_dict):
            backup_fn(data_dir, "antigravity", plug_json, plug_raw)
            plug_json.unlink(missing_ok=True)
    else:
        try:
            doc = json.loads(hooks_raw.decode("utf-8-sig"), object_pairs_hook=_json_object)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            if owned or _raw_mentions_instance_state(hooks_raw, state_file):
                raise HookConflict("Invalid JSON in Antigravity plugin hooks.json; cannot verify hook removal.") from exc
            return
        if not isinstance(doc, dict):
            if owned:
                raise HookConflict("Antigravity plugin hooks.json is not a JSON object; cannot verify hook removal.")
            return
        remaining, changed = strip_antigravity_instance_handlers(doc, state_file, expected_cmd)
        if not changed:
            return
        if not (set(remaining.keys()) - {"enabled"}):
            plug_raw = _safe_read_plugin_manifest(plug_json)
            backup_fn(data_dir, "antigravity", hooks_json, hooks_raw)
            hooks_json.unlink(missing_ok=True)
            can_remove_plug = (
                owns_plugin_file_fn(plug_json, plug_raw, rec_dict)
                if owned
                else _is_standard_plugin_manifest(plug_raw)
            )
            if can_remove_plug and plug_raw is not None:
                backup_fn(data_dir, "antigravity", plug_json, plug_raw)
                plug_json.unlink(missing_ok=True)
        else:
            backup_fn(data_dir, "antigravity", hooks_json, hooks_raw)
            atomic_write(hooks_json, json_bytes(remaining))

    if hooks_json.exists() and not hooks_json.is_dir():
        try:
            _, post_doc = read_document(hooks_json)
        except Exception as exc:
            raise HookConflict("Could not verify Antigravity plugin hooks.json after cleanup.") from exc
        if doc_has_instance_antigravity_hooks(post_doc, state_file, expected_cmd):
            raise HookConflict("Managed Antigravity hooks remain active after cleanup.")


def discover_antigravity_native_corrupt_entry(
    home: Path | None, env: dict | None, global_hooks_path: Path, state_file: Path, expected_cmd: str,
) -> dict | None:
    cfg_root = ((env or {}).get("GEMINI_CONFIG_DIR") or "").strip()
    base = Path(cfg_root).expanduser() if cfg_root else (
        (home / ".gemini" / "config") if home is not None else global_hooks_path.parent
    )
    plug_hooks = base / "plugins" / AGY_PLUGIN_ID / "hooks.json"
    try:
        if plain_file(plug_hooks):
            _, doc = read_document(plug_hooks)
            if doc_has_instance_antigravity_hooks(doc, state_file, expected_cmd):
                return {"mode": "native_plugin", "path": str(plug_hooks), "corrupt_manifest": True}
    except Exception:
        return None
    return None
