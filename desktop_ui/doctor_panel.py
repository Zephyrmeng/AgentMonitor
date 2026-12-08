"""End-to-end Doctor diagnostic panel with synthetic loopback self-test and redacted summary copy."""
from __future__ import annotations

from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QVBoxLayout, QWidget

from desktop_runtime._diag_redactor import redact_diagnostic_text
from desktop_ui._agent_ai_prompt import build_doctor_ai_prompt
from desktop_ui.controls import AnimatedCopyButton, SoftGlassSwitch, StatusButton
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.theme_palette import current_palette
from desktop_ui.widgets import AnimatedStatusPill, card, label, set_pill

_GROUP_ORDER: tuple[tuple[str, str], ...] = (
    ("Core", "核心服务 (Core)"),
    ("Network", "网络与多端点监听 (Network)"),
    ("Agents", "Agent 发现与接入 (Agents)"),
    ("Hooks", "Hook 投递与冲突检测 (Hooks)"),
)
_STATUS_PILLS: dict[str, tuple[str, str]] = {
    "PASS": ("✓ PASS", "good"),
    "WARN": ("◐ WARN", "warn"),
    "FAIL": ("⚠ FAIL", "bad"),
}
_STAGE_ORDER: tuple[tuple[str, str], ...] = (
    ("ingest", "ingest"),
    ("outbox", "outbox"),
    ("relay", "relay"),
    ("board", "board"),
)


def _clear_layout(box) -> None:
    while box.count():
        item = box.takeAt(0)
        w = item.widget()
        sub = item.layout()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif sub is not None:
            _clear_layout(sub)


