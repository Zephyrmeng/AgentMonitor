"""Phone pairing page with Keyed phone list, optimistic mode switcher, and Tailscale readiness strip."""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QDialog, QFormLayout, QFrame, QHBoxLayout, QVBoxLayout, QWidget

from desktop_ui._devices_dialogs import PairingDialog, RemotePairingDialog, _QrSkeleton
from desktop_ui.controls import SoftGlassButton, SoftGlassComboBox
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.pages_status import MODE_NAMES
from desktop_ui.segmented_switch import SoftGlassSegmentedSwitch
from desktop_ui.widgets import (
    AnimatedStatusPill, SoftGlassCard, SoftGlassConfirmDialog, button, card, label, page,
    section_header, set_pill, time_label,
)

__all__ = ["DevicesPage", "INITIAL_SCOPE_OPTIONS", "PHONE_SCOPE_OPTIONS", "PairingDialog", "RemotePairingDialog", "_QrSkeleton"]

INITIAL_SCOPE_OPTIONS = (("仅查看（推荐）", "read_only"), ("仅回复提问", "answer_only"), ("允许审批与控制", "control"))
PHONE_SCOPE_OPTIONS = (("仅查看", "read_only"), ("仅回复", "answer_only"), ("完整控制", "control"))


class _PhoneRowCard(SoftGlassCard):
    """Reusable keyed card for a paired phone so 1.8s polling never kills focus or animations."""

    def __init__(self, phone_id: str, on_revoke, on_scope_change=None, parent=None):
        super().__init__(elevated=False, parent=parent)
        self.phone_id = phone_id
        self._name, self._scope = "", "read_only"
        self._on_scope_change = on_scope_change or (lambda *a: None)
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
        self.scope_combo = SoftGlassComboBox()
        for text, value in PHONE_SCOPE_OPTIONS:
            self.scope_combo.addItem(text, value)
        self.scope_combo.setMinimumWidth(98)
        self.scope_combo.activated.connect(self._on_scope_activated)
        row.addWidget(self.scope_combo)
        self.revoke_btn = SoftGlassButton("解除配对", danger=True)
        self.revoke_btn.clicked.connect(lambda: on_revoke(self.phone_id, self._name))
        row.addWidget(self.revoke_btn)
        box.addLayout(row)

    def update_data(self, phone: dict) -> None:
        self._name = phone.get("device_name") or "未命名手机"
        self.name_label.setText(self._name)
        self.seen_label.setText(f"最近连接 · {time_label(phone.get('last_seen_at'))}")
        self.revoke_btn.setAccessibleName(f"解除配对 · {self._name}")
        scope = phone.get("scope") or "read_only"
        index = self.scope_combo.findData(scope)
        self._scope = scope if index >= 0 else "read_only"
        with QSignalBlocker(self.scope_combo):
            self.scope_combo.setCurrentIndex(max(0, index))
        self.scope_combo.setAccessibleName(f"权限分级 · {self._name}")

    def _on_scope_activated(self, index: int) -> None:
        new_scope = self.scope_combo.itemData(index) or "read_only"
        if new_scope == self._scope:
            return
        previous = self._scope
        self._scope = new_scope

        def rollback():
            self._scope = previous
            with QSignalBlocker(self.scope_combo):
                self.scope_combo.setCurrentIndex(max(0, self.scope_combo.findData(previous)))

        self._on_scope_change(self.phone_id, new_scope, rollback)


