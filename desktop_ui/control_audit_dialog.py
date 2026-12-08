"""Read-only, redacted control audit log dialog for the Soft Glass desktop."""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from desktop_ui.collapsible import ElidedCaptionLabel, make_stable_scroll_area
from desktop_ui.controls import RefreshSpinButton
from desktop_ui.ipc_transport import Endpoint, IpcResult, format_ipc_error_text
from desktop_ui.motion import AnimatedBanner
from desktop_ui.widgets import (
    AnimatedStatusPill, SoftGlassModalDialog, button, diagnostic_text, label, time_label,
)

_ACTION_TEXTS = {
    "approve": "批准", "deny": "拒绝", "reply": "回复", "cancel": "中止",
    "control_toggled": "总开关变更", "device_scope_updated": "设备权限变更",
}
_STATUS_TEXTS = {
    "applied": ("已生效", "good"), "rejected": ("已拒绝", "warn"),
    "expired": ("已过期", "neutral"), "conflict": ("已由本地处理", "warn"),
    "already_resolved": ("已由本地处理", "warn"), "unknown": ("结果不确定", "bad"),
    "pending": ("处理中", "running"), "event": ("状态记录", "neutral"),
}
_SCOPE_TEXTS = {"read_only": "只读", "answer_only": "仅答复", "control": "可控制"}


def _elapsed_ms(started, finished) -> int | None:
    try:
        begin = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(finished).replace("Z", "+00:00"))
        return max(0, int(round((end - begin).total_seconds() * 1000)))
    except (TypeError, ValueError):
        return None


def _format_elapsed(value) -> str:
    if value is None:
        return "—"
    ms = int(round(value))
    return f"{ms} ms" if ms < 1000 else f"{ms / 1000:.2f} s"


def _device_text(phone_id: str, names: dict) -> str:
    if not phone_id:
        return "本机桌面"
    name = names.get(phone_id)
    return name.strip() if isinstance(name, str) and name.strip() else phone_id[:12]


def _detail_text(merged: dict, outcome: dict) -> str:
    event_type = merged.get("event_type")
    if event_type == "control_toggled":
        return "远程控制已开启" if merged.get("control_enabled") is True else "远程控制已关闭"
    if event_type == "device_scope_updated":
        scope = merged.get("scope")
        return f"权限更新为{_SCOPE_TEXTS.get(scope, str(scope or '未知'))}"
    base = (merged.get("summary") or merged.get("title") or merged.get("detail")
            or outcome.get("reason") or "")
    return str(base) if base else "—"


def _normalize_row(parts: dict, names: dict) -> dict:
    pending, outcome = parts.get("pending") or {}, parts.get("outcome") or {}
    flat = parts.get("flat") or {}
    merged = {**(parts.get("event") or {}), **flat, **pending, **outcome}
    for field in ("source", "title", "summary", "scope", "phone_id", "kind"):
        if pending.get(field):
            merged[field] = pending[field]
    status_raw = outcome.get("status") or flat.get("status")
    status_code = str(status_raw) if status_raw else (
        "pending" if pending else ("event" if parts.get("event") or merged.get("event_type") else "unknown"))
    status_text, status_tone = _STATUS_TEXTS.get(status_code, ("结果不确定", "bad"))
    action_key = merged.get("kind") or merged.get("event_type") or ""
    action_text = _ACTION_TEXTS.get(str(action_key), str(action_key or "控制记录"))
    elapsed = next((float(v) for v in (merged.get("elapsed_ms"), merged.get("duration_ms"))
                    if type(v) in (int, float) and v >= 0), None)
    if elapsed is None:
        started = pending.get("recorded_at")
        finished = outcome.get("recorded_at")
        elapsed = _elapsed_ms(started, finished) if started and finished else None
    merged_phone = merged.get("phone_id")
    phone_id = merged_phone if isinstance(merged_phone, str) else ""
    source = merged.get("source")
    source_text = source.strip() if isinstance(source, str) and source.strip() else "—"
    return {
        "timestamp_text": diagnostic_text(time_label(merged.get("recorded_at"))),
        "device_text": diagnostic_text(_device_text(phone_id, names)),
        "source_text": diagnostic_text(source_text), "action_text": diagnostic_text(action_text),
        "status_code": status_code, "status_text": diagnostic_text(status_text),
        "status_tone": status_tone, "elapsed_text": diagnostic_text(_format_elapsed(elapsed)),
        "detail_text": diagnostic_text(_detail_text(merged, outcome)),
    }


def normalize_audit_entries(entries: list[dict], phone_names: dict[str, str] | None = None) -> list[dict]:
    """Merge pending/outcome audit records into display-ready, redacted rows (newest first)."""
    names = phone_names if isinstance(phone_names, dict) else {}
    groups: dict[str, dict] = {}
    by_command: dict[str, str] = {}
    for index, record in enumerate(entries if isinstance(entries, list) else []):
        if not isinstance(record, dict):
            continue
        audit_id, command_id = record.get("audit_id"), record.get("command_id")
        if isinstance(audit_id, str) and audit_id:
            key = f"audit:{audit_id}"
        elif isinstance(command_id, str) and command_id:
            key = by_command.get(command_id) or f"command:{command_id}"
        else:
            key = f"row:{index}"
        group = groups.setdefault(key, {"pending": {}, "outcome": {}, "event": {}, "flat": {}})
        if isinstance(command_id, str) and command_id:
            by_command.setdefault(command_id, key)
        phase = record.get("phase")
        bucket = phase if phase in ("pending", "outcome", "event") else "flat"
        group[bucket] = {**group[bucket], **record}
    return [_normalize_row(group, names) for group in groups.values()]


