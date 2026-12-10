"""Read-only menu bar quick-look popover and dynamic unread count tray icon builder."""
from __future__ import annotations

import sys

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QGuiApplication, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLayout,
    QMenu,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from desktop_ui.brand_icons import AgentBadgeWidget, agent_display_name, pulse_icon
from desktop_ui.collapsible import ElidedCaptionLabel
from desktop_ui.theme_palette import current_palette, parse_color
from desktop_ui.widgets import AnimatedStatusPill, _ClickableTile, button, label, set_pill


_PENDING_WORK_STATES = frozenset({"approval_requested", "awaiting_reply"})


def _select_popover_items(
    attention_items: list[dict] | tuple[dict, ...],
    running_items: list[dict] | tuple[dict, ...],
    limit: int = 4,
) -> list[dict]:
    """Select up to `limit` items without letting historical failures starve active runs."""
    if limit <= 0:
        return []
    attn = [it for it in (attention_items or ()) if isinstance(it, dict)]
    runs = [it for it in (running_items or ()) if isinstance(it, dict)]
    pending_items = [it for it in attn if it.get("work_state") in _PENDING_WORK_STATES]
    failed_items = [it for it in attn if it.get("work_state") not in _PENDING_WORK_STATES]

    selected_pending = pending_items[:limit]
    remaining = limit - len(selected_pending)
    if remaining <= 0:
        return selected_pending

    reserved_running = min(len(runs), 2, remaining)
    failed_budget = remaining - reserved_running
    selected_failed = failed_items[:failed_budget]

    running_budget = limit - len(selected_pending) - len(selected_failed)
    selected_running = runs[:running_budget]
    return selected_pending + selected_running + selected_failed


def _invalidate_nested_layouts(layout: QLayout | None) -> None:
    if layout is None:
        return
    for idx in range(layout.count()):
        item = layout.itemAt(idx)
        if item is not None:
            sub = item.layout()
            if sub is not None:
                _invalidate_nested_layouts(sub)
    layout.invalidate()


def _attention_parts(pending, failed, read_failed):
    parts = []
    if pending:
        parts.append(f"{pending} 待处理")
    if failed:
        parts.append(f"{failed} 失败")
    if read_failed:
        parts.append(f"{read_failed} 项失败（已读）")
    return parts


def format_tray_tooltip(monitoring: bool, pending_count: int, failed_count: int, running_count: int,
                        read_failed_count: int = 0) -> str:
    parts = _attention_parts(pending_count, failed_count, read_failed_count)
    if not monitoring:
        return "AgentMonitor · 已停止监控" + (f"（{' · '.join(parts)}）" if parts else "")
    if not parts and running_count > 0:
        parts.append(f"{running_count} 运行中")
    suffix = f"（{' · '.join(parts)}）" if parts else "（全部正常）"
    return f"AgentMonitor · 监控中{suffix}"


def build_tray_icon(pending_count: int, failed_count: int, *, template: bool) -> QIcon:
    total = max(0, int(pending_count)) + max(0, int(failed_count))
    if total == 0:
        return pulse_icon(template=template)

    icon = QIcon()
    badge_bg = QColor("#E5484D") if failed_count > 0 else QColor("#F59E0B")
    fg_base = QColor("#F4F7FC") if current_palette().dark else QColor("#182232")
    badge_text = "9+" if total > 9 else str(total)
    base_icon = pulse_icon(template=template)
    for dpr in (1.0, 2.0):
        px = int(round(22 * dpr))
        img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if template:
            mask_img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
            mask_img.setDevicePixelRatio(dpr)
            mask_img.fill(Qt.GlobalColor.transparent)
            mp = QPainter(mask_img)
            base_icon.paint(mp, QRect(0, 0, 22, 22))
            mp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            mp.fillRect(QRect(0, 0, 22, 22), fg_base)
            mp.end()
            painter.drawImage(0, 0, mask_img)
        else:
            base_icon.paint(painter, QRect(0, 0, 22, 22))

        bw = 12.5 if len(badge_text) > 1 else 10.0
        bh = 10.0
        rect = QRectF(22.0 - bw - 0.5, 0.5, bw, bh)
        painter.setPen(QPen(QColor(255, 255, 255, 230), 0.9))
        painter.setBrush(badge_bg)
        painter.drawRoundedRect(rect, bh / 2.0, bh / 2.0)

        font = QFont()
        font.setPixelSize(7)
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, badge_text)
        painter.end()
        icon.addPixmap(QPixmap.fromImage(img))
    icon.setIsMask(False)
    return icon


