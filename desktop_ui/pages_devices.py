from functools import partial
import math
import time

from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout, QMessageBox, QVBoxLayout

from desktop_ui.ipc_transport import Endpoint
from desktop_ui.pages_status import MODE_NAMES
from desktop_ui.qr_widget import QrCodeWidget
from desktop_ui.widgets import button, label, page, time_label


class PairingDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("连接手机（添加设备）")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(400, 440)
        self.layout = QVBoxLayout(self)
        self.layout.addWidget(label("在手机上打开 Agent Monitor，用「连接电脑」扫描二维码。"))
        self.countdown = label("正在创建配对二维码…", style="muted")
        self.layout.addWidget(self.countdown)
        self.layout.addWidget(button("关闭", self.reject))
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._tick)
        self.finished.connect(self.timer.stop)
        self.uri = ""
        self.expires = 0

    def show_offer(self, offer):
        self.uri = offer["uri"]
        self.expires = offer["exp"]
        self.layout.insertWidget(2, QrCodeWidget(self.uri), stretch=1)
        self._tick()
        if self.isVisible():
            self.timer.start()

    def _tick(self):
        seconds = max(0, math.ceil(self.expires - time.time()))
        self.countdown.setText(f"剩余时间 {seconds // 60}:{seconds % 60:02d}")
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
        self.widget, layout = page("手机与连接", "配对自己的手机，并选择手机使用的连接方式。")
        self.add = button("连接手机（添加设备）", self.open_pairing, primary=True)
        layout.addWidget(self.add)
        layout.addWidget(label("已配对的手机", style="section"))
        self.rows = QVBoxLayout()
        layout.addLayout(self.rows)

        layout.addWidget(label("连接方式", style="section"))
        choices = QFormLayout()
        self.mode = QComboBox()
        self.mode.setAccessibleName("连接方式")
        self.mode.activated.connect(self._switch_mode)
        self.interface = QComboBox()
        self.interface.setAccessibleName("局域网网卡")
        self.interface.activated.connect(self._switch_interface)
        choices.addRow("监控模式", self.mode)
        choices.addRow("局域网网卡", self.interface)
        layout.addLayout(choices)
        layout.addStretch()
        self.render_phones([])

    def render_phones(self, phones):
        visible = [phone for phone in phones if not phone.get("revoked_at")]
        if visible == self._phones:
            return
        self._phones = visible
        while self.rows.count():
            self.rows.takeAt(0).widget().deleteLater()
        if not visible:
            self.rows.addWidget(label("暂无配对记录。", style="muted"))
        for phone in visible:
            name = phone.get("device_name") or "未命名手机"
            card = QFrame()
            card.setProperty("card", True)
            row = QHBoxLayout(card)
            row.addWidget(label(f"{name}\n最近连接 · {time_label(phone.get('last_seen_at'))}"), stretch=1)
            revoke = button("解除配对", partial(self._confirm_revoke, phone["phone_id"], name))
            revoke.setAccessibleName(f"解除配对 · {name}")
            row.addWidget(revoke)
            self.rows.addWidget(card)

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
