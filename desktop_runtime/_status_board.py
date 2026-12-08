"""Zero-overhead read-only status board projection from in-memory reducer and quota caches."""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading

from collector.redactor import sanitize_display_text
from collector.usage_online_cache import load_online_quota_cache, resolve_online_quota_cache_path
from collector.usage_online_probes import merge_local_and_online_usage
from platform_adapters import network
from shared.protocol.reducer import Reducer

from ._core_remote import remote_origin

ALL_QUOTA_BRANDS: tuple[tuple[str, str, str], ...] = (
    ("antigravity", "antigravity", "Antigravity"),
    ("codex", "codex_cli", "Codex"),
    ("claude", "claude_code", "Claude Code"),
    ("workbuddy", "workbuddy", "WorkBuddy"),
    ("codebuddy", "codebuddy", "CodeBuddy CLI"),
    ("kimi_code", "kimi_code", "Kimi Code"),
    ("zcode", "zcode", "ZCode"),
    ("qwen_code", "qwen_code", "Qwen Code"),
    ("qoder", "qoder", "Qoder"),
    ("deepseek_harness", "deepseek_harness", "DeepSeek"),
)
_SOURCE_LABELS = {
    "antigravity": "Antigravity", "codex": "Codex", "codex_cli": "Codex CLI",
    "codex_desktop": "Codex Desktop", "claude": "Claude Code", "claude_code": "Claude Code",
    "workbuddy": "WorkBuddy", "codebuddy": "CodeBuddy CLI", "kimi_code": "Kimi Code", "zcode": "ZCode",
    "qwen_code": "Qwen Code", "qoder": "Qoder", "deepseek_harness": "DeepSeek Harness",
}
_STATE_LABELS = {
    "approval_requested": "待审批", "awaiting_reply": "待答复",
    "failed": "失败", "running": "运行中", "idle": "空闲",
    "turn_ended": "本轮已结束", "completed": "运行结束", "cancelled": "运行已取消",
}
_ATTN_RANK = {"approval_requested": 0, "awaiting_reply": 1, "failed": 2}
_CYCLE_LABELS = {"daily": "日度", "weekly": "7d", "monthly": "月度", "custom": "周期"}
_STATE_BADGES = {"stale": "缓存", "auth_expired": "登录过期", "probe_error": "查询失败"}
_ACTIVITY_ZH = {
    "thinking": "正在思考规划", "reading": "正在读取文件", "searching": "正在检索代码",
    "editing": "正在编辑代码", "executing": "正在执行命令", "testing": "正在运行测试",
    "browsing": "正在浏览页面", "delegating": "正在派发子任务",
}
_FAILURE_ZH = {
    "tool_error": "工具执行出错", "rate_limited": "触发接口限流", "quota_exceeded": "额度或余额不足",
    "max_turns": "达到轮次上限", "api_error": "上游接口异常", "context_overflow": "上下文超出上限",
    "interrupted": "执行已中断", "unknown": "运行发生异常",
}
FAILED_RETENTION_SECONDS = 86400


def _parse_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _is_active_failed_run(run: dict, now_utc: datetime, dismissed: dict[str, str]) -> bool:
    obs_raw = str(run.get("state_observed_at") or "").strip()
    obs_dt = _parse_utc(obs_raw)
    if obs_dt is not None and (now_utc - obs_dt).total_seconds() > FAILED_RETENTION_SECONDS:
        return False
    rid = str(run.get("run_id") or "")
    wm_raw = dismissed.get(rid)
    if isinstance(wm_raw, str) and wm_raw:
        wm_dt = _parse_utc(wm_raw)
        if obs_dt is not None and wm_dt is not None:
            return obs_dt > wm_dt
        if wm_raw >= obs_raw:
            return False
    return True


def _fmt_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def _clean_text(value: object, max_len: int = 80) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    return sanitize_display_text(value.strip(), max_len=max_len) or ""


