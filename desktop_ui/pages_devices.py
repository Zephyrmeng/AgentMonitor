"""Phone pairing dialogs, skeleton loader, Keyed phone list, and optimistic mode switcher."""
from functools import partial
import math
import time

from PySide6.QtCore import QRectF, QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget,
)

from desktop_ui.controls import SoftGlassButton, SoftGlassComboBox
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.motion import prefers_reduced_motion
from desktop_ui.motion_engine import LoopChannel
from desktop_ui.pages_status import MODE_NAMES
from desktop_ui.qr_widget import QrCodeWidget
from desktop_ui.segmented_switch import SoftGlassSegmentedSwitch
from desktop_ui.theme_palette import current_palette
from desktop_ui.widgets import (
    AnimatedStatusPill, SoftGlassCard, SoftGlassConfirmDialog, SoftGlassModalDialog,
    button, card, label, page, section_header, set_pill, time_label,
)


class _QrSkeleton(QWidget):
    """Soft Glass skeleton placeholder while a pairing QR offer is created (A4 reduced/hidden safe)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = 0.0
        self.setMinimumSize(220, 220)
        self._loop = LoopChannel(1500.0, on_phase=self._on_phase, owner=self)

    def _on_phase(self, ph: float) -> None: self._phase = ph; self.update()
    def showEvent(self, event): super().showEvent(event); self._loop.start()
    def hideEvent(self, event): self._loop.stop(); super().hideEvent(event)
    def sizeHint(self) -> QSize: return QSize(260, 260)

    def paintEvent(self, event):
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(4.0, 4.0, self.width() - 8.0, self.height() - 8.0)
        base = QColor(241, 245, 252, 24) if p.dark else QColor(18, 28, 45, 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(base)
        painter.drawRoundedRect(r, 18.0, 18.0)
        if not prefers_reduced_motion() and self._loop.running:
            x = r.left() + (self._phase * 1.6 - 0.3) * r.width()
            grad = QLinearGradient(x - 60.0, r.top(), x + 60.0, r.bottom())
            hi = QColor(255, 255, 255, 24 if p.dark else 110)
            grad.setColorAt(0.0, QColor(255, 255, 255, 0))
            grad.setColorAt(0.5, hi)
            grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(grad)
            painter.drawRoundedRect(r, 18.0, 18.0)
        painter.end()


class PairingDialog(SoftGlassModalDialog):
    def __init__(self, parent, *, starting_monitoring: bool = False):
        super().__init__(parent, title="连接手机（添加设备）")
        self.resize(450, 640)
        self.layout = QVBoxLayout(self.canvas)
        self.layout.setContentsMargins(20, 18, 20, 18)
        self.layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(label("扫码连接手机", style="section"), stretch=1)
        header.addWidget(label("一次性有效", style="chip"))
        self.layout.addLayout(header)

        guide = QFrame()
        guide.setProperty("tile", True)
        guide_box = QVBoxLayout(guide)
        guide_box.setContentsMargins(12, 10, 12, 10)
        guide_box.setSpacing(5)
        guide_box.addWidget(label(
            "1. 在手机打开 AgentMonitor 点「连接电脑」（Android 17 先从系统列表选中这台电脑）", style="muted"))
        guide_box.addWidget(label("2. 点「打开相机扫码」，对准下方二维码扫描", style="muted"))
        guide_box.addWidget(label(
            "3. 在手机确认卡片上点「确认连接」；配对完成后此窗口会自动关闭，请勿提前关闭", style="muted"))
        self.layout.addWidget(guide)

        status_row = QHBoxLayout()
        initial_status = "◌ 正在开启监控并创建配对二维码…" if starting_monitoring else "◌ 正在创建配对二维码…"
        self.countdown = AnimatedStatusPill(initial_status, "neutral")
        self.countdown.setProperty("mono", True)
        status_row.addWidget(self.countdown)
        status_row.addStretch()
        self.layout.addLayout(status_row)

        self.qr_slot = QVBoxLayout()
        self.qr_slot.setContentsMargins(0, 0, 0, 0)
        self.qr_slot.addWidget(_QrSkeleton(self), stretch=1)
        self.layout.addLayout(self.qr_slot, stretch=1)

        self.close_btn = button("取消本次配对", self.reject)
        self.close_btn.setAutoDefault(False); self.close_btn.setDefault(False)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.layout.addWidget(self.close_btn); self.canvas.setFocus()
        self.timer = QTimer(self); self.timer.setInterval(250); self.timer.timeout.connect(self._tick)
        self.finished.connect(self.timer.stop)
        self.uri, self.expires = "", 0

    def showEvent(self, event):
        super().showEvent(event)
        if self.close_btn.hasFocus(): self.close_btn.clearFocus()
        if self.expires > 0 and not self.timer.isActive(): self.timer.start()

    def hideEvent(self, event): self.timer.stop(); super().hideEvent(event)

    def show_offer(self, offer):
        self.uri, self.expires = offer["uri"], offer["exp"]
        while self.qr_slot.count():
            old = self.qr_slot.takeAt(0).widget()
            if old is not None: old.hide(); old.setParent(None); old.deleteLater()
        self.qr_slot.addWidget(QrCodeWidget(self.uri), stretch=1)
        self._tick()
        if self.isVisible(): self.timer.start()

    def _tick(self):
        seconds = max(0, math.ceil(self.expires - time.time()))
        tone = "warn" if seconds <= 30 else "running"
        set_pill(self.countdown, f"剩余时间 {seconds // 60}:{seconds % 60:02d}", tone)
        if seconds == 0:
            self.reject()


class RemotePairingDialog(SoftGlassModalDialog):
    def __init__(self, parent, uri: str, *, origin: str | None = None):
        super().__init__(parent, title="扫码连接远程中继")
        self.uri = uri
        self.resize(450, 580)

        layout = QVBoxLayout(self.canvas)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(label("扫码连接远程中继", style="section"), stretch=1)
        header.addWidget(label("长期只读凭据", style="chip"))
        layout.addLayout(header)

        self.warn_banner = QLabel(
            "⚠ 此二维码包含长期只读凭据，请勿截图外传；在手机点「连接电脑 → 打开相机扫码」即可直连"
        )
        self.warn_banner.setTextFormat(Qt.TextFormat.PlainText)
        self.warn_banner.setWordWrap(True)
        self.warn_banner.setProperty("bannerTone", "warn")
        layout.addWidget(self.warn_banner)
        if origin:
            layout.addWidget(label(f"远程中继 · {origin}", style="caption", mono=True))

        layout.addWidget(QrCodeWidget(uri), stretch=1)

        self.close_btn = button("关闭", self.reject)
        self.close_btn.setAutoDefault(False); self.close_btn.setDefault(False)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        layout.addWidget(self.close_btn); self.canvas.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if self.close_btn.hasFocus(): self.close_btn.clearFocus()


class _PhoneRowCard(SoftGlassCard):
    """Reusable keyed card for a paired phone so 1.8s polling never kills focus or animations."""

    def __init__(self, phone_id: str, on_revoke, parent=None):
        super().__init__(elevated=False, parent=parent)
        self.phone_id = phone_id
        self._name = ""
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        row = QHBoxLayout()
        row.setSpacing(10)
        info = QVBoxLayout()
        info.setSpacing(3)
        self.name_label = label("", style="section")
        self.seen_label = label("", style="caption", mono=True)
        info.addWidget(self.name_label)
        info.addWidget(self.seen_label)
        row.addLayout(info, stretch=1)
        self.revoke_btn = SoftGlassButton("解除配对", danger=True)
        self.revoke_btn.clicked.connect(lambda: on_revoke(self.phone_id, self._name))
        row.addWidget(self.revoke_btn)
        box.addLayout(row)

    def update_data(self, phone: dict) -> None:
        self._name = phone.get("device_name") or "未命名手机"
        self.name_label.setText(self._name)
        self.seen_label.setText(f"最近连接 · {time_label(phone.get('last_seen_at'))}")
        self.revoke_btn.setAccessibleName(f"解除配对 · {self._name}")


class DevicesPage:
    def __init__(self, perform, submit, refresh_phones, configure_remote, report_error, on_toast=None):
        self.perform = perform
        self.submit = submit
        self.refresh_phones = refresh_phones
        self.configure_remote = configure_remote
        self.report_error = report_error
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self.dialog = None
        self._phones: list[dict] | None = None
        self._phone_rows: dict[str, _PhoneRowCard] = {}
        self._profiles = []
        self._active_profile = None
        self._monitoring = False
        self._status_mode = "lan"
        self._busy = False
        self._ready = True

        self.widget, layout = page("手机与连接", "扫码配对你的手机，并选择局域网或远程连接方式。", chip_text="局域网优先")

        hero, hero_box = card(elevated=True, spacing=10)
        hero_head = QHBoxLayout()
        self.hero_title = label("添加新手机", style="section")
        self.hero_chip = label("相机离线扫码", style="chip")
        hero_head.addWidget(self.hero_title, stretch=1)
        hero_head.addWidget(self.hero_chip)
        hero_box.addLayout(hero_head)
        self.hero_desc = label(
            "保持手机与电脑在同一局域网，点击下方按钮将自动开启监控并生成配对二维码。", style="muted")
        hero_box.addWidget(self.hero_desc)
        self.add = button("开启监控并连接手机", self.open_pairing, primary=True)
        hero_box.addWidget(self.add)
        layout.addWidget(hero)

        layout.addLayout(section_header("已配对的手机"))
        self.empty_card, empty_box = card(margins=(16, 14, 16, 14))
        empty_box.addWidget(label("暂无配对记录。", style="muted"))
        layout.addWidget(self.empty_card)

        self.rows = QVBoxLayout()
        self.rows.setSpacing(10)
        layout.addLayout(self.rows)

        layout.addLayout(section_header("连接方式"))
        net_card, net_box = card(spacing=10)
        self.mode, self.interface = SoftGlassSegmentedSwitch(), SoftGlassComboBox()
        self.mode.setAccessibleName("连接方式"); self.mode.activated.connect(self._switch_mode)
        self.interface.setAccessibleName("局域网网卡"); self.interface.activated.connect(self._switch_interface)
        for row_label, combo, after_note in (
            ("监控模式", self.mode, "电脑端局域网与远程中继为二选一投递；外出切 5G 前请先将此处切换为「远程中继」。"),
            ("局域网网卡", self.interface, ""),
        ):
            f = QFormLayout(); f.setHorizontalSpacing(14); f.setVerticalSpacing(10)
            f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            f.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            f.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            f.addRow(row_label, combo); net_box.addLayout(f)
            if after_note:
                self.mode_note = label(after_note, style="muted"); net_box.addWidget(self.mode_note)
        layout.addWidget(net_card)
        layout.addStretch()
        self.render_phones([])

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        allow = ready and not busy
        self.add.setEnabled(allow)
        self.mode.setEnabled(allow)
        self.interface.setEnabled(allow and self._effective_mode() != "remote")
        for row_card in self._phone_rows.values():
            row_card.revoke_btn.setEnabled(allow)

    def _current_active_record(self):
        return next((item for item in self._profiles if item["profile_id"] == self._active_profile), None)

    def _effective_mode(self):
        active = self._current_active_record()
        return (active.get("mode") if active else None) or self._status_mode or "lan"

    def render_status(self, data):
        self._monitoring = data.get("monitoring") is True
        if data.get("mode") in MODE_NAMES:
            self._status_mode = data["mode"]
        if data.get("active_profile_id"):
            self._active_profile = data["active_profile_id"]
        self._sync_hero()

    def _sync_hero(self):
        active = self._current_active_record()
        mode = self._effective_mode()
        if mode == "remote":
            self.hero_title.setText("扫码连接远程中继")
            self.hero_chip.setText("长期只读凭据")
            if active and active.get("has_viewer_token") is True:
                origin = active.get("endpoint")
                host_note = f"（{origin}）" if origin else ""
                self.hero_desc.setText(
                    f"生成当前远程中继{host_note}的只读配对二维码，在手机扫码即可跨局域网 / 4G / 5G 查看监控状态。")
                self.add.setText("生成远程配对二维码")
            else:
                self.hero_desc.setText(
                    "当前远程中继尚未保存只读查看凭据（amv_*），补充后即可在此直接生成手机配对二维码。")
                self.add.setText("前往设置补充查看凭据")
            self.interface.setEnabled(False)
            return
        self.hero_title.setText("添加新手机")
        self.hero_chip.setText("相机离线扫码")
        if self._monitoring:
            self.hero_desc.setText("保持电脑已开启监控、手机与电脑在同一局域网，点击下方按钮生成二维码给手机扫码。")
            self.add.setText("连接手机（添加设备）")
        else:
            self.hero_desc.setText("保持手机与电脑在同一局域网，点击下方按钮将自动开启监控并生成配对二维码。")
            self.add.setText("开启监控并连接手机")
        self.interface.setEnabled(self._ready and not self._busy)

    def render_phones(self, phones):
        visible = [dict(phone) for phone in phones if not phone.get("revoked_at")]
        if visible == self._phones:
            return
        self._phones = visible
        seen_ids = set()
        ordered: list[_PhoneRowCard] = []
        for phone in visible:
            pid = phone["phone_id"]
            seen_ids.add(pid)
            row_card = self._phone_rows.get(pid)
            if row_card is None:
                row_card = _PhoneRowCard(pid, self._confirm_revoke, parent=self.widget)
                row_card.revoke_btn.setEnabled(self._ready and not self._busy)
                self._phone_rows[pid] = row_card
                self.rows.addWidget(row_card)
            row_card.update_data(phone)
            row_card.show()
            ordered.append(row_card)

        for stale_id in [k for k in self._phone_rows if k not in seen_ids]:
            old = self._phone_rows.pop(stale_id)
            self.rows.removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()

        # Reorder only if sequence actually drifted
        cur_order = [self.rows.itemAt(i).widget() for i in range(self.rows.count())]
        if cur_order != ordered:
            for w in ordered:
                self.rows.removeWidget(w)
            for w in ordered:
                self.rows.addWidget(w)
        self.empty_card.setVisible(not visible)

    def update_offer(self, offer):
        dialog = self.dialog
        if isinstance(dialog, PairingDialog) and dialog.uri and (not offer or offer.get("uri") != dialog.uri):
            dialog.accept()

    def render_network(self, data):
        raw, selected = list(data.get("interfaces", [])), (data.get("selected_ip") or "")
        clean = [
            i for i in raw
            if not i.get("is_virtual") and not str(i.get("ip", "")).lower().startswith(("fe80:", "169.254."))
        ]
        shown = list(clean or raw)
        if selected and all(i.get("ip") != selected for i in shown):
            shown.extend(i for i in raw if i.get("ip") == selected)
        pref = next((i for i in shown if i.get("is_default") and not i.get("is_virtual")), None)
        entries = [(f"自动选择（当前 {pref['name']} · {pref['ip']}）" if pref else "自动选择", "")]
        for item in shown:
            suffix = " · 首选" if (pref and item is pref) else (" · 虚拟网卡" if item.get("is_virtual") else "")
            entries.append((f"{item['name']} · {item['ip']}{suffix}", item["ip"]))
        self._fill(self.interface, entries, selected)

    def render_profiles(self, data):
        self._active_profile = data.get("active_profile_id")
        self._profiles = [
            item for item in data.get("profiles", []) if item.get("mode") in MODE_NAMES and item.get("profile_id")
        ]
        entries = []
        for mode, name in MODE_NAMES.items():
            profiles = [item for item in self._profiles if item["mode"] == mode]
            for item in profiles:
                suffix = f" · {item['label']}" if item.get("label") else ""
                entries.append((name + suffix, item["profile_id"]))
            if mode == "remote" and not profiles:
                entries.append(("远程中继 · 前往设置", None))
        self._fill(self.mode, entries, self._active_profile)
        self._sync_hero()

    @staticmethod
    def _fill(combo, entries, active):
        current = [(combo.itemText(index), combo.itemData(index)) for index in range(combo.count())]
        with QSignalBlocker(combo):
            if current != entries:
                combo.clear()
                for text, value in entries:
                    combo.addItem(text, value)
            index = combo.findData(active) if active is not None else -1
            if combo.currentIndex() != index:
                combo.setCurrentIndex(index)

    def _switch_mode(self, index):
        profile = self.mode.itemData(index)
        if profile == self._active_profile:
            return
        if profile is None:
            with QSignalBlocker(self.mode):
                self.mode.setCurrentIndex(self.mode.findData(self._active_profile))
            self.configure_remote()
            return
        prev = self._active_profile
        def rollback(*_):
            with QSignalBlocker(self.mode):
                self.mode.setCurrentIndex(self.mode.findData(prev))
        self.perform(
            Endpoint.PROFILE_SWITCH, body={"profile_id": profile},
            on_success=lambda _: self._on_toast("已切换连接方式", tone="good"),
            on_error=rollback,
        )

    def _switch_interface(self, index):
        self.perform(Endpoint.INTERFACE, body={"ip": self.interface.itemData(index)})

    def _confirm_revoke(self, phone_id, name):
        decision = SoftGlassConfirmDialog(
            self.widget.window(), "解除配对",
            f"解除「{name}」的配对？这台手机需要重新配对才能查看监控状态。",
            confirm_text="解除配对", danger=True,
        )
        decision.finished.connect(lambda result: self._revoke(result, phone_id))
        decision.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        decision.open()

    def _revoke(self, result, phone_id):
        if result == QDialog.DialogCode.Accepted:
            self.perform(
                Endpoint.PHONE_REVOKE, item=phone_id,
                on_success=lambda _: self._on_toast("已解除手机配对", tone="good"),
            )

    def open_pairing(self):
        if self.dialog is not None:
            self.dialog.raise_()
            return
        if self._effective_mode() == "remote":
            active = self._current_active_record()
            if not active or active.get("has_viewer_token") is not True or not self._active_profile:
                self.configure_remote(focus_viewer=True)
                return
            self.perform(Endpoint.REMOTE_QR, item=self._active_profile, on_success=self._show_remote_qr)
            return

        need_start = not self._monitoring
        dialog = PairingDialog(self.widget.window(), starting_monitoring=need_start)
        self.dialog = dialog
        dialog.finished.connect(lambda _: self._cancel_pairing(dialog))
        dialog.open()
        if need_start:
            def after_start(_):
                if self.dialog is not dialog:
                    return
                self.perform(
                    Endpoint.PAIR_START,
                    on_success=lambda offer: self._show_offer(dialog, offer),
                    on_error=lambda *_: dialog.reject() if self.dialog is dialog else None,
                )
            self.perform(
                Endpoint.START, on_success=after_start,
                on_error=lambda *_: dialog.reject() if self.dialog is dialog else None,
            )
        else:
            self.perform(
                Endpoint.PAIR_START,
                on_success=lambda offer: self._show_offer(dialog, offer),
                on_error=lambda *_: dialog.reject() if self.dialog is dialog else None,
            )

    def _show_remote_qr(self, data):
        if self.dialog is not None or not isinstance(data.get("uri"), str): return
        dialog = RemotePairingDialog(self.widget.window(), data["uri"], origin=data.get("origin"))
        self.dialog = dialog
        dialog.finished.connect(lambda _: self._close_remote_dialog(dialog))
        dialog.open()

    def _close_remote_dialog(self, dialog):
        if self.dialog is dialog: self.dialog = None
        dialog.deleteLater()

    def _show_offer(self, dialog, offer):
        if self.dialog is not dialog: return
        if not isinstance(offer.get("uri"), str) or type(offer.get("exp")) is not int:
            dialog.reject(); return
        dialog.show_offer(offer)

    def _cancel_pairing(self, dialog):
        self.dialog = None
        def cancelled(result):
            if result.error: self.report_error(Endpoint.PAIR_CANCEL, result.error)
            self.refresh_phones()
        self.submit(Endpoint.PAIR_CANCEL, cancelled); dialog.deleteLater()
