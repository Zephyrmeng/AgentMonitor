"""Phone pairing, QR dialog, and LAN/remote profile selector with Soft Glass styling."""
from functools import partial
import math
import time

from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QFrame, QHBoxLayout, QMessageBox, QVBoxLayout,
)

from desktop_ui.ipc_transport import Endpoint
from desktop_ui.controls import SoftGlassComboBox
from desktop_ui.motion import AmbientCanvasWidget
from desktop_ui.pages_status import MODE_NAMES
from desktop_ui.qr_widget import QrCodeWidget
from desktop_ui.widgets import button, card, label, page, section_header, set_pill, time_label


class PairingDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("连接手机（添加设备）")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(440, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        canvas = AmbientCanvasWidget(self)
        outer.addWidget(canvas)

        self.layout = QVBoxLayout(canvas)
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
        guide_box.setSpacing(4)
        guide_box.addWidget(label("1. 在手机打开 Agent Monitor 点「连接电脑」（Android 17 先从系统列表选中这台电脑）", style="muted"))
        guide_box.addWidget(label("2. 点「打开相机扫码」，直接扫描下方二维码即可完成配对", style="muted"))
        self.layout.addWidget(guide)

        status_row = QHBoxLayout()
        self.countdown = label("◌ 正在创建配对二维码…", style="pill")
        set_pill(self.countdown, "◌ 正在创建配对二维码…", "neutral")
        status_row.addWidget(self.countdown)
        status_row.addStretch()
        self.layout.addLayout(status_row)

        self.qr_slot = QVBoxLayout()
        self.qr_slot.setContentsMargins(0, 0, 0, 0)
        self.layout.addLayout(self.qr_slot, stretch=1)

        close_btn = button("关闭", self.reject)
        close_btn.setAutoDefault(False)
        close_btn.setDefault(False)
        self.layout.addWidget(close_btn)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._tick)
        self.finished.connect(self.timer.stop)
        self.uri = ""
        self.expires = 0

    def show_offer(self, offer):
        self.uri = offer["uri"]
        self.expires = offer["exp"]
        while self.qr_slot.count():
            old = self.qr_slot.takeAt(0).widget()
            if old is not None:
                old.hide()
                old.setParent(None)
                old.deleteLater()
        self.qr_slot.addWidget(QrCodeWidget(self.uri), stretch=1)
        self._tick()
        if self.isVisible():
            self.timer.start()

    def _tick(self):
        seconds = max(0, math.ceil(self.expires - time.time()))
        tone = "warn" if seconds <= 30 else "running"
        set_pill(self.countdown, f"剩余时间 {seconds // 60}:{seconds % 60:02d}", tone)
        if seconds == 0:
            self.reject()


