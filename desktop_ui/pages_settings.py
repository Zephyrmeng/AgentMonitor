"""Desktop settings page with optimistic toggles, field shake validation, and Soft Glass dialogs."""
import sys

from PySide6.QtCore import QSignalBlocker, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QDialog, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit, QSizePolicy, QWidget,
)

from desktop_runtime.diagnostics import VERSION
from desktop_ui.controls import (
    AnimatedCopyButton, SoftGlassComboBox, SoftGlassSwitch, StatusButton,
)
from desktop_ui.control_settings_card import ControlSettingsSection
from desktop_ui.doctor_panel import DoctorPanel
from desktop_ui.file_actions import reveal_action_label, reveal_in_file_manager
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.motion import AnimatedBanner, AnimatedCollapsible
from desktop_ui.motion_engine import FieldShakeHelper
from desktop_ui.quota_settings_card import QuotaSettingsSection
from desktop_ui.widgets import (
    SoftGlassConfirmDialog, SoftGlassDisclosureHeader, button, card, diagnostic_text, label, page,
    section_header,
)

RELEASES = "https://github.com/Zephyrmeng/AgentMonitor/releases"
REMOTE_PROBE_ERRORS = {
    "The relay did not accept the collector credential for V1 events.":
        "连接测试未通过：远程中继拒绝了写入凭据，请核对写入凭据（amc_*）。",
    "The relay did not accept the viewer credential.":
        "连接测试未通过：远程中继拒绝了查看凭据，请核对只读查看凭据（amv_*）。",
    "Could not reach the relay. Verify the endpoint and HTTPS configuration.":
        "连接测试未通过：无法访问远程中继，请检查 HTTPS 地址、端口与证书配置。",
}


def _mark_invalid(field: QLineEdit, invalid: bool) -> None:
    if field.property("invalid") != invalid:
        field.setProperty("invalid", invalid)
        field.style().unpolish(field)
        field.style().polish(field)


def _configure_form(form: QFormLayout) -> None:
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(10)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