class DoctorPanel:
    """Embeddable Soft Glass Doctor diagnostics & zero-residue synthetic signal probe panel."""

    def __init__(self, perform, *, on_toast=None, on_repair_done=None, parent_widget: QWidget | None = None):
        self.perform = perform
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self._on_repair_done = on_repair_done or (lambda: None)
        self._parent = parent_widget
        self._report: dict | None = None
        self._probe: dict | None = None
        self._busy = False
        self._ready = True

        self.card, box = card(elevated=True, spacing=10)

        head = QHBoxLayout()
        head.setSpacing(8)
        title_lbl = label("端到端健康体检", style="section")
        title_lbl.setWordWrap(False)
        self.overall_pill = AnimatedStatusPill("◌ 待体检", "neutral")
        head.addWidget(title_lbl)
        head.addWidget(self.overall_pill)
        head.addStretch()
        self.verbose_switch = SoftGlassSwitch("显示未安装项")
        self.verbose_switch.clicked.connect(self._on_verbose_toggled)
        head.addWidget(self.verbose_switch)
        box.addLayout(head)

        self.desc_label = label(
            "一键核查核心服务、局域网/Tailscale 监听、5 级路径发现与 Hook 冲突，或发送无痕合成事件验证端到端闭环。",
            style="muted",
        )
        box.addWidget(self.desc_label)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.run_btn = StatusButton("运行体检", primary=True)
        self.run_btn.clicked.connect(self.run_doctor)
        self.probe_btn = StatusButton("端到端信号自测")
        self.probe_btn.clicked.connect(self.run_probe)
        row1.addWidget(self.run_btn)
        row1.addWidget(self.probe_btn)
        row1.addStretch()
        box.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.copy_summary_btn = StatusButton("复制诊断摘要")
        self.copy_summary_btn.clicked.connect(self.copy_diagnostics_summary)
        self.copy_ai_btn = AnimatedCopyButton("复制给 AI 排查", "✓ 已复制", self._copy_ai_prompt)
        row2.addWidget(self.copy_summary_btn)
        row2.addWidget(self.copy_ai_btn)
        row2.addStretch()
        box.addLayout(row2)

        self.probe_tile = QFrame()
        self.probe_tile.setProperty("tile", True)
        p_box = QVBoxLayout(self.probe_tile)
        p_box.setContentsMargins(12, 9, 12, 9)
        p_box.setSpacing(4)
        p_head = QHBoxLayout()
        p_head.setSpacing(8)
        self.probe_pill = AnimatedStatusPill("PASS", "good")
        self.probe_stages_label = label("", style="caption", mono=True)
        self.probe_stages_label.setMinimumWidth(0)
        p_head.addWidget(self.probe_pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        p_head.addWidget(self.probe_stages_label, stretch=1)
        p_box.addLayout(p_head)
        self.probe_detail_label = label("", style="caption")
        self.probe_detail_label.setMinimumWidth(0)
        p_box.addWidget(self.probe_detail_label)
        self.probe_tile.hide()
        box.addWidget(self.probe_tile)

        self.groups_wrap = QWidget()
        self.groups_box = QVBoxLayout(self.groups_wrap)
        self.groups_box.setContentsMargins(0, 2, 0, 0)
        self.groups_box.setSpacing(8)
        self.groups_wrap.hide()
        box.addWidget(self.groups_wrap)

        self.collapsed_note = label("", style="caption")
        self.collapsed_note.hide()
        box.addWidget(self.collapsed_note)

    @property
    def last_report(self) -> dict | None:
        return self._report

    @property
    def last_probe(self) -> dict | None:
        return self._probe

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        allow = ready and not busy
        for ctrl in (self.run_btn, self.probe_btn, self.copy_summary_btn, self.verbose_switch):
            ctrl.setEnabled(allow)
        self.copy_ai_btn.setEnabled(ready)

    def _on_verbose_toggled(self) -> None:
        if self._report is not None and self._ready and not self._busy:
            self.run_doctor()

    def run_doctor(self) -> None:
        verbose = self.verbose_switch.isChecked()
        self.run_btn.set_status("loading", "体检中…")

        def _ok(data: dict) -> None:
            self.run_btn.set_status("success", "已完成")
            self.render_report(data)
            st = str(data.get("overall_status") or "PASS").upper()
            tone = {"PASS": "good", "WARN": "warn", "FAIL": "error"}.get(st, "info")
            self._on_toast(f"健康体检完成：{st}", tone=tone)

        def _err(*_) -> None:
            self.run_btn.set_status("idle")

        body = {"verbose": True} if verbose else None
        if self.perform(Endpoint.DOCTOR, body=body, on_success=_ok, on_error=_err) is False:
            self.run_btn.set_status("idle")

    def run_probe(self) -> None:
        self.probe_btn.set_status("loading", "自测中…")

        def _ok(data: dict) -> None:
            self.probe_btn.set_status("success", "自测完成")
            probe = data.get("probe") if isinstance(data.get("probe"), dict) else data
            self.render_probe(probe)
            if isinstance(data.get("doctor"), dict):
                self.render_report(data["doctor"])
            st = str(probe.get("status") or "PASS").upper()
            tone = {"PASS": "good", "WARN": "warn", "FAIL": "error"}.get(st, "info")
            clean_txt = "已无痕清理" if probe.get("cleaned") else "自测结束"
            self._on_toast(f"端到端信号自测：{st}（{clean_txt}）", tone=tone)

        def _err(*_) -> None:
            self.probe_btn.set_status("idle")

        if self.perform(Endpoint.DOCTOR_PROBE, on_success=_ok, on_error=_err) is False:
            self.probe_btn.set_status("idle")

    def copy_diagnostics_summary(self) -> None:
        self.copy_summary_btn.set_status("loading", "生成中…")

        def _ok(data: dict) -> None:
            raw_text = redact_diagnostic_text(data.get("summary") or "")
            if raw_text:
                QApplication.clipboard().setText(raw_text)
                self.copy_summary_btn.set_status("success", "✓ 已复制")
                self._on_toast("已复制脱敏诊断摘要", tone="good")
            else:
                self.copy_summary_btn.set_status("idle")
                self._on_toast("诊断摘要为空", tone="warn")

        def _err(*_) -> None:
            self.copy_summary_btn.set_status("idle")

        if self.perform(Endpoint.DIAGNOSTICS_SUMMARY, on_success=_ok, on_error=_err) is False:
            self.copy_summary_btn.set_status("idle")

    def _copy_ai_prompt(self) -> None:
        if self._report is not None:
            prompt = build_doctor_ai_prompt(self._report)
            QApplication.clipboard().setText(prompt)
            self._on_toast("已复制给 AI 的体检排查提示词", tone="good")
            return

        def _ok(data: dict) -> None:
            self.render_report(data)
            prompt = build_doctor_ai_prompt(data)
            QApplication.clipboard().setText(prompt)
            self._on_toast("已完成体检并复制给 AI 的排查提示词", tone="good")

        body = {"verbose": True} if self.verbose_switch.isChecked() else None
        self.perform(Endpoint.DOCTOR, body=body, on_success=_ok)

    def render_probe(self, probe: dict) -> None:
        if not isinstance(probe, dict):
            return
        self._probe = dict(probe)
        st = str(probe.get("status") or "WARN").upper()
        pill_txt, tone = _STATUS_PILLS.get(st, (st, "neutral"))
        set_pill(self.probe_pill, pill_txt, tone)
        stages = probe.get("stages") if isinstance(probe.get("stages"), dict) else {}
        chain = " → ".join(f"{label_txt} {'✓' if stages.get(k) else '·'}" for k, label_txt in _STAGE_ORDER)
        latency = probe.get("latency_ms")
        lat_part = f" · {latency} ms" if isinstance(latency, (int, float)) else ""
        clean_part = " · 已无痕清理" if probe.get("cleaned") is True else ""
        mode_part = "（离线沙盒回环）" if probe.get("mode") == "sandbox" else ""
        self.probe_stages_label.setText(f"{chain}{lat_part}{clean_part}{mode_part}")
        self.probe_detail_label.setText(redact_diagnostic_text(probe.get("detail") or ""))
        self.probe_tile.show()

    def render_report(self, report: dict) -> None:
        if not isinstance(report, dict):
            return
        self._report = dict(report)
        overall = str(report.get("overall_status") or "PASS").upper()
        counts = report.get("counts") if isinstance(report.get("counts"), dict) else {}
        p_n, w_n, f_n = int(counts.get("pass") or 0), int(counts.get("warn") or 0), int(counts.get("fail") or 0)
        pill_txt, tone = _STATUS_PILLS.get(overall, (overall, "neutral"))
        set_pill(self.overall_pill, f"{pill_txt} · {p_n}/{p_n + w_n + f_n}", tone)

        _clear_layout(self.groups_box)
        groups = report.get("groups") if isinstance(report.get("groups"), dict) else {}
        if not groups and isinstance(report.get("checks"), list):
            for item in report["checks"]:
                if isinstance(item, dict):
                    groups.setdefault(str(item.get("group") or "Core"), []).append(item)

        has_any = False
        for key, group_title in _GROUP_ORDER:
            items = [it for it in (groups.get(key) or []) if isinstance(it, dict)]
            if not items:
                continue
            has_any = True
            hdr = label(group_title, style="caption")
            hdr.setStyleSheet(f"color: {current_palette().text_secondary}; font-weight: 600;")
            self.groups_box.addWidget(hdr)
            for chk in items:
                self.groups_box.addWidget(self._build_check_tile(chk))

        self.groups_wrap.setVisible(has_any)
        collapsed_n = int(report.get("collapsed_uninstalled_count") or 0)
        if collapsed_n > 0 and not self.verbose_switch.isChecked():
            self.collapsed_note.setText(f"已折叠 {collapsed_n} 个未安装的 Agent 检查项（开启「显示未安装项」可展开核对）。")
            self.collapsed_note.show()
        else:
            self.collapsed_note.hide()

    def _build_check_tile(self, chk: dict) -> QFrame:
        tile = QFrame()
        tile.setProperty("tile", True)
        row = QHBoxLayout(tile)
        row.setContentsMargins(10, 8, 10, 8)
        row.setSpacing(8)

        st = str(chk.get("status") or "PASS").upper()
        p_txt, p_tone = _STATUS_PILLS.get(st, (st, "neutral"))
        pill = AnimatedStatusPill(p_txt, p_tone)
        row.addWidget(pill, alignment=Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        t_lbl = label(redact_diagnostic_text(chk.get("title") or chk.get("id") or ""), style="section")
        t_lbl.setMinimumWidth(0)
        d_lbl = label(redact_diagnostic_text(chk.get("detail") or ""), style="caption")
        d_lbl.setMinimumWidth(0)
        d_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(t_lbl)
        col.addWidget(d_lbl)
        fix_hint = redact_diagnostic_text(chk.get("fix_hint") or "")
        if fix_hint:
            h_lbl = label(f"建议：{fix_hint}", style="caption")
            h_lbl.setMinimumWidth(0)
            col.addWidget(h_lbl)
        row.addLayout(col, stretch=1)

        agent_id = str(chk.get("agent_id") or "").strip()
        if chk.get("auto_repairable") is True and agent_id and st in ("WARN", "FAIL"):
            action = "enable" if chk.get("category") == "agent_not_enabled" else "repair"
            fix_btn = StatusButton("修复", primary=True)
            fix_btn.setStyleSheet("min-height: 26px; padding: 3px 10px; font-size: 12px;")
            fix_btn.clicked.connect(partial(self._repair_agent_from_check, agent_id, action, fix_btn))
            row.addWidget(fix_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        return tile

    def _repair_agent_from_check(self, agent_id: str, action: str, btn: StatusButton) -> None:
        if self._busy or not self._ready:
            return
        btn.set_status("loading", "处理中…")

        def _done(data: dict) -> None:
            st = str((data or {}).get("status") or "")
            if st in ("connected_active", "connected_idle"):
                btn.set_status("success", "已修复")
                self._on_toast(f"已完成 {agent_id} 自动修复", tone="good")
            elif st == "awaiting_trust":
                btn.set_status("idle", "待信任")
                self._on_toast(f"{agent_id} 已写入配置，请在应用内确认信任", tone="warn")
            else:
                btn.set_status("idle", "修复失败")
                raw_det = redact_diagnostic_text(str((data or {}).get("detail") or "自动修复未成功，请查看 Agent 页说明"))
                self._on_toast(f"{agent_id} 修复未完成：{raw_det}", tone="error")
            self._on_repair_done()
            with QSignalBlocker(btn):
                self.run_doctor()

        def _err(*_) -> None:
            btn.set_status("idle")

        if self.perform(Endpoint.AGENT_ACTION, item=agent_id, action=action, on_success=_done, on_error=_err) is False:
            btn.set_status("idle")