class DevicesPage:
    def __init__(self, perform, submit, refresh_phones, configure_remote, report_error):
        self.perform = perform
        self.submit = submit
        self.refresh_phones = refresh_phones
        self.configure_remote = configure_remote
        self.report_error = report_error
        self.dialog = None
        self._phones = None
        self._profiles = []
        self._active_profile = None

        self.widget, layout = page("手机与连接", "扫码配对你的手机，并选择局域网或远程连接方式。", chip_text="局域网优先")

        hero, hero_box = card(elevated=True, spacing=10)
        hero_head = QHBoxLayout()
        hero_head.addWidget(label("添加新手机", style="section"), stretch=1)
        hero_head.addWidget(label("相机离线扫码", style="chip"))
        hero_box.addLayout(hero_head)
        hero_box.addWidget(label("保持电脑已开启监控、手机与电脑在同一局域网，点击下方按钮生成二维码给手机扫码。", style="muted"))
        self.add = button("连接手机（添加设备）", self.open_pairing, primary=True)
        hero_box.addWidget(self.add)
        layout.addWidget(hero)

        layout.addLayout(section_header("已配对的手机"))
        self.rows = QVBoxLayout()
        self.rows.setSpacing(10)
        layout.addLayout(self.rows)

        layout.addLayout(section_header("连接方式"))
        net_card, net_box = card(spacing=10)
        choices = QFormLayout()
        choices.setHorizontalSpacing(14)
        choices.setVerticalSpacing(10)
        self.mode = SoftGlassComboBox()
        self.mode.setAccessibleName("连接方式")
        self.mode.activated.connect(self._switch_mode)
        self.interface = SoftGlassComboBox()
        self.interface.setAccessibleName("局域网网卡")
        self.interface.activated.connect(self._switch_interface)
        choices.addRow("监控模式", self.mode)
        choices.addRow("局域网网卡", self.interface)
        net_box.addLayout(choices)
        layout.addWidget(net_card)
        layout.addStretch()
        self.render_phones([])

    def render_phones(self, phones):
        visible = [phone for phone in phones if not phone.get("revoked_at")]
        if visible == self._phones:
            return
        self._phones = visible
        while self.rows.count():
            old = self.rows.takeAt(0).widget()
            if old is not None:
                old.hide()
                old.setParent(None)
                old.deleteLater()
        if not visible:
            empty_card, empty_box = card(margins=(16, 14, 16, 14))
            empty_box.addWidget(label("暂无配对记录。", style="muted"))
            self.rows.addWidget(empty_card)
        for phone in visible:
            name = phone.get("device_name") or "未命名手机"
            item_card, item_box = card(margins=(16, 12, 16, 12))
            row = QHBoxLayout()
            row.setSpacing(10)
            info = QVBoxLayout()
            info.setSpacing(3)
            info.addWidget(label(name, style="section"))
            info.addWidget(label(f"最近连接 · {time_label(phone.get('last_seen_at'))}", style="caption", mono=True))
            row.addLayout(info, stretch=1)
            revoke = button("解除配对", partial(self._confirm_revoke, phone["phone_id"], name), danger=True)
            revoke.setAccessibleName(f"解除配对 · {name}")
            row.addWidget(revoke)
            item_box.addLayout(row)
            self.rows.addWidget(item_card)

    def update_offer(self, offer):
        dialog = self.dialog
        if dialog is not None and dialog.uri and (not offer or offer.get("uri") != dialog.uri):
            dialog.accept()

    def render_network(self, data):
        entries = [("自动选择", "")]
        for item in data.get("interfaces", []):
            suffix = " · 首选" if item.get("is_default") else " · 虚拟网卡" if item.get("is_virtual") else ""
            entries.append((f"{item['name']} · {item['ip']}{suffix}", item["ip"]))
        self._fill(self.interface, entries, data.get("selected_ip") or "")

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
        active = next((item for item in self._profiles if item["profile_id"] == self._active_profile), {})
        self.interface.setEnabled(active.get("mode") == "lan")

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
        self.mode.setCurrentIndex(self.mode.findData(self._active_profile))
        if profile is None:
            self.configure_remote()
        else:
            self.perform(Endpoint.PROFILE_SWITCH, body={"profile_id": profile})

    def _switch_interface(self, index):
        self.perform(Endpoint.INTERFACE, body={"ip": self.interface.itemData(index)})

    def _confirm_revoke(self, phone_id, name):
        decision = QMessageBox(self.widget)
        decision.setTextFormat(Qt.TextFormat.PlainText)
        decision.setWindowTitle("解除配对")
        decision.setText(f"解除「{name}」的配对？这台手机需要重新配对才能查看监控状态。")
        decision.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        decision.setDefaultButton(QMessageBox.StandardButton.Cancel)
        decision.finished.connect(lambda result: self._revoke(result, phone_id))
        decision.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        decision.open()

    def _revoke(self, result, phone_id):
        if result == QMessageBox.StandardButton.Yes:
            self.perform(Endpoint.PHONE_REVOKE, item=phone_id)

    def open_pairing(self):
        if self.dialog is not None:
            self.dialog.raise_()
            return
        dialog = PairingDialog(self.widget.window())
        self.dialog = dialog
        dialog.finished.connect(lambda _: self._cancel_pairing(dialog))
        dialog.open()
        self.perform(Endpoint.PAIR_START, on_success=lambda offer: self._show_offer(dialog, offer),
                     on_error=lambda: dialog.reject() if self.dialog is dialog else None)

    def _show_offer(self, dialog, offer):
        if self.dialog is not dialog:
            return
        if not isinstance(offer.get("uri"), str) or type(offer.get("exp")) is not int:
            dialog.reject()
            return
        dialog.show_offer(offer)

    def _cancel_pairing(self, dialog):
        self.dialog = None
        # Serial IPC guarantees cancel follows start, even if closed while creating the offer.
        def cancelled(result):
            if result.error:
                self.report_error(Endpoint.PAIR_CANCEL, result.error)
            self.refresh_phones()

        self.submit(Endpoint.PAIR_CANCEL, cancelled)
        dialog.deleteLater()