class SettingsPage:
    def __init__(
        self, perform, on_toggle_diagnostics=None, on_toast=None,
        on_reopen_onboarding=None, on_doctor_repaired=None,
        on_toggle_control=None, on_open_control_audit=None,
    ):
        self.perform = perform
        self._on_toggle_diagnostics = on_toggle_diagnostics or (lambda _: None)
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self._on_reopen_onboarding = on_reopen_onboarding or (lambda: None)
        self.widget, layout = page("设置", "管理桌面应用、远程自托管连接与维护诊断。", chip_text="桌面配置")
        self._settings = None
        self._active_profile_id = None
        self._remote_profile = None
        self._echoed_endpoint = ""
        self._just_saved_remote_id = None
        self._last_diag_path = ""
        self._write_controls: list[QWidget] = []

        self.feedback = AnimatedBanner(tone="info", parent=self.widget)
        layout.addWidget(self.feedback)

        layout.addLayout(section_header("桌面应用"))
        pref_card, pref_box = card(spacing=10)
        form = QFormLayout()
        _configure_form(form)
        self.autostart = SoftGlassSwitch("登录时启动 AgentMonitor")
        self.autostart.clicked.connect(self._save_autostart)
        self.theme = SoftGlassComboBox()
        for text, value in (("跟随系统", "system"), ("浅色", "light"), ("深色", "dark")):
            self.theme.addItem(text, value)
        self.theme.activated.connect(self._save_theme)
        self.display_name = QLineEdit()
        self.display_name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.display_name.setMinimumWidth(220)
        self.display_name.setMaxLength(80)
        self.display_name.textChanged.connect(lambda _: _mark_invalid(self.display_name, False))
        self._name_shake = FieldShakeHelper(self.display_name)
        form.addRow(self.autostart)
        form.addRow("外观主题", self.theme)
        name_wrap = QWidget()
        name_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        name_row = QHBoxLayout(name_wrap)
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(8)
        name_row.addWidget(self.display_name, stretch=1)
        self.save_name_btn = button("保存显示名称", self._save_name)
        name_row.addWidget(self.save_name_btn)
        form.addRow("电脑显示名称", name_wrap)
        pref_box.addLayout(form)
        guide_row = QHBoxLayout()
        guide_row.setContentsMargins(0, 2, 0, 0)
        guide_row.addWidget(label("需要回顾本地接入与手机配对步骤？", style="caption"), stretch=1)
        self.reopen_onboarding_btn = button("重新打开快速上手", self._on_reopen_onboarding)
        guide_row.addWidget(self.reopen_onboarding_btn)
        pref_box.addLayout(guide_row)
        layout.addWidget(pref_card)

        self.quota = QuotaSettingsSection(self.perform, parent_widget=self.widget, on_toast=self._on_toast)
        self.quota.attach_to(layout)
        self.control = ControlSettingsSection(
            on_toggle_control or (lambda *_: None), on_open_control_audit or (lambda: None),
            parent_widget=self.widget,
        )
        self.control.attach_to(layout)

        layout.addLayout(section_header("远程自托管", "进阶配置"))
        remote_card, remote_box = card(spacing=10)
        remote_box.addWidget(label("仅用于自建远程中继；同局域网配对请前往「手机与连接」扫码。", style="muted"))
        remote_form = QFormLayout()
        _configure_form(remote_form)
        self.endpoint = QLineEdit()
        self.endpoint.setPlaceholderText("https://relay.example.com")
        self.write_token = QLineEdit()
        self.viewer_token = QLineEdit()
        for fld in (self.endpoint, self.write_token, self.viewer_token):
            fld.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            fld.setMinimumWidth(220)
            fld.textChanged.connect(lambda _, f=fld: self._on_remote_field_edited(f))
        self._endpoint_shake = FieldShakeHelper(self.endpoint)
        self._write_shake = FieldShakeHelper(self.write_token)
        self._viewer_shake = FieldShakeHelper(self.viewer_token)
        for token in (self.write_token, self.viewer_token):
            token.setEchoMode(QLineEdit.EchoMode.Password)
            token.setInputMethodHints(Qt.InputMethodHint.ImhHiddenText | Qt.InputMethodHint.ImhSensitiveData)
        remote_form.addRow("服务地址", self.endpoint)
        remote_form.addRow("写入凭据", self.write_token)
        remote_form.addRow("查看凭据（选填）", self.viewer_token)
        remote_box.addLayout(remote_form)
        self.save_remote_btn = StatusButton("测试连接并保存", primary=True)
        self.save_remote_btn.clicked.connect(self._save_remote)
        remote_box.addWidget(self.save_remote_btn)
        self.remote_feedback = AnimatedBanner(tone="info", parent=self.widget)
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
        self.doctor = DoctorPanel(
            self.perform, on_toast=self._on_toast,
            on_repair_done=on_doctor_repaired, parent_widget=self.widget,
        )
        layout.addWidget(self.doctor.card)
        maint_card, maint_box = card(spacing=10)
        update_row = QHBoxLayout()
        update_row.setSpacing(8)
        self.check_updates_btn = button("检查更新", self.check_updates)
        self.open_releases_btn = button("打开 GitHub Releases", self.open_releases)
        update_row.addWidget(self.check_updates_btn, stretch=1)
        update_row.addWidget(self.open_releases_btn, stretch=1)
        maint_box.addLayout(update_row)
        self.release_status = AnimatedBanner(tone="info", parent=self.widget)
        maint_box.addWidget(self.release_status)
        self.export_btn = button("导出脱敏诊断包", self.export)
        maint_box.addWidget(self.export_btn)

        diag_wrap = QWidget()
        diag_row = QHBoxLayout(diag_wrap)
        diag_row.setContentsMargins(0, 0, 0, 0)
        diag_row.setSpacing(8)
        self.diagnostic_path = label("", mono=True)
        self.diagnostic_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.copy_diag_btn = AnimatedCopyButton(
            "复制路径", "✓ 已复制",
            lambda: QApplication.clipboard().setText(self._last_diag_path) if self._last_diag_path else None,
        )
        self.copy_diag_btn.hide()
        self.reveal_diag_btn = button(reveal_action_label(), self._reveal_diagnostic_bundle)
        self.reveal_diag_btn.hide()
        diag_row.addWidget(self.diagnostic_path, stretch=1)
        diag_row.addWidget(self.copy_diag_btn)
        diag_row.addWidget(self.reveal_diag_btn)
        self._diag_path_banner = AnimatedBanner(diag_wrap, parent=self.widget)
        maint_box.addWidget(self._diag_path_banner)

        self.drawer = SoftGlassDisclosureHeader("诊断信息 / Diagnostics")
        self.drawer.clicked.connect(self._on_toggle_diagnostics)
        maint_box.addWidget(self.drawer)
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setAccessibleName("诊断信息")
        self.diagnostics.setMaximumHeight(180)
        self.diag_collapse = AnimatedCollapsible(self.diagnostics, max_expanded_height=180, parent=self.widget)
        self.diag_collapse.progressChanged.connect(self.drawer.set_progress)
        maint_box.addWidget(self.diag_collapse)

        uninstall_note = (
            "卸载应用前，可在此一键清理已写入的 Agent 接入与开机自启配置。"
            if sys.platform == "win32"
            else "在 macOS 上，直接把应用移到废纸篓不会清理 Agent 接入。"
        )
        maint_box.addWidget(label(uninstall_note, style="muted"))
        self.cleanup_btn = button("卸载前清理接入与后台配置", self.cleanup, danger=True)
        maint_box.addWidget(self.cleanup_btn)
        layout.addWidget(maint_card)
        self.version_label = label(f"AgentMonitor v{VERSION} · 严格只读监控", style="caption", mono=True)
        layout.addWidget(self.version_label)
        layout.addStretch()

        self._write_controls = [
            self.autostart, self.theme, self.save_name_btn, self.save_remote_btn,
            self.switch_remote_btn, self.delete_remote_btn, self.check_updates_btn,
            self.export_btn, self.cleanup_btn,
        ]

    @property
    def loaded(self):
        return self._settings is not None

    def set_busy(self, busy: bool, ready: bool) -> None:
        allow = ready and not busy
        for ctrl in self._write_controls:
            ctrl.setEnabled(allow)
        self.quota.set_busy(busy, ready)
        self.doctor.set_busy(busy, ready)
        self.control.set_busy(busy, ready)

    def render_control_state(self, state: dict | None, *, handed_back_count: int = 0) -> None:
        self.control.render(state, handed_back_count=handed_back_count)

    def focus_control_section(self) -> None:
        self.control.toggle_switch.setFocus()

    def run_doctor_now(self) -> None:
        self.doctor.run_btn.setFocus()
        self.doctor.run_doctor()

    def _on_remote_field_edited(self, field: QLineEdit) -> None:
        _mark_invalid(field, False)
        if hasattr(self, "save_remote_btn") and self.save_remote_btn.status == "success":
            self.save_remote_btn.set_status("idle")

    def _set_feedback(self, text: str, *, tone: str = "info"):
        self.feedback.set_tone(tone)
        self.feedback.setText(text)
        self.feedback.set_shown(bool(text))

    def _set_remote_feedback(self, text: str, *, tone: str = "info"):
        self.remote_feedback.set_tone(tone)
        self.remote_feedback.setText(text)
        self.remote_feedback.set_shown(bool(text))

    def render(self, settings):
        self._settings = dict(settings)
        with QSignalBlocker(self.autostart), QSignalBlocker(self.theme):
            self.autostart.setChecked(settings.get("autostart") is True)
            index = self.theme.findData(settings.get("theme", "system"))
            self.theme.setCurrentIndex(max(0, index))
        if not self.display_name.isModified():
            self.display_name.setText(settings.get("display_name") or "")
        self.quota.render(settings)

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
        (self.viewer_token if focus_viewer and self.endpoint.text().strip() else self.endpoint).setFocus()

    def focus_quota_section(self):
        self.quota.online_enabled.setFocus()

    def _save_autostart(self):
        # Optimistic toggle (A5): keep new switch state, only rollback on IPC error.
        value = self.autostart.isChecked()
        prev = self._settings.get("autostart") is True if self._settings else not value
        def rollback(*_):
            with QSignalBlocker(self.autostart):
                self.autostart.setChecked(prev)
        self._save_setting(on_error=rollback, autostart=value)

    def _save_theme(self, index):
        selected = self.theme.itemData(index)
        prev = self._settings.get("theme", "system") if self._settings else "system"
        def rollback(*_):
            with QSignalBlocker(self.theme):
                self.theme.setCurrentIndex(max(0, self.theme.findData(prev)))
        self._save_setting(on_error=rollback, theme=selected)

    def _save_name(self):
        value = self.display_name.text().strip()
        if not 1 <= len(value) <= 40:
            _mark_invalid(self.display_name, True)
            self._name_shake.trigger()
            self._set_feedback("电脑显示名称须为 1 至 40 个字符。", tone="warn")
            return
        self._save_setting(display_name=value)

    def _save_setting(self, on_error=None, **setting):
        def saved(_):
            if "display_name" in setting:
                self.display_name.setModified(False)
            self._set_feedback("")
            self._on_toast("设置已保存", tone="good")
        self.perform(Endpoint.SAVE_SETTINGS, body=setting, on_success=saved, on_error=on_error)

    def _save_remote(self):
        endpoint = self.endpoint.text().strip()
        writer = self.write_token.text()
        viewer = self.viewer_token.text()
        if not endpoint or not writer:
            if not endpoint:
                _mark_invalid(self.endpoint, True)
                self._endpoint_shake.trigger()
            if not writer:
                _mark_invalid(self.write_token, True)
                self._write_shake.trigger()
            self._set_remote_feedback("请填写服务地址和写入凭据。", tone="warn")
            return
        if writer.lower().startswith(("amv_", "amv1-")) or (
            viewer and (viewer == writer or viewer.lower().startswith(("amc_", "amc1-")))
        ):
            _mark_invalid(self.write_token, True)
            self._write_shake.trigger()
            if viewer:
                _mark_invalid(self.viewer_token, True)
                self._viewer_shake.trigger()
            self._set_remote_feedback("凭据类型不匹配：写入凭据（amc_*）与只读查看凭据（amv_*）须区分填写且不可相同。", tone="error")
            return
        body = {"endpoint": endpoint, "write_token": writer}
        if viewer:
            body["viewer_token"] = viewer
        self.save_remote_btn.set_status("loading", "正在测试连接…")

        def saved(result):
            if result.get("ok") is not True:
                self.save_remote_btn.set_status("idle")
                detail = str(result.get("detail") or "")
                self._set_remote_feedback(
                    REMOTE_PROBE_ERRORS.get(detail, "连接测试未通过，请检查服务地址和凭据。"), tone="error"
                )
                return
            self.save_remote_btn.set_status("success", "已保存")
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
                self._set_remote_feedback("连接测试通过，远程配置已保存。可点击下方「立即切换为远程中继」。", tone="good")
            else:
                self.switch_remote_btn.hide()
                self._set_remote_feedback("连接测试通过，远程配置已更新。", tone="good")
            self._on_toast("远程配置已保存", tone="good")

        def failed(*args):
            self.save_remote_btn.set_status("idle")
            err = args[0] if args else None
            if getattr(err, "code", "") == "invalid_request":
                self._set_remote_feedback("服务地址或凭据格式无效：请填写 https:// 域名，并区分写入凭据与只读查看凭据。", tone="error")
            else:
                self._set_remote_feedback("连接测试失败，请查看窗口上方的提示。", tone="error")

        self.perform(Endpoint.REMOTE, body=body, on_success=saved, on_error=failed)

    def _switch_to_remote(self):
        target = self._just_saved_remote_id or (self._remote_profile or {}).get("profile_id")
        if not target:
            return
        def switched(_):
            self._just_saved_remote_id = None
            self.switch_remote_btn.hide()
            self._set_remote_feedback("已切换为远程中继。若已保存查看凭据，可在「手机与连接」生成配对二维码。", tone="good")
            self._on_toast("已切换为远程中继", tone="good")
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
            confirm_text="确认删除",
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
            self._set_remote_feedback("已删除远程中继配置，当前连接方式已安全切回局域网。", tone="info")
            self._on_toast("已删除远程配置", tone="info")
        self.perform(Endpoint.PROFILE_DELETE, item=profile_id, on_success=deleted)

    def _confirmed(self, title, message, action, *, confirm_text: str = "确认"):
        dialog = SoftGlassConfirmDialog(
            self.widget.window(), title, message, confirm_text=confirm_text, danger=True,
        )
        dialog.finished.connect(lambda result: action() if result == QDialog.DialogCode.Accepted else None)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def check_updates(self):
        self.perform(Endpoint.UPDATES, on_success=self._show_updates)

    def _show_updates(self, result):
        if result.get("update_available") is True:
            version = diagnostic_text(result.get("latest_version") or "")
            self.release_status.set_tone("info")
            self.release_status.setText(f"发现新版本 {version}。请在 GitHub Releases 查看。")
        elif result.get("latest_version"):
            self.release_status.set_tone("good")
            self.release_status.setText("当前已是最新版本。")
        else:
            self.release_status.set_tone("warn")
            self.release_status.setText("暂未确认最新版本，请查看 GitHub Releases。")
        self.release_status.set_shown(True)

    @staticmethod
    def open_releases():
        QDesktopServices.openUrl(QUrl(RELEASES))

    def _reveal_diagnostic_bundle(self):
        if self._last_diag_path:
            reveal_in_file_manager(self._last_diag_path)

    def export(self):
        def exported(result):
            if result.get("redacted") is True and result.get("path"):
                self._last_diag_path = str(result["path"])
                self.diagnostic_path.setText(f"脱敏诊断包已保存到\n{self._last_diag_path}")
                self.copy_diag_btn.show()
                self.reveal_diag_btn.show()
                self._on_toast("脱敏诊断包已导出", tone="good")
            else:
                self._last_diag_path = ""
                self.diagnostic_path.setText("无法确认脱敏诊断包已经导出。")
                self.copy_diag_btn.hide()
                self.reveal_diag_btn.hide()
            self._diag_path_banner.set_shown(True)
        self.perform(Endpoint.DIAGNOSTICS, on_success=exported)

    def cleanup(self):
        def do_cleanup():
            self.perform(Endpoint.CLEANUP, on_success=lambda _: self._set_feedback(
                "清理流程已完成，可在上方诊断信息中查看详情。", tone="good"))
        self._confirmed(
            "卸载前清理",
            "将移除已启用的 Agent 只读 Hook、自动还原 Claude Code 状态栏旁路（statusLine）、"
            "清除已保存的 Kimi 长效配额 Key 与登录自启项，并保留本地历史数据与备份。确认继续？",
            do_cleanup,
            confirm_text="确认清理",
        )