def _humanize_project(project_id: object, project_map: dict[str, str], run_proj_name: object) -> str:
    direct = _clean_text(run_proj_name, 48)
    if direct:
        return direct
    pid = str(project_id or "").strip()
    if not pid or pid == "project-unmapped":
        return ""
    if pid in project_map and project_map[pid]:
        return project_map[pid]
    stripped = pid.removeprefix("proj-").removeprefix("project-")
    if len(stripped) >= 24 and all(c in "0123456789abcdef-" for c in stripped.lower()):
        return ""
    return _clean_text(stripped, 48)


def _run_title(run: dict, task_titles: dict[tuple[str, str], str], agent_name: str) -> str:
    for candidate in (
        run.get("run_title"),
        run.get("task_title"),
        task_titles.get((str(run.get("project_id") or ""), str(run.get("task_id") or ""))),
        run.get("activity_detail"),
    ):
        cleaned = _clean_text(candidate, 72)
        if cleaned:
            return cleaned
    return f"{agent_name} 会话"


def _run_summary(run: dict, work_state: str) -> str:
    act_raw = str(run.get("activity") or "").strip()
    act_zh = _ACTIVITY_ZH.get(act_raw, _clean_text(act_raw, 32))
    detail = _clean_text(run.get("activity_detail"), 80)
    if work_state == "failed":
        reason_raw = str(run.get("failure_reason") or "").strip()
        reason_zh = _FAILURE_ZH.get(reason_raw, _clean_text(reason_raw, 48))
        tool_err = run.get("last_tool_error")
        tool_msg = _clean_text(tool_err.get("message") if isinstance(tool_err, dict) else None, 72)
        extra = detail or tool_msg
        if reason_zh and extra and reason_zh not in extra:
            return f"{reason_zh} · {extra}"[:96]
        return reason_zh or extra or "执行过程中发生异常"
    if act_zh and detail and act_zh not in detail:
        return f"{act_zh} · {detail}"[:96]
    if detail or act_zh:
        return detail or act_zh
    if work_state == "approval_requested":
        return "等待在对应 Agent 终端或桌面应用中确认审批"
    if work_state == "awaiting_reply":
        return "等待补充答复或下一步指令"
    return "正在执行任务"


