"""Desktop settings page using Soft Glass grouped cards matching Android SettingsScreen."""
from PySide6.QtCore import QSignalBlocker, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFormLayout, QHBoxLayout, QLineEdit, QMessageBox, QPlainTextEdit,
)

from desktop_ui.controls import SoftGlassComboBox, SoftGlassSwitch
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.motion import AnimatedCollapsible
from desktop_ui.widgets import button, card, diagnostic_text, label, page, section_header


RELEASES = "https://github.com/Zephyrmeng/AgentMonitor/releases"
REMOTE_PROBE_ERRORS = {
    "The relay did not accept the collector credential for V1 events.":
        "连接测试未通过：远程中继拒绝了写入凭据，请核对写入凭据（amc_*）。",
    "The relay did not accept the viewer credential.":
        "连接测试未通过：远程中继拒绝了查看凭据，请核对只读查看凭据（amv_*）。",
    "Could not reach the relay. Verify the endpoint and HTTPS configuration.":
        "连接测试未通过：无法访问远程中继，请检查 HTTPS 地址、端口与证书配置。",
}


class SettingsPage:
    def __init__(self, perform, on_toggle_diagnostics=None):
        self.perform = perform
        self._on_toggle_diagnostics = on_toggle_diagnostics or (lambda _: None)
        self.widget, layout = page("设置", "管理桌面应用、远程自托管连接与维护诊断。", chip_text="桌面配置")
        self._settings = None
        self._active_profile_id = None
        self._remote_profile = None
        self._echoed_endpoint = ""
        self._just_saved_remote_id = None
        self.feedback = label("", style="muted")
        self.feedback.hide()
        layout.addWidget(self.feedback)

        layout.addLayout(section_header("桌面应用"))
        pref_card, pref_box = card(spacing=10)
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        self.autostart = SoftGlassSwitch("登录时启动 AgentMonitor")
        self.autostart.clicked.connect(self._save_autostart)
        self.theme = SoftGlassComboBox()
        for text, value in (("跟随系统", "system"), ("浅色", "light"), ("深色", "dark")):
            self.theme.addItem(text, value)
        self.theme.activated.connect(self._save_theme)
        self.display_name = QLineEdit()
        self.display_name.setMaxLength(80)
        form.addRow(self.autostart)
        form.addRow("外观主题", self.theme)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(self.display_name, stretch=1)
        name_row.addWidget(button("保存显示名称", self._save_name))
        form.addRow("电脑显示名称", name_row)
        pref_box.addLayout(form)
        layout.addWidget(pref_card)

        layout.addLayout(section_header("远程自托管", "进阶配置"))
        remote_card, remote_box = card(spacing=10)
        remote_box.addWidget(label("仅用于自建远程中继；同局域网配对请前往「手机与连接」扫码。", style="muted"))
        remote_form = QFormLayout()
        remote_form.setHorizontalSpacing(14)
        remote_form.setVerticalSpacing(10)
        self.endpoint = QLineEdit()
        self.endpoint.setPlaceholderText("https://relay.example.com")
        self.write_token = QLineEdit()
        self.viewer_token = QLineEdit()
        for token in (self.write_token, self.viewer_token):
            token.setEchoMode(QLineEdit.EchoMode.Password)
            token.setInputMethodHints(Qt.InputMethodHint.ImhHiddenText | Qt.InputMethodHint.ImhSensitiveData)
        remote_form.addRow("服务地址", self.endpoint)
        remote_form.addRow("写入凭据", self.write_token)
        remote_form.addRow("查看凭据（选填）", self.viewer_token)
        remote_box.addLayout(remote_form)
        remote_box.addWidget(button("测试连接并保存", self._save_remote, primary=True))
        self.remote_feedback = label("", style="muted")
        self.remote_feedback.hide()
        remote_box.addWidget(self.remote_feedback)

        remote_actions = QHBoxLayout()
        remote_actions.setSpacing(8)
        self.switch_remote_btn = button("立即切换为远程中继", self._switch_to_remote)
        self.switch_remote_btn.hide()
        self.delete_remote_btn = button("删除此远程配置", self._confirm_delete_remote, danger=True)
        self.delete_remote_btn.hide()
        remote_actions.addWidget(self.switch_remote_btn)
        remote_actions.addWidget(self.delete_remote_btn)
        remote_actions.addStretch()
        remote_box.addLayout(remote_actions)
        layout.addWidget(remote_card)

        layout.addLayout(section_header("维护与诊断"))
        maint_card, maint_box = card(spacing=10)
        update_row = QHBoxLayout()
        update_row.setSpacing(8)
        update_row.addWidget(button("检查更新", self.check_updates), stretch=1)
        update_row.addWidget(button("打开 GitHub Releases", self.open_releases), stretch=1)
        maint_box.addLayout(update_row)
        self.release_status = label("", style="muted")
        self.release_status.hide()
        maint_box.addWidget(self.release_status)
        maint_box.addWidget(button("导出脱敏诊断包", self.export))
        self.diagnostic_path = label("", mono=True)
        self.diagnostic_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.diagnostic_path.hide()
        maint_box.addWidget(self.diagnostic_path)

        self.drawer = button("▸ 诊断信息 / Diagnostics", self._on_toggle_diagnostics)
        self.drawer.setProperty("drawer", True)
        self.drawer.setCheckable(True)
        maint_box.addWidget(self.drawer)
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setAccessibleName("诊断信息")
        self.diagnostics.setMaximumHeight(180)
        self.diag_collapse = AnimatedCollapsible(self.diagnostics, max_expanded_height=180, parent=self.widget)
        maint_box.addWidget(self.diag_collapse)

        maint_box.addWidget(label("在 macOS 上，直接把应用移到废纸篓不会清理 Agent 接入。", style="muted"))
        maint_box.addWidget(button("卸载前清理接入与后台配置", self.cleanup, danger=True))
        layout.addWidget(maint_card)
        layout.addStretch()

    @property
    def loaded(self):
        return self._settings is not None

    def _set_feedback(self, text: str):
        self.feedback.setText(text)
        self.feedback.setVisible(bool(text))

    def _set_remote_feedback(self, text: str):
        self.remote_feedback.setText(text)
        self.remote_feedback.setVisible(bool(text))

    def render(self, settings):
        self._settings = settings
        with QSignalBlocker(self.autostart), QSignalBlocker(self.theme):
            self.autostart.setChecked(settings.get("autostart") is True)
            index = self.theme.findData(settings.get("theme", "system"))
            self.theme.setCurrentIndex(max(0, index))
        if not self.display_name.isModified():
            self.display_name.setText(settings.get("display_name") or "")

    def render_profiles(self, data):
        self._active_profile_id = data.get("active_profile_id")
        remotes = [item for item in data.get("profiles", []) if item.get("mode") == "remote" and item.get("profile_id")]
        active_remote = next((item for item in remotes if item["profile_id"] == self._active_profile_id), None)
        chosen = active_remote or (
            next((item for item in remotes if item["profile_id"] == self._just_saved_remote_id), None)
            if self._just_saved_remote_id else None
        ) or (remotes[0] if remotes else None)
        self._remote_profile = chosen
        if chosen and not self.endpoint.hasFocus() and not self.endpoint.isModified():
            saved_origin = chosen.get("endpoint") or ""
            if not self.endpoint.text().strip() or self.endpoint.text().strip() == self._echoed_endpoint:
                self.endpoint.setText(saved_origin)
                self._echoed_endpoint = saved_origin
        self.delete_remote_btn.setVisible(chosen is not None)
        target_switch = self._just_saved_remote_id or (chosen["profile_id"] if chosen else None)
        self.switch_remote_btn.setVisible(
            bool(self._just_saved_remote_id and target_switch and target_switch != self._active_profile_id)
        )

    def focus_remote_form(self, *, focus_viewer: bool = False):
        if focus_viewer and self.endpoint.text().strip():
            self.viewer_token.setFocus()
        else:
            self.endpoint.setFocus()

    def _save_autostart(self):
        value = self.autostart.isChecked()
        if self._settings is not None:
            self.render(self._settings)
        self._save_setting(autostart=value)

    def _save_theme(self, index):
        selected = self.theme.itemData(index)
        if self._settings is not None:
            self.render(self._settings)
        self._save_setting(theme=selected)

    def _save_name(self):
        value = self.display_name.text().strip()
        if not 1 <= len(value) <= 40:
            self._set_feedback("电脑显示名称须为 1 至 40 个字符。")
            return
        self._save_setting(display_name=value)

    def _save_setting(self, **setting):
        def saved(_):
            if "display_name" in setting:
                self.display_name.setModified(False)
            self._set_feedback("设置已保存。")
        self.perform(Endpoint.SAVE_SETTINGS, body=setting, on_success=saved)

    def _save_remote(self):
        endpoint = self.endpoint.text().strip()
        writer = self.write_token.text()
        viewer = self.viewer_token.text()
        if not endpoint or not writer:
            self._set_remote_feedback("请填写服务地址和写入凭据。")
            return
        if writer.lower().startswith(("amv_", "amv1-")) or (
            viewer and (viewer == writer or viewer.lower().startswith(("amc_", "amc1-")))
        ):
            self._set_remote_feedback("凭据类型不匹配：写入凭据（amc_*）与只读查看凭据（amv_*）须区分填写且不可相同。")
            return
        body = {"endpoint": endpoint, "write_token": writer}
        if viewer:
            body["viewer_token"] = viewer

        def saved(result):
            if result.get("ok") is not True:
                detail = str(result.get("detail") or "")
                self._set_remote_feedback(
                    REMOTE_PROBE_ERRORS.get(detail, "连接测试未通过，请检查服务地址和凭据。")
                )
                return
            saved_id = result.get("profile_id")
            self._just_saved_remote_id = saved_id
            self._echoed_endpoint = endpoint
            if saved_id and self._remote_profile is None:
                self._remote_profile = {"profile_id": saved_id, "endpoint": endpoint}
            self.endpoint.setModified(False)
            self.write_token.clear()
            self.viewer_token.clear()
            self.delete_remote_btn.setVisible(bool(saved_id))
            if saved_id and saved_id != self._active_profile_id:
                self.switch_remote_btn.show()
                self._set_remote_feedback("连接测试通过，远程配置已保存。可点击下方「立即切换为远程中继」。")
            else:
                self.switch_remote_btn.hide()
                self._set_remote_feedback("连接测试通过，远程配置已更新。")

        def failed(*args):
            err = args[0] if args else None
            if getattr(err, "code", "") == "invalid_request":
                self._set_remote_feedback("服务地址或凭据格式无效：请填写 https:// 域名，并区分写入凭据与只读查看凭据。")
            else:
                self._set_remote_feedback("连接测试失败，请查看窗口上方的提示。")

        self.perform(Endpoint.REMOTE, body=body, on_success=saved, on_error=failed)

    def _switch_to_remote(self):
        target = self._just_saved_remote_id or (self._remote_profile or {}).get("profile_id")
        if not target:
            return

        def switched(_):
            self._just_saved_remote_id = None
            self.switch_remote_btn.hide()
            self._set_remote_feedback("已切换为远程中继。若已保存查看凭据，可在「手机与连接」生成配对二维码。")

        self.perform(Endpoint.PROFILE_SWITCH, body={"profile_id": target}, on_success=switched)

    def _confirm_delete_remote(self):
        target = (self._remote_profile or {}).get("profile_id")
        if not target:
            return
        origin = (self._remote_profile or {}).get("endpoint") or "当前远程中继"
        self._confirmed(
            "删除此远程配置",
            f"确认删除「{origin}」的远程配置与本地保存的凭据？若当前正在使用远程中继，将自动停止远程投递并切回局域网模式。",
            lambda: self._delete_remote(target),
        )

    def _delete_remote(self, profile_id: str):
        def deleted(_):
            self._just_saved_remote_id = None
            self._remote_profile = None
            self._echoed_endpoint = ""
            self.endpoint.setModified(False)
            self.endpoint.clear()
            self.switch_remote_btn.hide()
            self.delete_remote_btn.hide()
            self._set_remote_feedback("已删除远程中继配置，当前连接方式已安全切回局域网。")

        self.perform(Endpoint.PROFILE_DELETE, item=profile_id, on_success=deleted)

    def _confirmed(self, title, message, action):
        dialog = QMessageBox(self.widget)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setWindowTitle(title)
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        dialog.finished.connect(lambda result: action() if result == QMessageBox.StandardButton.Yes else None)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def check_updates(self):
        self.perform(Endpoint.UPDATES, on_success=self._show_updates)

    def _show_updates(self, result):
        if result.get("update_available") is True:
            version = diagnostic_text(result.get("latest_version") or "")
            self.release_status.setText(f"发现新版本 {version}。请在 GitHub Releases 查看。")
        elif result.get("latest_version"):
            self.release_status.setText("当前已是最新版本。")
        else:
            self.release_status.setText("暂未确认最新版本，请查看 GitHub Releases。")
        self.release_status.show()

    @staticmethod
    def open_releases():
        QDesktopServices.openUrl(QUrl(RELEASES))

    def export(self):
        def exported(result):
            self.diagnostic_path.setText(
                f"脱敏诊断包已保存到\n{result['path']}" if result.get("redacted") is True and result.get("path")
                else "无法确认脱敏诊断包已经导出。")
            self.diagnostic_path.show()
        self.perform(Endpoint.DIAGNOSTICS, on_success=exported)

    def cleanup(self):
        def cleanup():
            self.perform(Endpoint.CLEANUP, on_success=lambda _: self._set_feedback(
                "清理流程已完成，可在上方诊断信息中查看详情。"))
        self._confirmed("卸载前清理", "移除 Agent 接入和登录后台配置，并保留本地数据。确认继续？", cleanup)
