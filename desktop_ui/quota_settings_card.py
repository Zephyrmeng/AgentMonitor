"""Soft Glass '配额同步（只读）' card for SettingsPage (6-source opt-in, agy guide & Kimi SecretStore key)."""
from __future__ import annotations

import sys

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QSizePolicy, QVBoxLayout, QWidget,
)

from desktop_ui.collapsible import ElidedCaptionLabel
from desktop_ui.controls import AnimatedCopyButton, SoftGlassComboBox, SoftGlassSwitch, StatusButton
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.motion import AnimatedBanner
from desktop_ui.motion_engine import FieldShakeHelper
from desktop_ui.widgets import button, card, label, section_header

AGY_INSTALL_CMD = "curl -fsSL https://antigravity.google/cli/install.sh | bash"


def agy_platform_texts(platform: str | None = None) -> tuple[str, str, str]:
    plat = sys.platform if platform is None else platform
    if plat == "win32":
        return (
            "✓ 已检测到 agy CLI（与 Antigravity 桌面端自动共享本地登录态，无需重新登录）。",
            "未检测到 agy CLI（在 Antigravity 桌面端命令面板执行 Install 'agy' command in PATH 后自动共享登录态）。",
            "",
        )
    return (
        "✓ 已检测到 agy CLI（与 Antigravity.app 自动共享系统登录态，无需重新登录）。",
        "未检测到 agy CLI（安装后与 Antigravity.app 自动共享登录态，无需重登）：",
        AGY_INSTALL_CMD,
    )
QUOTA_SOURCE_LABELS: tuple[tuple[str, str], ...] = (
    ("codex_cli", "Codex 实时同步（app-server）"),
    ("antigravity", "Antigravity（agy CLI）"),
    ("kimi_code", "Kimi Code"),
    ("qoder", "Qoder"),
    ("zcode", "ZCode"),
    ("deepseek_harness", "DeepSeek Harness（官方余额）"),
)
PRESET_INTERVALS: tuple[tuple[str, int], ...] = (
    ("每 5 分钟（最低 300 秒）", 300),
    ("每 10 分钟（600 秒）", 600),
    ("每 15 分钟（900 秒）", 900),
    ("每 30 分钟（1800 秒）", 1800),
)


_KEY_LOCATIONS = {
    "keychain": "系统钥匙串",
    "protected_file": "本机受保护文件",
    "dpapi_file": "本机 DPAPI 加密文件",
}