class _PopoverRunRow(_ClickableTile):
    def __init__(self, on_click):
        super().__init__(on_click)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 7, 24, 7)
        row.setSpacing(8)
        self.badge = AgentBadgeWidget(None, size=26, glyph_size=16)
        row.addWidget(self.badge, alignment=Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        self.title_lbl = ElidedCaptionLabel("")
        self.sub_lbl = ElidedCaptionLabel("")
        col.addWidget(self.title_lbl)
        col.addWidget(self.sub_lbl)
        row.addLayout(col, stretch=1)
        self.state_lbl = label("", style="chip")
        self.state_lbl.setStyleSheet("padding: 2px 7px; font-size: 11px;")
        row.addWidget(self.state_lbl, alignment=Qt.AlignmentFlag.AlignVCenter)

    def update_item(self, item: dict) -> None:
        p = current_palette()
        src = item.get("source")
        st = item.get("work_state") or "running"
        self.badge.set_agent(src, active=(st == "running"))
        proj = item.get("project_name") or ""
        title = item.get("title") or "会话任务"
        self.title_lbl.setStyleSheet(f"color: {p.text_primary}; font-weight: 600;")
        self.title_lbl.setText(f"{proj} · {title}" if proj and proj not in title else title)
        self.sub_lbl.setStyleSheet(f"color: {p.text_secondary};")
        self.sub_lbl.setText(item.get("summary") or (item.get("agent_name") or agent_display_name(src)))
        self.state_lbl.setText(item.get("state_label") or st)
        if st == "failed":
            self.state_lbl.setStyleSheet(f"padding: 2px 7px; font-size: 11px; background: {p.failed_soft}; color: {p.failed};")
        elif st in ("approval_requested", "awaiting_reply"):
            self.state_lbl.setStyleSheet(f"padding: 2px 7px; font-size: 11px; background: {p.attention_soft}; color: {p.attention};")
        else:
            self.state_lbl.setStyleSheet(f"padding: 2px 7px; font-size: 11px; background: {p.running_soft}; color: {p.running};")


class TrayQuickPopover(QFrame):
    """Non-modal Qt.Popup menu-bar quick overview; auto-closes on focus loss and strictly read-only."""

    def __init__(
        self,
        *,
        on_open_status,
        on_open_quota,
        on_open_main,
        on_open_pairing,
        on_toggle_monitoring,
        on_quit,
        parent: QWidget | None = None,
    ):
        super().__init__(
            parent,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(344)
        self._on_open_status = on_open_status
        self._on_open_quota = on_open_quota

        box = QVBoxLayout(self)
        box.setContentsMargins(14, 13, 14, 13)
        box.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(5)
        self.brand_lbl = label("AgentMonitor", style="section")
        self.brand_lbl.setWordWrap(False)
        self.state_pill = AnimatedStatusPill("○ 已停止", "neutral")
        self.attn_pill = AnimatedStatusPill("全部正常", "good")
        head.addWidget(self.brand_lbl)
        head.addStretch()
        head.addWidget(self.state_pill)
        head.addWidget(self.attn_pill)
        box.addLayout(head)

        self.endpoint_lbl = ElidedCaptionLabel("监听未启动")
        box.addWidget(self.endpoint_lbl)

        self.empty_lbl = label("当前无待处理或运行中的任务", style="caption")
        box.addWidget(self.empty_lbl)

        self._rows_box = QVBoxLayout()
        self._rows_box.setContentsMargins(0, 0, 0, 0)
        self._rows_box.setSpacing(5)
        self.rows: list[_PopoverRunRow] = []
        for _ in range(4):
            r = _PopoverRunRow(self._activate_status_row)
            r.hide()
            self.rows.append(r)
            self._rows_box.addWidget(r)
        box.addLayout(self._rows_box)

        self.quota_tile = _ClickableTile(self._activate_quota)
        q_row = QHBoxLayout(self.quota_tile)
        q_row.setContentsMargins(10, 6, 22, 6)
        q_row.setSpacing(6)
        q_title = label("配额速览", style="caption")
        q_title.setWordWrap(False)
        self.quota_summary_lbl = ElidedCaptionLabel("暂无配额记录")
        q_row.addWidget(q_title)
        q_row.addWidget(self.quota_summary_lbl, stretch=1)
        box.addWidget(self.quota_tile)

        actions = QVBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(8)
        self.open_main_btn = button("打开主窗口", lambda: (self.close(), on_open_main()))
        self.pair_btn = button("连接手机", lambda: (self.close(), on_open_pairing()))
        self.toggle_btn = button("开启监控", lambda: (self.close(), on_toggle_monitoring()))
        self.quit_btn = button("退出", lambda: (self.close(), on_quit()), danger=True)
        for btn in (self.open_main_btn, self.pair_btn, self.toggle_btn, self.quit_btn):
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setStyleSheet("min-height: 30px; max-height: 30px; padding: 0px 10px; font-size: 12px;")
            btn.setFixedHeight(32)
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(8)
        row1.addWidget(self.open_main_btn, stretch=1)
        row1.addWidget(self.pair_btn, stretch=1)
        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(8)
        row2.addWidget(self.toggle_btn, stretch=1)
        row2.addWidget(self.quit_btn, stretch=1)
        actions.addLayout(row1)
        actions.addLayout(row2)
        box.addLayout(actions)

    def _activate_status_row(self) -> None:
        self.close()
        self._on_open_status()

    def _activate_quota(self) -> None:
        self.close()
        self._on_open_quota()

    def _sync_popover_size(self) -> None:
        root = self.layout()
        if root is not None:
            _invalidate_nested_layouts(root)
            root.invalidate()
            root.activate()
        target_h = self.sizeHint().height()
        if target_h > 0:
            self.resize(self.width(), target_h)

    def update_snapshot(self, status_data: dict, *, can_toggle: bool, can_pair: bool) -> None:
        monitoring = status_data.get("monitoring") is True
        board = status_data.get("board_summary") if isinstance(status_data.get("board_summary"), dict) else {}
        pending = int(board.get("pending_count") or 0)
        failed = int(board.get("failed_count") or 0)
        running = int(board.get("running_count") or 0)

        if not monitoring:
            set_pill(self.state_pill, "○ 已停止", "neutral")
        elif running > 0:
            set_pill(self.state_pill, f"● 运行中 · {running}", "running")
        else:
            set_pill(self.state_pill, "● 监控中", "running")
        parts = _attention_parts(pending, failed, int(board.get("read_failed_count") or 0))
        if parts:
            set_pill(self.attn_pill, " · ".join(parts), "bad" if failed else "warn" if pending else "neutral")
        else:
            set_pill(self.attn_pill, "全部正常", "good" if monitoring else "neutral")

        ep = str(board.get("listen_endpoint") or "").strip()
        mode = status_data.get("mode")
        if mode == "remote":
            self.endpoint_lbl.setText(f"远程中继 · {ep}" if ep else "远程中继模式")
        else:
            self.endpoint_lbl.setText(f"局域网监听 · {ep}" if (monitoring and ep) else "局域网监听未启动")

        shown = _select_popover_items(
            list(board.get("attention_items") or []),
            list(board.get("running_items") or []),
            limit=4,
        )
        self.empty_lbl.setVisible(not shown)
        for idx, r in enumerate(self.rows):
            if idx < len(shown):
                r.update_item(shown[idx])
                r.show()
            else:
                r.hide()

        quotas = [
            q for q in (board.get("quota_items") or [])
            if isinstance(q, dict) and q.get("display_value") and q.get("display_value") != "暂无记录"
        ]
        if quotas:
            lines = []
            for quota in quotas[:2]:
                value, badge = quota["display_value"], quota.get("state_badge")
                if badge and badge not in value:
                    value = f"{badge} · {value}"
                lines.append(f"{quota['label']}: {value}")
            brief = "  ·  ".join(lines)
            self.quota_summary_lbl.setText(brief)
        else:
            self.quota_summary_lbl.setText("点击前往设置配置配额同步 →")

        self.toggle_btn.setText("停止监控" if monitoring else "开启监控")
        self.toggle_btn.setEnabled(can_toggle)
        self.pair_btn.setEnabled(can_pair)
        self._sync_popover_size()

    def toggle_near_tray(self, tray: QSystemTrayIcon) -> None:
        if self.isVisible():
            self.close()
            return
        self._sync_popover_size()
        geo = tray.geometry()
        if geo.isValid() and (geo.width() > 0 or geo.height() > 0):
            anchor = QPoint(geo.center().x() - self.width() // 2, geo.bottom() + 6)
        else:
            cursor = QCursor.pos()
            anchor = QPoint(cursor.x() - self.width() // 2, cursor.y() + 8)
        screen = QGuiApplication.screenAt(anchor) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = min(max(anchor.x(), avail.left() + 8), avail.right() - self.width() - 8)
            y = min(max(anchor.y(), avail.top() + 6), avail.bottom() - self.height() - 8)
            anchor = QPoint(x, y)
        self.move(anchor)
        self.show()
        self.raise_()
        self.activateWindow()

    def paintEvent(self, event) -> None:
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = QColor("#182233") if p.dark else QColor("#F8FAFE")
        fill.setAlpha(246)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        painter.setBrush(fill)
        painter.setPen(QPen(parse_color(p.card_border), 1.2))
        painter.drawRoundedRect(rect, 18.0, 18.0)
        painter.end()


def setup_tray_for_window(window) -> None:
    is_mac = sys.platform == "darwin"
    window.tray = QSystemTrayIcon(pulse_icon(template=is_mac), window)
    window.tray.setToolTip("AgentMonitor")
    window.tray_popover = TrayQuickPopover(
        on_open_status=lambda: (window.reveal(), window.tabs.setCurrentIndex(0)),
        on_open_quota=window._open_quota_settings,
        on_open_main=window.reveal,
        on_open_pairing=window.show_pairing,
        on_toggle_monitoring=window.toggle_monitoring,
        on_quit=window.quit_application,
        parent=None,
    )
    window.destroyed.connect(window.tray_popover.deleteLater)
    window.tray_menu = QMenu(window)
    window.tray_quick = window.tray_menu.addAction("快览面板", window.toggle_tray_popover)
    window.tray_menu.addAction("打开主窗口", window.reveal)
    window.tray_toggle = window.tray_menu.addAction("开启监控", window.toggle_monitoring)
    window.tray_pair = window.tray_menu.addAction("连接手机", window.show_pairing)
    window.tray_menu.addSeparator()
    window.tray_menu.addAction("退出 AgentMonitor", window.quit_application)
    # On macOS, omit forced setContextMenu so left-click opens TrayQuickPopover while right-click opens tray_menu
    if not is_mac:
        window.tray.setContextMenu(window.tray_menu)
    window.tray.activated.connect(window._tray_activated)
    if window.tray.isSystemTrayAvailable():
        window.tray.show()
    if is_mac:
        app_menu = window.menuBar().addMenu("AgentMonitor")
        quit_action = QAction("退出 AgentMonitor", window, menuRole=QAction.MenuRole.QuitRole)
        quit_action.triggered.connect(window.quit_application)
        app_menu.addAction(quit_action)
