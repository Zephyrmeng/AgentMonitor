from PySide6.QtCore import QSignalBlocker, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QLineEdit, QMessageBox, QVBoxLayout,
)

from desktop_ui.ipc_transport import Endpoint
from desktop_ui.widgets import button, diagnostic_text, label, page


RELEASES = "https://github.com/Zephyrmeng/AgentMonitor/releases"


class SettingsPage:
    def __init__(self, perform):
        self.perform = perform
        self.widget, layout = page("设置", "管理桌面应用、连接配置和旧安装。")
        self._settings = None
        self._plan = None
        self._migration_id = None
        self.feedback = label("", style="muted")
        layout.addWidget(self.feedback)

        preferences = QGroupBox("桌面应用")
        form = QFormLayout(preferences)
        self.autostart = QCheckBox("登录时启动 AgentMonitor")
        self.autostart.clicked.connect(self._save_autostart)
        self.theme = QComboBox()
        for text, value in (("跟随系统", "system"), ("浅色", "light"), ("深色", "dark")):
            self.theme.addItem(text, value)
        self.theme.activated.connect(self._save_theme)
        self.display_name = QLineEdit()
        self.display_name.setMaxLength(80)
        form.addRow(self.autostart)
        form.addRow("外观主题", self.theme)
        form.addRow("电脑显示名称", self.display_name)
        form.addRow(button("保存显示名称", self._save_name))
        layout.addWidget(preferences)

        remote = QGroupBox("远程自托管 · 进阶配置")
        form = QFormLayout(remote)
        self.endpoint = QLineEdit()
        self.endpoint.setPlaceholderText("https://")
        self.write_token = QLineEdit()
        self.viewer_token = QLineEdit()
        for token in (self.write_token, self.viewer_token):
            token.setEchoMode(QLineEdit.EchoMode.Password)
            token.setInputMethodHints(Qt.InputMethodHint.ImhHiddenText | Qt.InputMethodHint.ImhSensitiveData)
        form.addRow("服务地址", self.endpoint)
        form.addRow("写入凭据", self.write_token)
        form.addRow("查看凭据（选填）", self.viewer_token)
        form.addRow(button("测试连接并保存", self._save_remote))
        self.remote_feedback = label("", style="muted")
        form.addRow(self.remote_feedback)
        layout.addWidget(remote)

        migration = QGroupBox("迁移旧的手工安装")
        migration_box = QVBoxLayout(migration)
        self.migration_status = label("先检测旧安装，再预览计划。迁移会先保存备份。", style="muted")
        migration_box.addWidget(self.migration_status)
        migration_box.addWidget(button("检测旧安装", self.detect))
        self.preview = button("预览计划", self.plan)
        self.apply = button("备份并迁移", self.migrate)
        for control in (self.preview, self.apply):
            control.setEnabled(False)
            migration_box.addWidget(control)
        migration_box.addWidget(button("回滚迁移", self.rollback))
        layout.addWidget(migration)

        maintenance = QGroupBox("维护")
        maintenance_box = QVBoxLayout(maintenance)
        maintenance_box.addWidget(button("检查更新", self.check_updates))
        self.release_status = label("", style="muted")
        maintenance_box.addWidget(self.release_status)
        maintenance_box.addWidget(button("打开 GitHub Releases", self.open_releases))
        maintenance_box.addWidget(button("导出脱敏诊断包", self.export))
        self.diagnostic_path = label("")
        self.diagnostic_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        maintenance_box.addWidget(self.diagnostic_path)
        maintenance_box.addWidget(label("在 macOS 上，直接把应用移到废纸篓不会清理 Agent 接入。", style="muted"))
        maintenance_box.addWidget(button("卸载前清理接入与后台配置", self.cleanup))
        layout.addWidget(maintenance)
        layout.addStretch()

    @property
    def loaded(self):
        return self._settings is not None

    def render(self, settings):
        self._settings = settings
        with QSignalBlocker(self.autostart), QSignalBlocker(self.theme):
            self.autostart.setChecked(settings.get("autostart") is True)
            index = self.theme.findData(settings.get("theme", "system"))
            self.theme.setCurrentIndex(max(0, index))
        if not self.display_name.isModified():
            self.display_name.setText(settings.get("display_name") or "")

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
            self.feedback.setText("电脑显示名称须为 1 至 40 个字符。")
            return
        self._save_setting(display_name=value)

    def _save_setting(self, **setting):
        def saved(_):
            if "display_name" in setting:
                self.display_name.setModified(False)
            self.feedback.setText("设置已保存。")
        self.perform(Endpoint.SAVE_SETTINGS, body=setting, on_success=saved)

    def _save_remote(self):
        body = {"endpoint": self.endpoint.text().strip(), "write_token": self.write_token.text()}
        if not body["endpoint"] or not body["write_token"]:
            self.remote_feedback.setText("请填写服务地址和写入凭据。")
            return
        if self.viewer_token.text():
            body["viewer_token"] = self.viewer_token.text()

        def saved(result):
            if result.get("ok") is not True:
                self.remote_feedback.setText("连接测试未通过，请检查地址和凭据。")
                return
            self.remote_feedback.setText("连接测试通过，配置已保存。可在「手机与连接」中切换。")
            self.write_token.clear()
            self.viewer_token.clear()

        self.perform(Endpoint.REMOTE, body=body, on_success=saved,
                     on_error=lambda: self.remote_feedback.setText("连接测试失败，请查看窗口上方的提示。"))

    def detect(self):
        def detected(result):
            self._plan = None
            migration = result.get("migration")
            if isinstance(migration, dict):
                self._migration_id = migration.get("profile_id")
            self.apply.setEnabled(False)
            self.preview.setEnabled(result.get("detected") is True)
            self.migration_status.setText("检测完成，可以预览计划。" if self.preview.isEnabled()
                                          else "没有发现可迁移的旧安装。")
        self.perform(Endpoint.MIGRATION_DETECT, on_success=detected)

    def plan(self):
        self._preview_plan()

    def _preview_plan(self, confirmed=False):
        self._plan = None
        self.apply.setEnabled(False)

        def preview(result):
            self._plan = result
            if result.get("requires_confirmation") and not confirmed:
                self.migration_status.setText("请先停止旧的手工安装，再继续预览。")
                self._confirmed(
                    "确认已停止旧安装",
                    "请停止旧的手工发送程序，并关闭它的登录启动。确认已经完成这两项操作？",
                    lambda: self._preview_plan(confirmed=True),
                )
                return
            self.apply.setEnabled(result.get("can_apply") is True and bool(result.get("plan_id")))
            if self.apply.isEnabled():
                self.migration_status.setText(
                    "迁移会备份旧配置和待发送活动，将副本导入新的远程连接，并保留旧数据以便回滚。"
                    "请在「状态」中停止桌面监控后再继续。详细计划可在诊断信息中查看。")
            else:
                self.migration_status.setText("当前计划无法执行，请展开诊断信息查看原因。")

        self.perform(Endpoint.MIGRATION_PLAN, body={"confirm_manual_stopped": confirmed}, on_success=preview)

    def _confirmed(self, title, message, action):
        dialog = QMessageBox(self.widget)
        dialog.setWindowTitle(title)
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        dialog.finished.connect(lambda result: action() if result == QMessageBox.StandardButton.Yes else None)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def migrate(self):
        def apply():
            plan_id = (self._plan or {}).get("plan_id")
            if plan_id:
                self.perform(Endpoint.MIGRATION_APPLY, body={"plan_id": plan_id}, on_success=migrated)

        def migrated(result):
            self._migration_id = result.get("migration_id") or result.get("backup_id")
            self._plan = None
            self.apply.setEnabled(False)
            self.preview.setEnabled(False)
            self.migration_status.setText("迁移完成，已保留备份。")
        self._confirmed("备份并迁移", "确认按预览计划备份和迁移旧安装？", apply)

    def rollback(self):
        def rollback():
            body = {"migration_id": self._migration_id} if self._migration_id else {}
            self.perform(Endpoint.MIGRATION_ROLLBACK, body=body, on_success=rolled_back)

        def rolled_back(_):
            self.apply.setEnabled(False)
            self.preview.setEnabled(False)
            self.migration_status.setText("回滚完成。重新检测可查看当前安装。")
        self._confirmed("回滚迁移", "确认使用备份还原旧安装？", rollback)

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

    @staticmethod
    def open_releases():
        QDesktopServices.openUrl(QUrl(RELEASES))

    def export(self):
        def exported(result):
            self.diagnostic_path.setText(
                f"脱敏诊断包已保存到\n{result['path']}" if result.get("redacted") is True and result.get("path")
                else "无法确认脱敏诊断包已经导出。")
        self.perform(Endpoint.DIAGNOSTICS, on_success=exported)

    def cleanup(self):
        def cleanup():
            self.perform(Endpoint.CLEANUP, on_success=lambda _: self.feedback.setText(
                "清理流程已完成，请在诊断信息中查看详情。"))
        self._confirmed("卸载前清理", "移除 Agent 接入和登录后台配置，并保留本地数据。确认继续？", cleanup)