class QuotaSettingsSection:
    """Encapsulates read-only quota sync controls with optimistic toggles (A5), agy guide, and Kimi key."""

    def __init__(self, perform, *, parent_widget: QWidget, on_toast=None):
        self._perform = perform
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self._busy = False
        self._ready = True
        self._agy_installed = False
        self._has_kimi_key = False
        self._kimi_storage = "none"
        self._snapshot = {
            "claude_statusline_bridge_enabled": False,
            "online_quota_enabled": False,
            "online_quota_sources": [],
            "online_quota_interval_s": 300,
        }

        self.header_layout = section_header("配额同步（只读）", "手机端总览展示")
        self.card, box = card(spacing=10)
        self.card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        box.addWidget(label(
            "默认已纯本地离线统计全部 10 个 Agent 的今日 Token / Credits 消耗（Codex 天然包含 5h / 7d 剩余额度），无需开启联网。",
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

        # 2) Opt-in low-frequency read-only online quota queries (2 cols x 3 rows = 6 sources)
        online_tile = QFrame()
        online_tile.setProperty("tile", True)
        online_box = QVBoxLayout(online_tile)
        online_box.setContentsMargins(12, 11, 12, 11)
        online_box.setSpacing(8)
        self.online_enabled = SoftGlassSwitch("联网只读查询剩余额度（Opt-in，默认关闭）")
        self.online_enabled.setAccessibleName("联网只读查询剩余额度")
        self.online_enabled.clicked.connect(self._on_online_changed)
        online_box.addWidget(self.online_enabled)
        online_box.addWidget(label(
            "仅低频只读读取对应应用已有的本地登录状态或官方 CLI / app-server 输出，不执行 OAuth 刷新、不覆盖本地登录凭证、不探测私有端口；查询失败时始终保留本地离线统计。",
            style="caption",
        ))

        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.source_switches: dict[str, SoftGlassSwitch] = {}
        for idx, (src_id, title) in enumerate(QUOTA_SOURCE_LABELS):
            sw = SoftGlassSwitch(title)
            sw.setAccessibleName(f"联网配额 · {title}")
            sw.clicked.connect(self._on_online_changed)
            self.source_switches[src_id] = sw
            grid.addWidget(sw, idx // 2, idx % 2)
        online_box.addLayout(grid)

        # Antigravity `agy` CLI readiness or platform-appropriate install guidance
        ready_txt, guide_txt, install_cmd = agy_platform_texts()
        self._agy_install_cmd = install_cmd
        self.agy_ready_label = label(ready_txt, style="caption")
        self.agy_ready_label.hide()
        online_box.addWidget(self.agy_ready_label)

        self.agy_guide_wrap = QWidget()
        agy_guide_box = QVBoxLayout(self.agy_guide_wrap)
        agy_guide_box.setContentsMargins(2, 2, 2, 2)
        agy_guide_box.setSpacing(4)
        self.agy_guide_label = label(guide_txt, style="caption")
        agy_guide_box.addWidget(self.agy_guide_label)
        self.agy_cmd_row_wrap = QWidget()
        agy_cmd_row = QHBoxLayout(self.agy_cmd_row_wrap)
        agy_cmd_row.setContentsMargins(0, 0, 0, 0)
        agy_cmd_row.setSpacing(8)
        self.agy_cmd_label = ElidedCaptionLabel(install_cmd)
        self.agy_cmd_label.setProperty("mono", True)
        self.agy_copy_btn = AnimatedCopyButton(
            "复制命令", "✓ 已复制",
            lambda: QApplication.clipboard().setText(self._agy_install_cmd) if self._agy_install_cmd else None,
        )
        agy_cmd_row.addWidget(self.agy_cmd_label, stretch=1)
        agy_cmd_row.addWidget(self.agy_copy_btn)
        self.agy_cmd_row_wrap.setVisible(bool(install_cmd))
        agy_guide_box.addWidget(self.agy_cmd_row_wrap)
        online_box.addWidget(self.agy_guide_wrap)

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

        # 3) Optional long-lived Kimi Code quota API key stored in OS Keychain (SecretStore)
        kimi_tile = QFrame()
        kimi_tile.setProperty("tile", True)
        kimi_box = QVBoxLayout(kimi_tile)
        kimi_box.setContentsMargins(14, 11, 14, 11)
        kimi_box.setSpacing(6)
        kimi_head = QHBoxLayout()
        kimi_head.setContentsMargins(0, 0, 0, 0)
        kimi_head.setSpacing(8)
        kimi_title = label("Kimi 长效配额 Key（可选）", style="section")
        kimi_title.setWordWrap(False)
        kimi_head.addWidget(kimi_title)
        kimi_head.addStretch()
        self.kimi_key_badge = label("可选", style="chip")
        self.kimi_key_badge.setWordWrap(False)
        kimi_head.addWidget(self.kimi_key_badge)
        kimi_box.addLayout(kimi_head)
        self.kimi_desc_label = label(
            "长效 Key 用于读取 Kimi Code 配额。",
            style="caption",
        )
        kimi_box.addWidget(self.kimi_desc_label)
        kimi_row = QHBoxLayout()
        kimi_row.setContentsMargins(0, 2, 0, 0)
        kimi_row.setSpacing(8)
        self.kimi_key_input = QLineEdit()
        self.kimi_key_input.setAccessibleName("Kimi 长效配额 Key")
        self.kimi_key_input.setMaxLength(512)
        self.kimi_key_input.setMinimumWidth(0)
        self.kimi_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.kimi_key_input.setInputMethodHints(
            Qt.InputMethodHint.ImhHiddenText | Qt.InputMethodHint.ImhSensitiveData
        )
        self.kimi_key_input.setPlaceholderText("粘贴 Kimi Code Console 长效 Key（sk-kimi-...）")
        self.kimi_key_input.textChanged.connect(lambda _: self._mark_kimi_invalid(False))
        self._kimi_shake = FieldShakeHelper(self.kimi_key_input)
        self.save_kimi_key_btn = StatusButton("保存 Key")
        self.save_kimi_key_btn.clicked.connect(self._on_save_kimi_key)
        self.clear_kimi_key_btn = button("清除", self._on_clear_kimi_key, danger=True)
        kimi_row.addWidget(self.kimi_key_input, stretch=1)
        kimi_row.addWidget(self.save_kimi_key_btn)
        kimi_row.addWidget(self.clear_kimi_key_btn)
        kimi_box.addLayout(kimi_row)
        box.addWidget(kimi_tile)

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
        self.agy_copy_btn.setEnabled(self._ready)
        self.kimi_key_input.setEnabled(allow)
        self.save_kimi_key_btn.setEnabled(allow)
        self.clear_kimi_key_btn.setEnabled(allow and self._has_kimi_key)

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
        if "agy_cli_installed" in settings:
            self._agy_installed = settings.get("agy_cli_installed") is True
        if "has_kimi_quota_key" in settings:
            self._has_kimi_key = settings.get("has_kimi_quota_key") is True
        if "has_kimi_quota_key" in settings or "kimi_key_storage" in settings:
            self._kimi_storage = settings.get("kimi_key_storage", "unknown")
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
        self.agy_ready_label.setVisible(self._agy_installed)
        self.agy_guide_wrap.setVisible(not self._agy_installed)
        location = _KEY_LOCATIONS.get(self._kimi_storage)
        if self._has_kimi_key and location:
            badge = ("✓ 已存入" if self._kimi_storage == "keychain" else "✓ 已存") + location
        elif self._kimi_storage == "unavailable":
            badge = "无法核实存储状态"
        else:
            badge = "已保存" if self._has_kimi_key else "未保存"
        self.kimi_desc_label.setText("长效 Key 用于读取 Kimi Code 配额。" + (f"保存位置为{location}。" if self._has_kimi_key and location else ""))
        self.kimi_key_badge.setText(badge)
        self.kimi_key_input.setPlaceholderText(
            "已安全保存长效 Key（输入新 Key 可覆盖）" if self._has_kimi_key
            else "粘贴 Kimi Code Console 长效 Key（sk-kimi-...）"
        )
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
            else:
                self._set_feedback("已关闭旁路并无损还原 Claude Code 原状态栏配置。", tone="info")

        def _failed(*args):
            with QSignalBlocker(self.claude_bridge):
                self.claude_bridge.setChecked(prev)
            err = args[0] if args else None
            if getattr(err, "code", "") == "claude_not_installed":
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
        prev = {**self._snapshot, "online_quota_sources": list(self._snapshot["online_quota_sources"])}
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
            elif not srcs:
                self._set_feedback("总开关已开启，请勾选上方需要联网只读查询的 Agent。", tone="warn")
            else:
                mins = f"{iv // 60} 分钟" if iv % 60 == 0 else f"{iv} 秒"
                self._set_feedback(f"配额同步设置已生效：已启用 {len(srcs)} 个来源，每 {mins}低频只读刷新。", tone="good")

        def _failed(*_):
            self.render(prev)
            self._set_feedback("未能保存联网配额设置，请重试。", tone="error")

        if self._perform(Endpoint.SAVE_SETTINGS, body=payload, on_success=_saved, on_error=_failed) is False:
            self.render(prev)

    def _mark_kimi_invalid(self, invalid: bool) -> None:
        if self.kimi_key_input.property("invalid") != invalid:
            self.kimi_key_input.setProperty("invalid", invalid)
            self.kimi_key_input.style().unpolish(self.kimi_key_input)
            self.kimi_key_input.style().polish(self.kimi_key_input)

    def _on_save_kimi_key(self) -> None:
        raw = self.kimi_key_input.text().strip()
        if not raw or len(raw) > 512 or not all(33 <= ord(c) <= 126 for c in raw):
            self._mark_kimi_invalid(True)
            self._kimi_shake.trigger()
            self._set_feedback("请输入有效的 Kimi 长效配额 Key（不含空格或换行）。", tone="warn")
            return
        self.save_kimi_key_btn.set_status("loading", "保存中…")

        def _saved(data):
            self.kimi_key_input.clear()
            self.save_kimi_key_btn.set_status("success", "已保存")
            if isinstance(data, dict):
                self.render(data)
            else:
                self._has_kimi_key = True
                self._apply_enabled()
            where = _KEY_LOCATIONS.get(data.get("kimi_key_storage")) if isinstance(data, dict) else None
            self._set_feedback(f"Kimi 长效配额 Key 已保存至{where}。" if where else "Kimi 长效配额 Key 已保存。", tone="good")

        def _failed(*_):
            self.save_kimi_key_btn.set_status("idle")
            self._set_feedback("未能保存 Kimi 长效配额 Key，请检查密钥格式与本地存储权限。", tone="error")

        if self._perform(
            Endpoint.SAVE_SETTINGS, body={"kimi_quota_api_key": raw}, on_success=_saved, on_error=_failed,
        ) is False:
            self.save_kimi_key_btn.set_status("idle")

    def _on_clear_kimi_key(self) -> None:
        def _cleared(data):
            self.kimi_key_input.clear()
            self.save_kimi_key_btn.set_status("idle")
            if isinstance(data, dict):
                self.render(data)
            else:
                self._has_kimi_key = False
                self._apply_enabled()
            self._set_feedback("已清除 Kimi 长效配额 Key。", tone="info")

        def _failed(*_):
            self._set_feedback("未能清除 Kimi 长效配额 Key，请重试。", tone="error")

        self._perform(
            Endpoint.SAVE_SETTINGS, body={"clear_kimi_quota_api_key": True},
            on_success=_cleared, on_error=_failed,
        )