class ControlAuditDialog(SoftGlassModalDialog):
    """Read-only, redacted audit log viewer for local control-plane activity."""

    def __init__(self, parent, fetch_audit: Callable[[int, Callable[[IpcResult], None]], None],
                 *, phone_names: dict[str, str] | None = None):
        super().__init__(parent, title="控制审计日志")
        self._fetch_audit = fetch_audit
        self._phone_names = dict(phone_names) if isinstance(phone_names, dict) else {}
        self._rows: list[dict] = []
        self.resize(640, 500); self.setMinimumSize(540, 420)
        box = QVBoxLayout(self.canvas); box.setContentsMargins(20, 18, 20, 18); box.setSpacing(10)
        header = QHBoxLayout(); header.setSpacing(8)
        header.addWidget(label("控制审计日志", style="section"))
        header.addWidget(label("只读 · 已脱敏", style="chip"))
        header.addStretch()
        self.refresh_btn = RefreshSpinButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        header.addWidget(self.refresh_btn)
        box.addLayout(header)
        box.addWidget(label("仅展示最近 100 条本机控制记录，敏感路径与凭据已自动脱敏。", style="muted"))
        self.error_banner = AnimatedBanner(tone="error", parent=self.canvas)
        box.addWidget(self.error_banner)
        self.empty_label = label(
            "暂无控制审计记录。开启手机交互控制并执行操作后，脱敏记录将显示在此。", style="muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._list_host = QWidget()
        self._list_box = QVBoxLayout(self._list_host)
        self._list_box.setContentsMargins(0, 0, 0, 0); self._list_box.setSpacing(6)
        self.list_scroll = make_stable_scroll_area(self._list_host)
        box.addWidget(self.list_scroll, stretch=1)
        footer = QHBoxLayout(); footer.setSpacing(8)
        self.count_label = label("共 0 条记录", style="caption")
        footer.addWidget(self.count_label, stretch=1)
        self.close_btn = button("关闭", self.reject)
        footer.addWidget(self.close_btn)
        box.addLayout(footer)
        self._rebuild()
        self.refresh()

    def refresh(self, *_: object) -> None:
        if self._fetch_audit is None:
            return

        def done(result: IpcResult) -> None:
            if result.error is not None:
                self.show_error(format_ipc_error_text(Endpoint.CONTROL_AUDIT, result.error))
                return
            data = result.data if isinstance(result.data, dict) else {}
            entries = data.get("entries")
            self.render_entries(entries if isinstance(entries, list) else [])

        self._fetch_audit(100, done)

    def render_entries(self, entries: list[dict]) -> None:
        self._rows = normalize_audit_entries(
            entries if isinstance(entries, list) else [], self._phone_names)
        self.error_banner.set_shown(False)
        self._rebuild()
        self.count_label.setText(f"共 {len(self._rows)} 条记录")

    def show_error(self, message: str) -> None:
        text = diagnostic_text(message) if message else ""
        self.error_banner.set_tone("error"); self.error_banner.setText(text)
        self.error_banner.set_shown(bool(text))

    def _rebuild(self) -> None:
        while self._list_box.count():
            item = self._list_box.takeAt(0)
            widget = item.widget()
            if widget is not None and widget is not self.empty_label:
                widget.hide(); widget.deleteLater()
        if not self._rows:
            self.empty_label.show(); self._list_box.addWidget(self.empty_label)
        else:
            self.empty_label.hide()
            for row in self._rows:
                self._list_box.addWidget(self._tile(row))
        self._list_box.addStretch()

    @staticmethod
    def _tile(row: dict) -> QFrame:
        tile = QFrame(); tile.setProperty("tile", True)
        box = QVBoxLayout(tile); box.setContentsMargins(12, 9, 12, 9); box.setSpacing(4)
        head = QHBoxLayout(); head.setSpacing(8)
        title = ElidedCaptionLabel(f"{row['action_text']} · {row['source_text']} · {row['device_text']}")
        title.setProperty("caption", False); title.setProperty("section", True)
        head.addWidget(title, stretch=1)
        head.addWidget(AnimatedStatusPill(row["status_text"], row["status_tone"]), alignment=Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(head)
        sub = QHBoxLayout(); sub.setSpacing(8)
        sub.addWidget(ElidedCaptionLabel(f"{row['timestamp_text']} · {row['detail_text']}"), stretch=1)
        elapsed = label(row["elapsed_text"], style="caption", mono=True); elapsed.setWordWrap(False)
        elapsed.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        sub.addWidget(elapsed)
        box.addLayout(sub)
        return tile