class BoardMirror:
    """Lightweight in-memory mirror so LAN, stopped-LAN, and Remote modes all project at O(1) cost."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._reducer = Reducer()
        self._dirty = False
        self._snapshot: dict | None = None
        self._disk_sig: tuple[int, int] | None = None
        self._disk_snapshot: dict | None = None
        self._quota_file_sig: tuple[int, int] | None = None
        self._quota_file_cache: dict[str, dict] = {}
        self._iface_cache: tuple[str, str] = ("", "")

    def observe_batch(self, batch: object) -> None:
        if not isinstance(batch, (list, tuple)):
            return
        with self._lock:
            for event in batch:
                if isinstance(event, dict):
                    try:
                        self._reducer.apply_event(event)
                        self._dirty = True
                    except Exception:
                        continue

    def resolve_snapshot(self, core) -> dict | None:
        mode = getattr(getattr(core, "selected", None), "mode", "lan")
        lan_app = getattr(getattr(core, "lan", None), "app", None)
        live_relay = getattr(getattr(lan_app, "state", None), "relay", None)
        live_snap = getattr(live_relay, "_snapshot", None) if live_relay is not None else None
        with self._lock:
            if self._dirty or (self._snapshot is None and (self._reducer._runs or self._reducer._usage_summary)):
                try:
                    self._snapshot = self._reducer.build_snapshot(datetime.now(timezone.utc))
                    self._dirty = False
                except Exception:
                    pass
            mem_snap = self._snapshot
            if isinstance(mem_snap, dict) and (
                mode == "remote" or not isinstance(live_snap, dict)
                or mem_snap.get("cursor_seq", 0) >= live_snap.get("cursor_seq", 0)
            ):
                return mem_snap
            if isinstance(live_snap, dict):
                return live_snap
            return self._load_readonly_relay_snapshot(getattr(core, "relay_path", None))

    def _load_readonly_relay_snapshot(self, relay_path: Path | None) -> dict | None:
        if relay_path is None or not Path(relay_path).is_file():
            return None
        try:
            st = Path(relay_path).stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return self._disk_snapshot
        if sig == self._disk_sig:
            return self._disk_snapshot
        self._disk_sig = sig
        reducer = Reducer()
        try:
            uri = Path(relay_path).as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
                rows = db.execute("SELECT event_json FROM events ORDER BY cursor_seq ASC").fetchall()
            for (raw_json,) in rows:
                ev = json.loads(raw_json)
                if isinstance(ev, dict):
                    reducer.apply_event(ev, is_replay=True)
            self._disk_snapshot = reducer.build_snapshot(datetime.now(timezone.utc)) if rows else None
        except Exception:
            pass
        return self._disk_snapshot

    def resolve_usage_summary(self, core, snapshot: dict | None) -> dict | None:
        snap_usage = snapshot.get("usage_summary") if isinstance(snapshot, dict) else None
        sender_wrap = getattr(getattr(core, "controller", None), "_sender", None)
        telemetry = getattr(getattr(sender_wrap, "sender", None), "telemetry", None)
        mem_usage = None
        if telemetry is not None:
            raw_local = getattr(telemetry, "_cached_usage", None)
            local_copy = deepcopy(raw_local) if isinstance(raw_local, dict) else None
            oq = getattr(telemetry, "online_quota", None)
            overlays: dict[str, dict] = {}
            if oq is not None and getattr(oq, "enabled", False) and getattr(oq, "sources", ()):
                cond = getattr(oq, "_cond", None)
                if cond is not None:
                    with cond:
                        overlays = {
                            s: deepcopy(v)
                            for s in oq.sources
                            if isinstance((v := oq._cached_overlays.get(s) or oq._persisted_quotas.get(s)), dict)
                        }
            if local_copy is not None or overlays:
                mem_usage = (
                    merge_local_and_online_usage(local_copy, overlays)
                    if overlays
                    else local_copy
                )
        chosen = mem_usage or snap_usage
        if isinstance(chosen, dict):
            return chosen
        return self._load_cached_quota_overlay_only(getattr(core, "data_dir", None))

    def _load_cached_quota_overlay_only(self, data_dir: Path | None) -> dict | None:
        if data_dir is None:
            return None
        cache_path, _ = resolve_online_quota_cache_path(data_dir)
        if cache_path is None or not cache_path.is_file():
            return None
        with self._lock:
            try:
                st = cache_path.stat()
                sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                sig = None
            if sig is not None and sig != self._quota_file_sig:
                self._quota_file_sig = sig
                self._quota_file_cache = load_online_quota_cache(cache_path)
            cached = deepcopy(self._quota_file_cache)
        return merge_local_and_online_usage(None, cached) if cached else None

    def resolve_listen_endpoint(self, core) -> str:
        selected = getattr(core, "selected", None)
        if selected is None:
            return ""
        if selected.mode == "remote":
            try:
                return remote_origin(selected.endpoint) if selected.endpoint else ""
            except Exception:
                return str(selected.endpoint or "")
        if not getattr(core, "lan_running", False):
            return ""
        host = getattr(core.lan, "bound_host", None) or ""
        port = getattr(core.lan, "port", None)
        if not host or not port:
            return ""
        iface_name = self._match_interface_name(host)
        host_port = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        return f"{iface_name} · {host_port}" if iface_name else host_port

    def _match_interface_name(self, bound_host: str) -> str:
        with self._lock:
            if self._iface_cache[0] == bound_host:
                return self._iface_cache[1]
        clean_ip = bound_host.split("%")[0]
        matched = ""
        try:
            for item in network.list_lan_interfaces(include_virtual=True):
                if item.bind_host == bound_host or item.address == clean_ip:
                    matched = item.name
                    break
        except Exception:
            matched = ""
        with self._lock:
            self._iface_cache = (bound_host, matched)
        return matched


def _extract_source_entry(sources_obj: object, brand_id: str, proto_key: str) -> dict:
    if isinstance(sources_obj, dict):
        cand = sources_obj.get(proto_key) or sources_obj.get(brand_id)
        return cand if isinstance(cand, dict) else {}
    if isinstance(sources_obj, list):
        for item in sources_obj:
            if isinstance(item, dict) and item.get("source") in (proto_key, brand_id):
                return item
    return {}


def project_quota_items(usage_summary: dict | None) -> list[dict]:
    sources_raw = usage_summary.get("sources") if isinstance(usage_summary, dict) else None
    ranked: list[tuple[tuple, dict]] = []
    for order_idx, (brand_id, proto_key, short_name) in enumerate(ALL_QUOTA_BRANDS):
        entry = _extract_source_entry(sources_raw, brand_id, proto_key)
        quota_state = str(entry.get("quota_state") or "fresh")
        state_badge = _STATE_BADGES.get(quota_state, "")
        pools: list[tuple[str, float]] = []
        buckets = entry.get("buckets")
        if isinstance(buckets, list) and buckets:
            for b in buckets:
                used_val = b.get("used_pct") if isinstance(b, dict) else None
                if isinstance(used_val, (int, float)) and not isinstance(used_val, bool):
                    rem = round(max(0.0, min(100.0, 100.0 - float(used_val))), 1)
                    lbl = _clean_text(b.get("bucket_label") or b.get("bucket_id"), 24)
                    pools.append((lbl, rem))
        else:
            for key, lbl in (
                ("window_5h_used_pct", "5h"),
                ("window_7d_used_pct", "7d"),
                ("cycle_used_pct", _CYCLE_LABELS.get(str(entry.get("cycle_window_kind") or ""), "周期")),
            ):
                val = entry.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    pools.append((lbl, round(max(0.0, min(100.0, 100.0 - float(val))), 1)))
            cred_rem, cred_tot = entry.get("credits_remaining"), entry.get("credits_total")
            if (
                not pools
                and isinstance(cred_rem, (int, float)) and not isinstance(cred_rem, bool)
                and isinstance(cred_tot, (int, float)) and not isinstance(cred_tot, bool)
                and float(cred_tot) > 0
            ):
                pools.append(("额度", round(max(0.0, min(100.0, float(cred_rem) / float(cred_tot) * 100.0)), 1)))

        min_pool_label = ""
        min_remaining_pct: float | None = None
        if pools:
            min_pool_label, min_remaining_pct = min(pools, key=lambda pair: pair[1])

        today_tokens = entry.get("today_total_tokens")
        today_int = today_tokens if isinstance(today_tokens, int) and not isinstance(today_tokens, bool) else 0
        cred_rem = entry.get("credits_remaining")
        has_balance = isinstance(cred_rem, (int, float)) and not isinstance(cred_rem, bool)

        if min_remaining_pct is not None:
            pct_num = int(round(min_remaining_pct))
            display_value = f"{min_pool_label} 剩 {pct_num}%" if min_pool_label else f"剩 {pct_num}%"
        elif has_balance:
            unit = str(entry.get("credits_unit") or "").strip()
            sym = {"CNY": "¥", "RMB": "¥", "USD": "$"}.get(unit.upper(), "")
            val_txt = f"{cred_rem:.2f}" if isinstance(cred_rem, float) else str(cred_rem)
            display_value = f"余额 {sym}{val_txt}" if sym else f"余额 {val_txt} {unit}".strip()
        elif today_int > 0:
            display_value = f"今日 {_fmt_tokens(today_int)}"
        elif state_badge:
            display_value = state_badge
        else:
            display_value = "暂无记录"

        is_alert = (
            (min_remaining_pct is not None and min_remaining_pct <= 20.0)
            or quota_state in ("auth_expired", "probe_error")
        )
        if min_remaining_pct is not None:
            tier, metric_sort = 0, min_remaining_pct
        elif has_balance or state_badge:
            tier, metric_sort = 1, 0.0
        elif today_int > 0:
            tier, metric_sort = 2, float(-today_int)
        else:
            tier, metric_sort = 3, 0.0

        item = {
            "brand_id": brand_id,
            "source": proto_key,
            "label": short_name,
            "min_remaining_pct": min_remaining_pct,
            "min_pool_label": min_pool_label,
            "display_value": display_value,
            "quota_state": quota_state,
            "state_badge": state_badge,
            "today_total_tokens": today_int,
            "is_low": bool(min_remaining_pct is not None and min_remaining_pct <= 20.0),
            "is_alert": is_alert,
        }
        ranked.append(((0 if is_alert else 1, tier, metric_sort, order_idx), item))

    ranked.sort(key=lambda pair: pair[0])
    return [item for _, item in ranked]


def build_board_summary(core, mirror: BoardMirror, *, now: datetime | None = None) -> dict:
    now_utc = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    settings = getattr(core, "settings", None)
    raw_dismissed = settings.get("dismissed_failed_runs") if isinstance(settings, dict) else None
    dismissed = {
        str(key): value for key, value in raw_dismissed.items()
        if isinstance(key, str) and isinstance(value, str)
    } if isinstance(raw_dismissed, dict) else {}
    snapshot = mirror.resolve_snapshot(core)

    usage = mirror.resolve_usage_summary(core, snapshot)
    listen_endpoint = mirror.resolve_listen_endpoint(core)

    runs = snapshot.get("runs", []) if isinstance(snapshot, dict) else []
    projects = snapshot.get("projects", []) if isinstance(snapshot, dict) else []
    project_map: dict[str, str] = {}
    task_titles: dict[tuple[str, str], str] = {}
    for proj in projects:
        if not isinstance(proj, dict):
            continue
        pid = str(proj.get("project_id") or "")
        if pid and proj.get("project_name"):
            project_map[pid] = _clean_text(proj.get("project_name"), 48)
        for t in proj.get("tasks") or []:
            if isinstance(t, dict) and t.get("task_id") and t.get("task_title"):
                task_titles[(pid, str(t["task_id"]))] = _clean_text(t["task_title"], 72)

    pending_runs = [r for r in runs if isinstance(r, dict) and r.get("work_state") in ("approval_requested", "awaiting_reply")]
    failed_runs = [
        r for r in runs
        if isinstance(r, dict) and r.get("work_state") == "failed"
        and _is_active_failed_run(r, now_utc, dismissed)
    ]
    running_runs = [r for r in runs if isinstance(r, dict) and r.get("work_state") == "running"]

    ordered_pending = sorted(
        pending_runs,
        key=lambda r: (_ATTN_RANK.get(str(r.get("work_state")), 9), str(r.get("state_observed_at") or "")),
    )
    ordered_failed = sorted(
        failed_runs,
        key=lambda r: str(r.get("state_observed_at") or ""),
        reverse=True,
    )
    attn_candidates = ordered_pending + ordered_failed

    def _serialize_run(run: dict) -> dict:
        src = str(run.get("source") or "")
        st = str(run.get("work_state") or "running")
        agent_name = _SOURCE_LABELS.get(src, src or "本地 Agent")
        return {
            "run_id": str(run.get("run_id") or ""),
            "source": src,
            "agent_name": agent_name,
            "title": _run_title(run, task_titles, agent_name),
            "project_name": _humanize_project(run.get("project_id"), project_map, run.get("project_name")),
            "work_state": st,
            "state_label": _STATE_LABELS.get(st, st),
            "summary": _run_summary(run, st),
            "observed_at": str(run.get("state_observed_at") or ""),
        }

    ordered_running = sorted(
        running_runs,
        key=lambda r: str(r.get("state_observed_at") or ""),
        reverse=True,
    )

    return {
        "listen_endpoint": listen_endpoint,
        "pending_count": len(pending_runs),
        "failed_count": len(failed_runs),
        "running_count": len(running_runs),
        "attention_items": [_serialize_run(r) for r in attn_candidates[:5]],
        "running_items": [_serialize_run(r) for r in ordered_running[:5]],
        "quota_items": project_quota_items(usage),
    }
