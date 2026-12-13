"""Read-only status board cards: top attention, compact running list, 10-source quota strip, and activity feed."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from desktop_ui.brand_icons import AgentBadgeWidget, agent_display_name
from desktop_ui.collapsible import ElidedCaptionLabel
from desktop_ui.motion import AnimatedBanner
from desktop_ui.theme_palette import current_palette
from desktop_ui.widgets import (
    AnimatedStatusPill,
    SoftGlassCard,
    _ClickableTile,
    button,
    card,
    label,
    set_pill,
    time_label,
)

_EVENT_DOT_ROLES = {
    "approval.requested": "warn",
    "reply.requested": "warn",
    "run.failed": "bad",
    "turn.failed": "bad",
    "tool.failed": "bad",
    "stop_failure": "bad",
    "run.started": "running",
    "turn.started": "running",
    "tool.started": "running",
    "run.observed": "running",
    "turn.ended": "good",
    "run.completed": "good",
    "approval.resolved": "good",
    "reply.received": "good",
}


class _StatusDot(QWidget):
    def __init__(self, role: str = "neutral", parent: QWidget | None = None):
        super().__init__(parent)
        self._role = role
        self.setFixedSize(10, 10)

    def set_role(self, role: str) -> None:
        if self._role != role:
            self._role = role
            self.update()

    def paintEvent(self, event) -> None:
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        col = {
            "running": p.running,
            "warn": p.attention,
            "bad": p.failed,
            "good": p.ended,
        }.get(self._role, p.text_tertiary)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(col))
        painter.drawEllipse(1, 1, 8, 8)
        painter.end()


class _RunBoardRow(QFrame):
    """Single compact read-only row for attention or running items."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("tile", True)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 9, 12, 9)
        row.setSpacing(10)
        self.badge = AgentBadgeWidget(None, size=36, glyph_size=21)
        row.addWidget(self.badge, alignment=Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        self.title_label = ElidedCaptionLabel("", style="section")
        self.summary_label = ElidedCaptionLabel("")
        text_col.addWidget(self.title_label)
        text_col.addWidget(self.summary_label)
        row.addLayout(text_col, stretch=1)

        self.time_lbl = label("", style="caption", mono=True)
        self.time_lbl.setWordWrap(False)
        self.pill = AnimatedStatusPill("运行中", "running")
        row.addWidget(self.time_lbl, alignment=Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.pill, alignment=Qt.AlignmentFlag.AlignVCenter)

    def update_item(self, item: dict) -> None:
        src = item.get("source")
        st = item.get("work_state") or "running"
        self.badge.set_agent(src, active=(st == "running"))
        title = item.get("title") or "会话任务"
        proj = item.get("project_name") or ""
        head_txt = f"{proj} · {title}" if proj and proj not in title else title
        self.title_label.setText(head_txt)
        agent_name = item.get("agent_name") or agent_display_name(src)
        summary = item.get("summary") or ""
        self.summary_label.setText(f"{agent_name} · {summary}" if summary else agent_name)
        obs = item.get("observed_at")
        self.time_lbl.setText(time_label(obs) if obs else "")
        self.time_lbl.setVisible(bool(obs))
        tone = "bad" if st == "failed" else ("warn" if st in ("approval_requested", "awaiting_reply") else "running")
        icon = "⚠ " if st == "failed" else ("◐ " if tone == "warn" else "● ")
        set_pill(self.pill, f"{icon}{item.get('state_label') or st}", tone)


class AttentionBoardSection:
    """Top-pinned pending approvals / replies / failures card; collapses cleanly to 0px when empty."""

    def __init__(self, parent_widget: QWidget, on_dismiss_failed=None):
        inner, box = card(spacing=8, margins=(16, 13, 16, 13))
        self._on_dismiss_failed = on_dismiss_failed
        head = QHBoxLayout()
        head.setSpacing(8)
        self.title_lbl = label("待处理与异常", style="section")
        self.count_pill = AnimatedStatusPill("0 项", "warn")
        head.addWidget(self.title_lbl)
        head.addStretch()
        head.addWidget(self.count_pill)
        self.dismiss_failed_btn = button("标记失败为已读", self._trigger_dismiss_failed)
        self.dismiss_failed_btn.setStyleSheet("min-height: 24px; padding: 2px 10px; font-size: 12px;")
        self.dismiss_failed_btn.hide()
        head.addWidget(self.dismiss_failed_btn)
        box.addLayout(head)

        self._rows_box = QVBoxLayout()
        self._rows_box.setContentsMargins(0, 0, 0, 0)
        self._rows_box.setSpacing(6)
        box.addLayout(self._rows_box)
        self.rows: list[_RunBoardRow] = []
        for _ in range(5):
            r = _RunBoardRow()
            r.hide()
            self.rows.append(r)
            self._rows_box.addWidget(r)
        self.banner = AnimatedBanner(inner, parent=parent_widget)

    def _trigger_dismiss_failed(self) -> None:
        if self._on_dismiss_failed is not None:
            self._on_dismiss_failed()

    def render(self, items: list[dict], pending_count: int, failed_count: int, read_failed: int = 0) -> None:
        has_any = bool(items) or (pending_count + failed_count + read_failed) > 0
        if not has_any:
            for r in self.rows:
                r.hide()
            self.banner.set_shown(False)
            self.dismiss_failed_btn.hide()
            return
        self.dismiss_failed_btn.setVisible(failed_count > 0)
        parts = []
        if pending_count > 0:
            parts.append(f"{pending_count} 待处理")
        if failed_count > 0:
            parts.append(f"{failed_count} 失败")
        if read_failed:
            parts.append(f"{read_failed} 项失败（已读）")
        pill_tone = "bad" if failed_count else "warn" if pending_count else "neutral"
        set_pill(self.count_pill, " · ".join(parts) or f"{len(items)} 项", pill_tone)
        for idx, r in enumerate(self.rows):
            if idx < len(items):
                r.update_item(items[idx])
                r.show()
            else:
                r.hide()
        self.banner.set_shown(has_any)


class RunningBoardSection:
    """Compact running sessions list; collapses cleanly when no sessions are actively running."""

    def __init__(self, parent_widget: QWidget):
        inner, box = card(spacing=8, margins=(16, 13, 16, 13))
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("正在运行", style="section"))
        head.addStretch()
        self.count_chip = label("0 个会话", style="chip")
        head.addWidget(self.count_chip)
        box.addLayout(head)

        self._rows_box = QVBoxLayout()
        self._rows_box.setContentsMargins(0, 0, 0, 0)
        self._rows_box.setSpacing(6)
        box.addLayout(self._rows_box)
        self.rows: list[_RunBoardRow] = []
        for _ in range(5):
            r = _RunBoardRow()
            r.hide()
            self.rows.append(r)
            self._rows_box.addWidget(r)
        self.banner = AnimatedBanner(inner, parent=parent_widget)

    def render(self, items: list[dict], running_count: int) -> None:
        if not items:
            for r in self.rows:
                r.hide()
            self.banner.set_shown(False)
            return
        self.count_chip.setText(f"{max(running_count, len(items))} 个运行中")
        for idx, r in enumerate(self.rows):
            if idx < len(items):
                r.update_item(items[idx])
                r.show()
            else:
                r.hide()
        self.banner.set_shown(True)


