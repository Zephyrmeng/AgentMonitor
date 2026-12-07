"""Soft Glass '配额同步（只读）' card for SettingsPage (opt-in online quota & Claude statusLine bridge)."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from desktop_ui.controls import SoftGlassComboBox, SoftGlassSwitch
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.motion import AnimatedBanner
from desktop_ui.widgets import card, label, section_header

QUOTA_SOURCE_LABELS: tuple[tuple[str, str], ...] = (
    ("antigravity", "Antigravity（agy CLI）"),
    ("kimi_code", "Kimi Code"),
    ("qoder", "Qoder"),
    ("zcode", "ZCode"),
)
PRESET_INTERVALS: tuple[tuple[str, int], ...] = (
    ("每 5 分钟（最低 300 秒）", 300),
    ("每 10 分钟（600 秒）", 600),
    ("每 15 分钟（900 秒）", 900),
    ("每 30 分钟（1800 秒）", 1800),
)


class QuotaSettingsSection:
    """Encapsulates read-only quota sync controls with optimistic toggles (A5) and rollback."""

    def __init__(self, perform, *, parent_widget: QWidget, on_toast=None):
        self._perform = perform
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self._busy = False
        self._ready = True
        self._snapshot = {
            "claude_statusline_bridge_enabled": False,
            "online_quota_enabled": False,
            "online_quota_sources": [],
            "online_quota_interval_s": 300,
        }

        self.header_layout = section_header("配额同步（只读）", "手机端总览展示")
        self.card, box = card(spacing=10)
        box.addWidget(label(
            "默认已纯本地离线统计全部 8 个 Agent 的今日 Token / Credits 消耗（Codex 天然包含 5h / 7d 剩余额度），无需开启联网。",
            style="muted",
        ))

        # 1) Claude Code local statusLine zero-network chain-wrap bridge
        claude_tile = QFrame()
        claude_tile.setProperty("tile", True)
        claude_box = QVBoxLayout(claude_tile)
        claude_box.setContentsMargins(14, 11, 14, 11)
        claude_box.setSpacing(5)
        self.claude_bridge = SoftGlassSwitch("Claude Code 本地配额旁路（零外网）")
        self.claude_bridge.setAccessibleName("Claude Code 本地配额旁路")
        self.claude_bridge.clicked.connect(self._on_claude_bridge_toggled)
        claude_box.addWidget(self.claude_bridge)
        claude_box.addWidget(label(
            "链式包装 ~/.claude/settings.json 的 statusLine（自动备份并无损转发原状态栏命令），仅在本地缓存 5h / 7d 剩余比例；关闭或卸载清理时自动还原。",
            style="caption",
        ))
        box.addWidget(claude_tile)

        # 2) Opt-in low-frequency read-only online quota queries
        online_tile = QFrame()
        online_tile.setProperty("tile", True)
        online_box = QVBoxLayout(online_tile)
        online_box.setContentsMargins(14, 11, 14, 11)
        online_box.setSpacing(8)
        self.online_enabled = SoftGlassSwitch("联网只读查询剩余额度（Opt-in，默认关闭）")
        self.online_enabled.setAccessibleName("联网只读查询剩余额度")
        self.online_enabled.clicked.connect(self._on_online_changed)
        online_box.addWidget(self.online_enabled)
        online_box.addWidget(label(
            "仅低频只读读取对应应用已有的本地登录状态或官方 CLI 用量输出，不执行 OAuth 刷新、不覆盖本地登录凭证、不探测私有端口；远端查询失败时始终保留本地离线消耗统计。",
            style="caption",
        ))

        grid = QGridLayout()
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        self.source_switches: dict[str, SoftGlassSwitch] = {}
        for idx, (src_id, title) in enumerate(QUOTA_SOURCE_LABELS):
            sw = SoftGlassSwitch(title)
            sw.setAccessibleName(f"联网配额 · {title}")
            sw.clicked.connect(self._on_online_changed)
            self.source_switches[src_id] = sw
            grid.addWidget(sw, idx // 2, idx % 2)
        online_box.addLayout(grid)

        interval_row = QHBoxLayout()
        interval_row.setSpacing(12)
        interval_lbl = label("刷新周期（最低 5 分钟）", style="muted")
        interval_lbl.setWordWrap(False)
        self.interval_combo = SoftGlassComboBox()
        self.interval_combo.setAccessibleName("联网配额刷新周期")
        for text, sec in PRESET_INTERVALS:
            self.interval_combo.addItem(text, sec)
        self.interval_combo.activated.connect(lambda _: self._on_online_changed())
        interval_row.addWidget(interval_lbl)
        interval_row.addWidget(self.interval_combo, stretch=1)
        online_box.addLayout(interval_row)
        box.addWidget(online_tile)

        self.feedback = AnimatedBanner(tone="info", parent=parent_widget)
        box.addWidget(self.feedback)
        self._apply_enabled()

    def attach_to(self, page_layout: QVBoxLayout) -> None:
        page_layout.addLayout(self.header_layout)
        page_layout.addWidget(self.card)

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        self._apply_enabled()

    def _apply_enabled(self) -> None:
        allow = self._ready and not self._busy
        self.claude_bridge.setEnabled(allow)
        self.online_enabled.setEnabled(allow)
        sub_allow = allow and self.online_enabled.isChecked()
        for sw in self.source_switches.values():
            sw.setEnabled(sub_allow)
        self.interval_combo.setEnabled(sub_allow)

    def _set_feedback(self, text: str, *, tone: str = "info") -> None:
        self.feedback.set_tone(tone)
        self.feedback.setText(text)
        self.feedback.set_shown(bool(text))

    def _ensure_interval_option(self, seconds: int) -> int:
        clamped = max(300, int(seconds))
        idx = self.interval_combo.findData(clamped)
        if idx < 0:
            label_text = f"每 {clamped // 60} 分钟（{clamped} 秒）" if clamped % 60 == 0 else f"每 {clamped} 秒"
            self.interval_combo.addItem(label_text, clamped)
            idx = self.interval_combo.findData(clamped)
        return max(0, idx)

    def render(self, settings: dict) -> None:
        bridge = settings.get("claude_statusline_bridge_enabled") is True
        online = settings.get("online_quota_enabled") is True
        raw_sources = settings.get("online_quota_sources")
        valid_ids = {k for k, _ in QUOTA_SOURCE_LABELS}
        sources = [s for s in (raw_sources if isinstance(raw_sources, list) else []) if s in valid_ids]
        raw_iv = settings.get("online_quota_interval_s", 300)
        interval = max(300, raw_iv) if type(raw_iv) is int else 300
        self._snapshot = {
            "claude_statusline_bridge_enabled": bridge,
            "online_quota_enabled": online,
            "online_quota_sources": sources,
            "online_quota_interval_s": interval,
        }
        with QSignalBlocker(self.claude_bridge), QSignalBlocker(self.online_enabled), QSignalBlocker(self.interval_combo):
            self.claude_bridge.setChecked(bridge)
            self.online_enabled.setChecked(online)
            self.interval_combo.setCurrentIndex(self._ensure_interval_option(interval))
            for src_id, sw in self.source_switches.items():
                with QSignalBlocker(sw):
                    sw.setChecked(src_id in sources)
        self._apply_enabled()

    def selected_sources(self) -> list[str]:
        return [src_id for src_id, _ in QUOTA_SOURCE_LABELS if self.source_switches[src_id].isChecked()]

    def current_interval_s(self) -> int:
        val = self.interval_combo.currentData()
        return max(300, val) if type(val) is int else 300

    def _on_claude_bridge_toggled(self) -> None:
        desired = self.claude_bridge.isChecked()
        prev = self._snapshot["claude_statusline_bridge_enabled"]

        def _saved(data):
            if isinstance(data, dict):
                self.render(data)
            else:
                self._snapshot["claude_statusline_bridge_enabled"] = desired
            if desired:
                self._set_feedback("已开启 Claude Code 本地配额旁路（零外网），状态栏刷新时将自动缓存 5h / 7d 窗口。", tone="good")
                self._on_toast("已开启 Claude 本地配额旁路", tone="good")
            else:
                self._set_feedback("已关闭旁路并无损还原 Claude Code 原状态栏配置。", tone="info")
                self._on_toast("已关闭 Claude 本地配额旁路", tone="info")

        def _failed(*args):
            with QSignalBlocker(self.claude_bridge):
                self.claude_bridge.setChecked(prev)
            err = args[0] if args else None
            code = getattr(err, "code", "")
            if code == "claude_not_installed":
                self._set_feedback("未检测到已安装的 Claude Code，请先安装后再开启本地配额旁路。", tone="warn")
            else:
                self._set_feedback("未能更新 Claude Code 的 settings.json，请核对配置文件格式与读写权限。", tone="error")

        if self._perform(
            Endpoint.SAVE_SETTINGS, body={"claude_statusline_bridge_enabled": desired},
            on_success=_saved, on_error=_failed,
        ) is False:
            with QSignalBlocker(self.claude_bridge):
                self.claude_bridge.setChecked(prev)

    def _on_online_changed(self) -> None:
        self._apply_enabled()
        prev = dict(self._snapshot)
        prev["online_quota_sources"] = list(self._snapshot["online_quota_sources"])
        payload = {
            "online_quota_enabled": self.online_enabled.isChecked(),
            "online_quota_sources": self.selected_sources(),
            "online_quota_interval_s": self.current_interval_s(),
        }

        def _saved(data):
            if isinstance(data, dict):
                self.render(data)
            else:
                self._snapshot.update(payload)
            enabled = self._snapshot["online_quota_enabled"]
            srcs = self._snapshot["online_quota_sources"]
            iv = self._snapshot["online_quota_interval_s"]
            if not enabled:
                self._set_feedback("已关闭联网只读配额查询，保持纯本地离线消耗统计。", tone="info")
                self._on_toast("已关闭联网配额查询", tone="info")
            elif not srcs:
                self._set_feedback("总开关已开启，请勾选上方需要联网只读查询的 Agent。", tone="warn")
                self._on_toast("请勾选需查询的 Agent", tone="warn")
            else:
                mins = f"{iv // 60} 分钟" if iv % 60 == 0 else f"{iv} 秒"
                self._set_feedback(f"配额同步设置已生效：已启用 {len(srcs)} 个来源，每 {mins}低频只读刷新。", tone="good")
                self._on_toast("配额同步设置已保存", tone="good")

        def _failed(*_):
            self.render(prev)
            self._set_feedback("未能保存联网配额设置，请重试。", tone="error")

        if self._perform(Endpoint.SAVE_SETTINGS, body=payload, on_success=_saved, on_error=_failed) is False:
            self.render(prev)