class DevicesPage:
    def __init__(self, perform, submit, refresh_phones, configure_remote, report_error, on_toast=None,
                 *, on_scope_change=None, on_open_control_settings=None):
        self.perform = perform
        self.submit = submit
        self.refresh_phones = refresh_phones
        self.configure_remote = configure_remote
        self.report_error = report_error
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self._on_scope_change = on_scope_change or (lambda *a: None)
        self._on_open_control_settings = on_open_control_settings or (lambda: None)
        self._control_enabled = False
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
        self.pair_scope_row_wrap = QWidget()
        scope_box = QVBoxLayout(self.pair_scope_row_wrap)
        scope_box.setContentsMargins(0, 0, 0, 0); scope_box.setSpacing(4)
        scope_row = QHBoxLayout(); scope_row.setContentsMargins(0, 0, 0, 0); scope_row.setSpacing(10)
        scope_lbl = label("配对后默认权限", style="muted"); scope_lbl.setWordWrap(False)
        self.initial_scope = SoftGlassComboBox()
        self.initial_scope.setAccessibleName("配对后默认权限")
        for text, value in INITIAL_SCOPE_OPTIONS:
            self.initial_scope.addItem(text, value)
        self.initial_scope.currentIndexChanged.connect(lambda _: self._sync_control_hints())
        scope_row.addWidget(scope_lbl)
        scope_row.addWidget(self.initial_scope, stretch=1)
        scope_box.addLayout(scope_row)
        self.pair_scope_hint = label("", style="caption")
        scope_box.addWidget(self.pair_scope_hint)
        hero_box.addWidget(self.pair_scope_row_wrap)
        self.add = button("开启监控并连接手机", self.open_pairing, primary=True)
        hero_box.addWidget(self.add)
        layout.addWidget(hero)

        layout.addLayout(section_header("已配对的手机"))
        self.control_summary_tile = QFrame()
        self.control_summary_tile.setProperty("tile", True)
        ctrl_row = QHBoxLayout(self.control_summary_tile)
        ctrl_row.setContentsMargins(10, 7, 10, 7); ctrl_row.setSpacing(8)
        self.control_summary_pill = AnimatedStatusPill("○ 控制已关闭 · 仅只读", "neutral")
        self.control_summary_label = label("手机交互控制默认关闭，仅查看模式运行", style="caption")
        self.control_summary_label.setMinimumWidth(0)
        self.open_control_settings_btn = button("管理开关", self._on_open_control_settings)
        ctrl_row.addWidget(self.control_summary_pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        ctrl_row.addWidget(self.control_summary_label, stretch=1)
        ctrl_row.addWidget(self.open_control_settings_btn)
        layout.addWidget(self.control_summary_tile)
        self.empty_card, empty_box = card(margins=(16, 14, 16, 14))
        empty_box.addWidget(label("暂无配对记录。", style="muted"))
        layout.addWidget(self.empty_card)

        self.rows = QVBoxLayout()
        self.rows.setSpacing(10)
        layout.addLayout(self.rows)

        layout.addLayout(section_header("连接方式"))
        net_card, net_box = card(spacing=10)
        self.mode, self.interface = SoftGlassSegmentedSwitch(), SoftGlassComboBox()
        self.mode.setAccessibleName("连接方式")
        self.mode.activated.connect(self._switch_mode)
        self.interface.setAccessibleName("局域网网卡")
        self.interface.activated.connect(self._switch_interface)
        for row_label, combo, after_note in (
            ("监控模式", self.mode, "电脑端局域网与远程中继为二选一投递；局域网模式支持自动附带 Tailscale 跨网备用地址。"),
            ("局域网网卡", self.interface, ""),
        ):
            f = QFormLayout()
            f.setHorizontalSpacing(14)
            f.setVerticalSpacing(10)
            f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            f.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            f.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            f.addRow(row_label, combo)
            net_box.addLayout(f)
            if after_note:
                self.mode_note = label(after_note, style="muted")
                net_box.addWidget(self.mode_note)

        self.tailscale_tile = QFrame()
        self.tailscale_tile.setProperty("tile", True)
        ts_row = QHBoxLayout(self.tailscale_tile)
        ts_row.setContentsMargins(10, 7, 10, 7)
        ts_row.setSpacing(8)
        self.tailscale_pill = AnimatedStatusPill("可选 · Tailscale", "neutral")
        self.tailscale_label = label(
            "外出不在同一 Wi-Fi 时，可按需开启 Tailscale 组网实现零公网配置跨网直连",
            style="caption",
        )
        self.tailscale_label.setMinimumWidth(0)
        ts_row.addWidget(self.tailscale_pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        ts_row.addWidget(self.tailscale_label, stretch=1)
        net_box.addWidget(self.tailscale_tile)

        layout.addWidget(net_card)
        layout.addStretch()
        self._sync_control_hints()
        self.render_phones([])

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        allow = ready and not busy
        self.add.setEnabled(allow)
        self.initial_scope.setEnabled(allow and self._effective_mode() != "remote")
        self.mode.setEnabled(allow)
        self.interface.setEnabled(allow and self._effective_mode() != "remote")
        for row_card in self._phone_rows.values():
            row_card.scope_combo.setEnabled(allow)
            row_card.revoke_btn.setEnabled(allow)

    def render_control_state(self, state: dict | None) -> None:
        data = state if isinstance(state, dict) else {}
        self._control_enabled = data.get("control_enabled") is True
        if self._control_enabled:
            set_pill(self.control_summary_pill, "● 控制已开启", "good")
            self.control_summary_label.setText("已授权的手机可通过局域网 / Tailscale 直连发起审批与回复")
        else:
            set_pill(self.control_summary_pill, "○ 控制已关闭 · 仅只读", "neutral")
            self.control_summary_label.setText("手机交互控制默认关闭，当前所有设备均以只读模式运行")
        self._sync_control_hints()

    def _sync_control_hints(self) -> None:
        selected = self.initial_scope.currentData() or "read_only"
        if not self._control_enabled and selected != "read_only":
            self.pair_scope_hint.setText("当前总开关已关闭，配对后将保持只读；前往「设置」开启手机交互控制后生效。")
        else:
            self.pair_scope_hint.setText("仅局域网 / Tailscale 直连支持控制，配对后可随时在下方一键降权回只读。")

    def _current_active_record(self):
        return next((item for item in self._profiles if item["profile_id"] == self._active_profile), None)

    def _effective_mode(self):
        active = self._current_active_record()
        return (active.get("mode") if active else None) or self._status_mode or "lan"

    def render_tailscale(self, ts: object) -> None:
        if not isinstance(ts, dict):
            return
        st = str(ts.get("status") or "not_installed")
        ipv4 = str(ts.get("ipv4") or "").strip()
        magic = str(ts.get("magic_dns") or "").strip()
        if st == "ready":
            addr = f"{magic} ({ipv4})" if (magic and ipv4) else (magic or ipv4 or "Tailscale")
            set_pill(self.tailscale_pill, "✓ Tailscale 就绪", "good")
            self.tailscale_label.setText(f"{addr} · 已自动写入配对码，外出开启可无缝切回")
        elif st == "no_magicdns":
            addr_prefix = f"{ipv4} · " if ipv4 else ""
            set_pill(self.tailscale_pill, "◐ Tailscale 已连接", "warn")
            self.tailscale_label.setText(f"{addr_prefix}已写入配对码；建议开启 Tailscale MagicDNS 提升跨网重连稳定性")
        elif st == "not_running":
            set_pill(self.tailscale_pill, "○ Tailscale 未启动", "neutral")
            self.tailscale_label.setText("已检测到本机安装 Tailscale（当前未连接）；开启连接后扫码可支持跨网自动切回")
        else:
            set_pill(self.tailscale_pill, "可选 · Tailscale", "neutral")
            self.tailscale_label.setText("外出不在同一 Wi-Fi 时，可按需开启 Tailscale 组网实现零公网配置跨网直连")

    def render_status(self, data):
        self._monitoring = data.get("monitoring") is True
        if data.get("mode") in MODE_NAMES:
            self._status_mode = data["mode"]
        if data.get("active_profile_id"):
            self._active_profile = data["active_profile_id"]
        board = data.get("board_summary")
        if isinstance(board, dict) and isinstance(board.get("tailscale_status"), dict):
            self.render_tailscale(board["tailscale_status"])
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
            self.pair_scope_row_wrap.setVisible(False)
            self.initial_scope.setEnabled(False)
            self.interface.setEnabled(False)
            return
        self.pair_scope_row_wrap.setVisible(True)
        self.initial_scope.setEnabled(self._ready and not self._busy)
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
                row_card = _PhoneRowCard(pid, self._confirm_revoke, self._on_scope_change, parent=self.widget)
                row_card.scope_combo.setEnabled(self._ready and not self._busy)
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
        if isinstance(data.get("tailscale_status"), dict):
            self.render_tailscale(data["tailscale_status"])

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
        pair_body = {"initial_scope": self.initial_scope.currentData() or "read_only"}
        dialog = PairingDialog(self.widget.window(), starting_monitoring=need_start)
        self.dialog = dialog
        dialog.finished.connect(lambda _: self._cancel_pairing(dialog))
        dialog.open()
        on_err = lambda *_: dialog.reject() if self.dialog is dialog else None

        def start_pair(_=None):
            if self.dialog is not dialog:
                return
            self.perform(
                Endpoint.PAIR_START, body=pair_body,
                on_success=lambda offer: self._show_offer(dialog, offer), on_error=on_err,
            )

        if need_start:
            self.perform(Endpoint.START, on_success=start_pair, on_error=on_err)
        else:
            start_pair()

    def _show_remote_qr(self, data):
        if self.dialog is not None or not isinstance(data.get("uri"), str):
            return
        dialog = RemotePairingDialog(self.widget.window(), data["uri"], origin=data.get("origin"))
        self.dialog = dialog
        dialog.finished.connect(lambda _: self._close_remote_dialog(dialog))
        dialog.open()

    def _close_remote_dialog(self, dialog):
        if self.dialog is dialog:
            self.dialog = None
        dialog.deleteLater()

    def _show_offer(self, dialog, offer):
        if self.dialog is not dialog:
            return
        if not isinstance(offer.get("uri"), str) or type(offer.get("exp")) is not int:
            dialog.reject()
            return
        dialog.show_offer(offer)

    def _cancel_pairing(self, dialog):
        self.dialog = None

        def cancelled(result):
            if result.error:
                self.report_error(Endpoint.PAIR_CANCEL, result.error)
            self.refresh_phones()

        self.submit(Endpoint.PAIR_CANCEL, cancelled)
        dialog.deleteLater()