class _QuotaTile(_ClickableTile):
    def __init__(self, on_click):
        super().__init__(on_click)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        col = QVBoxLayout(self)
        col.setContentsMargins(10, 8, 22, 8)
        col.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(5)
        self.badge = AgentBadgeWidget(None, size=24, glyph_size=15)
        self.name_lbl = ElidedCaptionLabel("", style="section")
        self.name_lbl.setStyleSheet("font-size: 12px;")
        self.state_chip = label("", style="chip")
        self.state_chip.setStyleSheet("padding: 1px 6px; font-size: 10px;")
        self.state_chip.hide()
        top.addWidget(self.badge, alignment=Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.name_lbl, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.state_chip, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(top)

        self.val_lbl = ElidedCaptionLabel("暂无记录")
        self.val_lbl.setProperty("mono", True)
        col.addWidget(self.val_lbl)

    def update_quota(self, item: dict) -> None:
        p = current_palette()
        brand_id = item.get("brand_id")
        self.badge.set_agent(brand_id, active=bool(item.get("min_remaining_pct") is not None or item.get("today_total_tokens")))
        self.name_lbl.setText(item.get("label") or agent_display_name(brand_id))
        badge_txt = item.get("state_badge") or ""
        self.state_chip.setText(badge_txt)
        observed_at = item.get("source_updated_at")
        self.state_chip.setToolTip(f"来源观测时间 {observed_at}" if observed_at else "")
        self.state_chip.setVisible(bool(badge_txt))
        q_state = item.get("quota_state") or "fresh"
        rem = item.get("min_remaining_pct")
        if q_state in ("auth_expired", "probe_error"):
            self.state_chip.setStyleSheet(f"padding: 1px 6px; font-size: 10px; background: {p.failed_soft}; color: {p.failed};")
        elif q_state in ("stale", "window_reset"):
            self.state_chip.setStyleSheet(f"padding: 1px 6px; font-size: 10px; background: {p.attention_soft}; color: {p.attention};")
        else:
            self.state_chip.setStyleSheet("padding: 1px 6px; font-size: 10px;")

        self.val_lbl.setText(item.get("display_value") or "暂无记录")
        if q_state in ("auth_expired", "probe_error") or (isinstance(rem, (int, float)) and rem <= 10.0):
            val_color = p.failed
        elif isinstance(rem, (int, float)) and rem <= 25.0:
            val_color = p.attention
        elif isinstance(rem, (int, float)) and rem >= 60.0:
            val_color = p.ended
        elif isinstance(rem, (int, float)):
            val_color = p.running
        elif (item.get("today_total_tokens") or 0) > 0 or "余额" in str(item.get("display_value")):
            val_color = p.text_primary
        else:
            val_color = p.text_tertiary
        self.val_lbl.setStyleSheet(f"color: {val_color}; font-weight: 600;")


class _ResponsiveQuotaCard(SoftGlassCard):
    def __init__(self, on_resize_cols):
        super().__init__(elevated=False)
        self._on_resize_cols = on_resize_cols

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._on_resize_cols(self.width())


class QuotaOverviewStrip:
    """10-source quota overview strip (3 cols wide, auto 2 cols at <650px narrow width); clicks open quota settings."""

    def __init__(self, on_open_quota_settings):
        self._on_open = on_open_quota_settings or (lambda: None)
        self._cols = 3
        self.header = QHBoxLayout()
        self.header.setContentsMargins(2, 4, 2, 0)
        self.header.addWidget(label("配额概览（10 源）", style="section"))
        self.header.addStretch()
        self.open_btn = button("配额设置 →", self._on_open)
        self.open_btn.setStyleSheet("min-height: 26px; padding: 3px 11px; font-size: 12px;")
        self.header.addWidget(self.open_btn)

        self.card = _ResponsiveQuotaCard(self._sync_columns_for_width)
        box = QVBoxLayout(self.card)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(8)
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(8)
        self._grid.setVerticalSpacing(8)
        self.tiles: list[_QuotaTile] = [
            _QuotaTile(self._on_open) for _ in range(10)
        ]
        self._place_grid(3)
        box.addLayout(self._grid)

    @property
    def columns(self) -> int:
        return self._cols

    def _place_grid(self, cols: int) -> None:
        self._cols = cols
        while self._grid.count():
            self._grid.takeAt(0)
        for c in range(3):
            self._grid.setColumnStretch(c, 1 if c < cols else 0)
        for idx, t in enumerate(self.tiles):
            self._grid.addWidget(t, idx // cols, idx % cols)

    def _sync_columns_for_width(self, card_w: int) -> None:
        want = 2 if (0 < card_w < 650) else 3
        if want != self._cols:
            self._place_grid(want)

    def attach_to(self, layout: QVBoxLayout) -> None:
        layout.addLayout(self.header)
        layout.addWidget(self.card)

    def render(self, quota_items: list[dict]) -> None:
        for idx, tile in enumerate(self.tiles):
            if idx < len(quota_items):
                tile.update_quota(quota_items[idx])
                tile.show()
            else:
                tile.hide()


class EnhancedActivityFeed(QWidget):
    """Structured recent activity list with status color dots, project/task titles, and .text() compatibility."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._plain = "等待活动"
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(3)
        self._empty = label("等待活动", style="muted", mono=True)
        self._box.addWidget(self._empty)
        self._rows: list[tuple[QWidget, AgentBadgeWidget, QLabel, ElidedCaptionLabel, _StatusDot]] = []

    def text(self) -> str:
        return self._plain

    def setText(self, text: str) -> None:
        self._plain = text
        for row_w, *_ in self._rows:
            row_w.hide()
        self._empty.setText(text)
        self._empty.show()

    def set_events(self, entries: list[dict]) -> None:
        if not entries:
            self.setText("暂无活动")
            return
        lines = []
        for item in entries:
            tail = f"  ·  {item['detail']}" if item.get("detail") else ""
            lines.append(f"{item['stamp']}  ·  {item['agent']}  ·  {item['kind_label']}{tail}")
        self._plain = "\n".join(lines)
        self._empty.hide()
        while len(self._rows) < len(entries):
            row_w = QWidget()
            r = QHBoxLayout(row_w)
            r.setContentsMargins(0, 0, 0, 0)
            r.setSpacing(6)
            dot = _StatusDot()
            badge = AgentBadgeWidget(None, size=34, glyph_size=20)
            stamp_lbl = label("", style="caption", mono=True)
            stamp_lbl.setWordWrap(False)
            desc_lbl = ElidedCaptionLabel("")
            r.addWidget(dot, alignment=Qt.AlignmentFlag.AlignVCenter)
            r.addWidget(badge, alignment=Qt.AlignmentFlag.AlignVCenter)
            r.addWidget(stamp_lbl, alignment=Qt.AlignmentFlag.AlignVCenter)
            r.addWidget(desc_lbl, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
            self._box.addWidget(row_w)
            self._rows.append((row_w, badge, stamp_lbl, desc_lbl, dot))
        for idx, (row_w, badge, stamp_lbl, desc_lbl, dot) in enumerate(self._rows):
            if idx < len(entries):
                item = entries[idx]
                dot.set_role(_EVENT_DOT_ROLES.get(item.get("raw_kind") or "", "neutral"))
                badge.set_agent(item.get("source"))
                stamp_lbl.setText(item["stamp"])
                detail = f"  ·  {item['detail']}" if item.get("detail") else ""
                desc_lbl.setText(f"{item['agent']}  ·  {item['kind_label']}{detail}")
                row_w.show()
            else:
                row_w.hide()
