"""Deterministic offscreen tests for Animate UI spring engine, controls, 7-agent cards, and A1-A17 rules."""
import os

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QFocusEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QWidget

from desktop_ui.brand_icons import (
    BRAND_ORDER, AgentBadgeWidget, AgentBrandBadge, agent_display_name, clear_icon_cache,
    halo_slot_size, render_agent_halo_pixmap, resolve_brand,
)
from desktop_ui.controls import (
    AnimatedCopyButton, RefreshSpinButton, SoftGlassButton, SoftGlassComboBox, SoftGlassSwitch,
    StatusButton,
)
from desktop_ui.main_window import ACTIVE_POLL_MS, BACKGROUND_POLL_MS, MainWindow
from desktop_ui.motion import (
    AnimatedBanner, AnimatedCollapsible, SlidingCapsuleNav, SoftGlassTabView, ToastHost,
)
from desktop_ui.motion_engine import (
    SCALE_CHOICE, SCALE_PRESS, SPRING_PRESS, SPRING_SELECTION, SPRING_THUMB,
    FieldShakeHelper, LoopChannel, MotionClock, SpringChannel, lerp_color, motion_clock,
    motion_config, step_spring,
)
from desktop_ui.pages_agents import AgentsPage
from desktop_ui.pages_devices import DevicesPage
from desktop_ui.pages_settings import SettingsPage
from desktop_ui.theme import apply_theme
from desktop_ui.widgets import (
    AnimatedStatusPill, CountBadge, SlidingNumber, SoftGlassConfirmDialog,
    SoftGlassDisclosureHeader, _ClickableTile,
)


@pytest.fixture(scope="module")
def app():
    existing = QApplication.instance()
    instance = existing if existing is not None else QApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


@pytest.fixture
def manual_clock(monkeypatch):
    clock = motion_clock()
    monkeypatch.setenv("AGENT_MONITOR_REDUCE_MOTION", "0")
    motion_config().set_reduced_motion(None)
    motion_config().set_tempo(1.0)
    clock.set_manual_mode(True)
    try:
        yield clock
    finally:
        motion_config().set_tempo(None)
        motion_config().set_reduced_motion(None)
        clock.set_manual_mode(False)


def test_spring_physics_overshoot_retarget_and_tempo_scaling(manual_clock):
    # spring.thumb overshoots ~3-5% then settles
    v, vel, peak = 0.0, 0.0, 0.0
    for _ in range(50):
        v, vel = step_spring(v, vel, 1.0, 0.01, SPRING_THUMB, tempo=1.0)
        peak = max(peak, v)
    assert 1.02 < peak < 1.08
    assert abs(v - 1.0) < 0.005

    # Retarget preserves non-zero velocity (no momentum reset)
    clock = MotionClock()
    clock.set_manual_mode(True)
    ch = SpringChannel(SPRING_SELECTION, 0.0, clock=clock, pixel_space=True)
    ch.set_target(300.0)
    clock.advance(64.0)
    vel_before = ch.velocity
    pos_before = ch.value
    assert vel_before > 50.0 and 0.0 < pos_before < 300.0
    ch.set_target(100.0)
    assert ch.velocity == vel_before and ch.value == pos_before
    clock.advance(600.0)
    assert abs(ch.value - 100.0) < 0.5 and not ch.running

    # Tempo time-scale invariance: x(t; tempo=2) == x(t/2; tempo=1)
    v1, _ = step_spring(0.0, 0.0, 1.0, 0.12, SPRING_PRESS, tempo=1.0)
    v2, _ = step_spring(0.0, 0.0, 1.0, 0.24, SPRING_PRESS, tempo=2.0)
    assert abs(v1 - v2) < 1e-6


def test_lerp_color_clamps_spring_overshoot_safely():
    c0, c1 = QColor(10, 20, 30, 40), QColor(250, 240, 230, 255)
    assert lerp_color(c0, c1, -0.35) == c0
    assert lerp_color(c0, c1, 1.45) == c1
    mid = lerp_color(c0, c1, 0.5)
    assert (mid.red(), mid.green(), mid.blue()) == (130, 130, 130)


def test_button_press_spring_focusout_reset_and_no_hover_scale(app, manual_clock):
    btn = SoftGlassButton("测试按钮")
    btn.resize(120, 36)
    btn.show()
    try:
        # Hover never scales (B4)
        QApplication.sendEvent(btn, QEvent(QEvent.Type.Enter))
        manual_clock.advance(120.0)
        assert btn._scale == 1.0

        # Space press scales toward 0.97; focusOut must reset back to 1.0 (never stuck!)
        QTest.keyPress(btn, Qt.Key.Key_Space)
        manual_clock.advance(64.0)
        assert btn._scale < 0.985
        QApplication.sendEvent(btn, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason))
        manual_clock.advance(240.0)
        assert abs(btn._scale - 1.0) < 0.002

        # Mouse focus does not enable keyboard focus ring; Tab focus does
        QApplication.sendEvent(btn, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.MouseFocusReason))
        assert btn._keyboard_focus is False
        QApplication.sendEvent(btn, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason))
        assert btn._keyboard_focus is True
        assert not btn.grab().isNull()
    finally:
        btn.close()
        btn.deleteLater()


def test_switch_stretch_overshoot_and_copy_button_fixed_width(app, manual_clock):
    sw = SoftGlassSwitch("启用功能")
    sw.resize(180, 32)
    sw.show()
    copied = []
    cp = AnimatedCopyButton("复制完整配对串", "✓ 已复制完整配对串", lambda: copied.append(1))
    cp.show()
    try:
        # Space press stretches thumb; release triggers spring.thumb with overshoot & safe paint
        QTest.keyPress(sw, Qt.Key.Key_Space)
        manual_clock.advance(64.0)
        assert sw._stretch > 0.5
        QTest.keyRelease(sw, Qt.Key.Key_Space)
        sw.setChecked(True)
        peak = 0.0
        for _ in range(30):
            manual_clock.advance(16.0)
            peak = max(peak, sw._pos)
            assert not sw.grab().isNull()
        assert peak > 1.01
        manual_clock.advance(400.0)
        assert abs(sw._pos - 1.0) < 0.002

        # AnimatedCopyButton locks width during Copy <-> Check icon swap (ease.out moves fast in first third)
        w_idle = cp.width()
        cp.click()
        assert copied == [1]
        manual_clock.advance(24.0)
        assert 0.1 < cp._swap_t < 0.92
        assert cp.width() == w_idle
        assert not cp.grab().isNull()
        manual_clock.advance(200.0)
        assert cp._swap_t == 1.0 and cp.width() == w_idle
    finally:
        sw.close(); cp.close(); sw.deleteLater(); cp.deleteLater()


def test_combo_chevron_tile_press_sliding_number_count_badge_and_shake(app, manual_clock):
    combo = SoftGlassComboBox()
    combo.addItems(["跟随系统", "浅色", "深色"])
    combo.show()

    clicks = []
    tile = _ClickableTile(lambda: clicks.append(1))
    tile.resize(200, 64)
    tile.show()

    num = SlidingNumber(0)
    badge = CountBadge(1)
    field_host = QWidget()
    field_host.resize(220, 80)
    field = QLineEdit("abc", field_host)
    field.setGeometry(20, 20, 160, 32)
    field_host.show()
    shaker = FieldShakeHelper(field)
    try:
        combo.showPopup()
        manual_clock.advance(110.0)
        assert 40.0 < combo.chevron_angle < 175.0
        manual_clock.advance(200.0)
        assert abs(combo.chevron_angle - 180.0) < 0.5
        combo.hidePopup()
        manual_clock.advance(250.0)
        assert combo.chevron_angle < 0.5

        QTest.keyPress(tile, Qt.Key.Key_Space)
        manual_clock.advance(64.0)
        assert tile._scale < 0.992 and clicks == [1]
        QTest.keyRelease(tile, Qt.Key.Key_Space)
        manual_clock.advance(250.0)
        assert abs(tile._scale - 1.0) < 0.002

        num.set_value(5)
        manual_clock.advance(200.0)
        assert 0.5 < num._display_val < 5.0
        manual_clock.advance(3200.0)
        assert abs(num._display_val - 5.0) < 0.05 and num.text() == "5"

        badge.set_value(3)
        assert badge._scale > 1.05
        manual_clock.advance(1000.0)
        assert abs(badge._scale - 1.0) < 0.002 and not badge._bounce.running
        badge.set_value(2)
        assert not badge._bounce.running and badge._scale == 1.0  # Decreasing count does not bounce

        shaker.trigger()
        manual_clock.advance(48.0)
        assert shaker.current_offset != 0
        manual_clock.advance(400.0)
        assert shaker.current_offset == 0 and field.x() == 20
    finally:
        for w in (combo, tile, num, badge, field_host):
            w.close(); w.deleteLater()


def test_nav_dual_sliders_tabs_reduced_motion_fade_and_collapsible_inert(app, manual_clock):
    tabs = SoftGlassTabView()
    for title in ("状态", "Agent", "手机", "设置"):
        w = QWidget()
        tabs.addTab(w, title)
    tabs.resize(600, 320)
    tabs.show()

    edit = QPlainTextEdit("diag")
    header = SoftGlassDisclosureHeader("诊断信息")
    coll = AnimatedCollapsible(edit, max_expanded_height=160)
    coll.progressChanged.connect(header.set_progress)
    host = QWidget()
    host.resize(400, 300)
    toast = ToastHost(host)
    try:
        # Dual sliders: active spring retargets smoothly
        tabs.setCurrentIndex(2)
        manual_clock.advance(48.0)
        vel = tabs.nav._active_x.velocity
        assert vel > 0.0 and tabs._overlay.isVisible()
        tabs.setCurrentIndex(1)
        assert tabs.nav._active_x.velocity == vel
        manual_clock.advance(400.0)
        assert tabs._fade_anim is None

        # Reduced Motion (A1): staggered fade STILL runs (zero double-text overlap), shift is zero!
        motion_config().set_reduced_motion(True)
        tabs.setCurrentIndex(3)
        assert tabs._overlay.isVisible() and tabs._overlay._reduced is True
        manual_clock.advance(110.0)  # outgoing already cleared (100ms), incoming mid-fade (70..230ms)
        assert tabs._overlay._out_t == 1.0 and 0.1 < tabs._overlay._in_t < 0.95
        manual_clock.advance(200.0)
        assert tabs._fade_anim is None

        # Collapsible under normal motion: opacity + height + 180deg chevron + inert on collapse (A17)
        motion_config().set_reduced_motion(False)
        coll.set_expanded(True)
        manual_clock.advance(175.0)
        assert 40.0 < header.chevron_angle() < 160.0 and coll._veil.isVisible()
        manual_clock.advance(220.0)
        assert abs(header.chevron_angle() - 180.0) < 0.5 and edit.isEnabled()
        coll.set_expanded(False)
        assert not edit.isEnabled()  # Inert immediately when collapse starts (A17)
        manual_clock.advance(400.0)
        assert not coll.isVisible()

        # ToastHost caps visible stack at 3
        for i in range(4):
            toast.show_toast(f"提示 {i}")
        assert len(toast._items) == 3
    finally:
        tabs.close(); coll.close(); header.close(); host.close()
        for w in (tabs, coll, header, host):
            w.deleteLater()


def test_seven_agent_brand_icons_keyed_reuse_optimistic_toggle_and_window_pause(app, manual_clock):
    # 1. All 10 brands + unknown fallback render cleanly in both light and dark themes
    assert len(BRAND_ORDER) == 10
    for theme_name in ("light", "dark"):
        apply_theme(app, theme_name)
        for bid in (*BRAND_ORDER, "custom_unknown_agent"):
            badge = AgentBadgeWidget(bid, size=36, active=(bid == "antigravity"))
            pix = badge.grab()
            assert not pix.isNull() and pix.width() >= 36
            badge.deleteLater()
    assert agent_display_name("workbuddy") == "WorkBuddy"
    assert agent_display_name("codebuddy") == "CodeBuddy CLI"
    assert resolve_brand("codebuddy").brand_id == "codebuddy"
    assert resolve_brand("codebuddy_cli").brand_id == "codebuddy"
    assert resolve_brand("cbc").brand_id == "codebuddy"
    assert resolve_brand("codebuddy").accent_light == "#7C3AED"
    assert resolve_brand("codebuddy").accent_dark == "#A78BFA"
    assert resolve_brand("codebuddy").accent_light != resolve_brand("workbuddy").accent_light
    assert agent_display_name("kimi_code") == "Kimi Code"
    assert agent_display_name("zcode") == "ZCode"
    assert agent_display_name("qwen_code") == "Qwen Code"
    assert resolve_brand("qcode").brand_id == "qwen_code"
    assert agent_display_name("qoder") == "Qoder"
    assert agent_display_name("qoder_cli") == "Qoder CLI"
    assert resolve_brand("qoder-cn").brand_id == "qoder"
    assert resolve_brand("qoder").accent_light == "#2ADB5C"
    assert resolve_brand("qoder").accent_dark == "#42EA74"
    assert agent_display_name("deepseek_harness") == "DeepSeek Harness"
    assert resolve_brand("dsh").brand_id == "deepseek_harness"
    assert resolve_brand("deepseek").brand_id == "deepseek_harness"
    assert resolve_brand("deepseek_harness").accent_light == "#4D6BFE"
    assert resolve_brand("deepseek_harness").accent_dark == "#738CFF"

    # 2. Keyed reconciliation on AgentsPage & DevicesPage preserves widget identity & keyboard focus
    sample_agents = [
        dict(id=bid, name=agent_display_name(bid), status=st, installed=(st != "not_installed"),
             can_enable=(st == "not_enabled"), can_repair=(st == "error"), can_disable=(st == "connected_active"),
             last_signal_at=1700000000)
        for bid, st in [
            ("antigravity", "connected_active"), ("codex", "awaiting_trust"), ("claude", "connected_idle"),
            ("workbuddy", "not_enabled"), ("kimi_code", "error"), ("zcode", "not_installed"),
            ("qwen_code", "not_installed"), ("qoder", "not_installed"),
        ]
    ]
    agents_page = AgentsPage(lambda *a, **k: None)
    agents_page.widget.show()
    agents_page.render(sample_agents)
    first_ids = {k: id(v) for k, v in agents_page._cards.items()}
    focus_btn = agents_page._cards["antigravity"].action_buttons["check"]
    focus_btn.setFocus()
    # Simulate 1.8s polling update changing last_signal_at
    updated = [dict(a, last_signal_at=1700000120) for a in sample_agents]
    agents_page.render(updated)
    assert {k: id(v) for k, v in agents_page._cards.items()} == first_ids
    assert agents_page.uninstalled_header.isVisible() and "(3)" in agents_page.uninstalled_header.text()

    devices_page = DevicesPage(lambda *a, **k: None, lambda *a, **k: None, lambda: None, lambda **k: None, lambda *a: None)
    devices_page.render_phones([{"phone_id": "p1", "device_name": "小米 17 Pro", "last_seen_at": 1700000000, "revoked_at": None}])
    phone_card_id = id(devices_page._phone_rows["p1"])
    devices_page.render_phones([{"phone_id": "p1", "device_name": "小米 17 Pro", "last_seen_at": 1700000900, "revoked_at": None}])
    assert id(devices_page._phone_rows["p1"]) == phone_card_id

    # 3. Optimistic Settings switch does not bounce back before IPC finishes (A5)
    captured = []
    settings_page = SettingsPage(lambda ep, **kw: captured.append((ep, kw)))
    settings_page.render({"autostart": False, "theme": "light", "display_name": "Mac"})
    settings_page.autostart.click()
    assert settings_page.autostart.isChecked() is True
    assert len(captured) == 1
    captured[0][1]["on_error"]()  # Rollback only on IPC error
    assert settings_page.autostart.isChecked() is False

    # 4. Hidden MainWindow pauses background loops & throttles polling timer (A4)
    win = MainWindow()
    win.show()
    try:
        win.status.render({"monitoring": True, "mode": "lan", "agents_connected": ["antigravity"], "paired_phone_count": 1})
        assert win.timer.interval() == ACTIVE_POLL_MS
        assert win.status.state._pulse_loop.running
        win.hide()
        assert win.timer.interval() == BACKGROUND_POLL_MS
        assert win.status.state._pulse_loop not in manual_clock._channels
        assert win.status.state._pulse_loop in manual_clock._paused_loops
        win.show()
        assert win.timer.interval() == ACTIVE_POLL_MS
        assert win.status.state._pulse_loop in manual_clock._channels
    finally:
        win.tray.hide(); win.timer.stop(); win.close(); win.deleteLater()
        agents_page.widget.close(); agents_page.widget.deleteLater()
        devices_page.widget.deleteLater(); settings_page.widget.deleteLater()
        apply_theme(app, "light")


def test_agent_policy_conflict_error_details_map_to_chinese(app):
    from desktop_runtime._agent_hooks_extended import check_agent_policy_conflict
    from desktop_ui.pages_agents import ERROR_DETAILS

    cases = [
        ("claude", {"disableAllHooks": True}),
        ("workbuddy", {"disableAllHooks": True}),
        ("codebuddy", {"disableAllHooks": True}),
        ("qwen_code", {"disableAllHooks": True}),
        ("qoder", {"disableAllHooks": True}),
        ("qoder", {"allowManagedHooksOnly": True}),
        ("zcode", {"hooks": {"enabled": False}}),
        ("antigravity", {
            "agent_monitor": {"enabled": True, "Stop": [{"command": "python -m collector.hook_cli antigravity"}]}
        }),
    ]
    for agent_id, doc in cases:
        msg = check_agent_policy_conflict(agent_id, doc, platform="darwin", env={})
        assert msg is not None and msg in ERROR_DETAILS, (agent_id, msg)
    from desktop_runtime._agent_hooks_dsh import (
        DSH_BRIDGE_MISSING_DETAIL, DSH_HOOKS_UNOWNED_DETAIL, DSH_PATCH_DUPLICATED_DETAIL,
        DSH_PATCH_EDITED_DETAIL, DSH_PATCH_LAYOUT_DETAIL, DSH_PATCH_UNOWNED_DETAIL,
    )
    assert "Claude Code managed policy disables user hooks. Check managed-settings.json." in ERROR_DETAILS
    assert "Agent Monitor hooks are disabled in Codex. Enable them in Codex Hooks settings." in ERROR_DETAILS
    for dsh_err in (
        DSH_BRIDGE_MISSING_DETAIL, DSH_PATCH_EDITED_DETAIL, DSH_PATCH_DUPLICATED_DETAIL,
        DSH_PATCH_UNOWNED_DETAIL, DSH_HOOKS_UNOWNED_DETAIL, DSH_PATCH_LAYOUT_DETAIL,
    ):
        assert dsh_err in ERROR_DETAILS and any(
            kw in ERROR_DETAILS[dsh_err].lower() for kw in ("dsh", "cordis", "agent-monitor-hooks")
        )


def test_v14_tinted_halo_bare_vectors_cache_optical_scale_and_no_clipping(app):
    from desktop_ui.pages_status import StatusPage

    assert AgentBrandBadge is AgentBadgeWidget
    expected_scales = {
        "antigravity": 1.02, "codex": 0.96, "claude": 0.98, "workbuddy": 1.04,
        "codebuddy": 0.98, "kimi_code": 1.02, "zcode": 0.90, "qwen_code": 0.98,
        "qoder": 0.98, "deepseek_harness": 0.98, "system_idle": 1.00,
    }
    for bid, scale in expected_scales.items():
        meta = resolve_brand(bid)
        assert meta.optical_scale == scale
        assert not hasattr(meta, "bg_light") and not hasattr(meta, "border_light")

    assert resolve_brand("antigravity").halo_light == (66, 133, 244, 0.24)
    assert resolve_brand("claude").halo_light == (217, 119, 87, 0.26)
    assert resolve_brand("workbuddy").halo_light == (14, 199, 168, 0.25)
    assert resolve_brand("codebuddy").halo_light == (124, 58, 237, 0.25)
    assert resolve_brand("codebuddy").halo_dark == (167, 139, 250, 0.30)
    assert resolve_brand("kimi_code").halo_light == (35, 137, 255, 0.25)
    assert resolve_brand("qwen_code").halo_light == (8, 45, 255, 0.22)
    assert resolve_brand("qoder").halo_light == (42, 219, 92, 0.24)
    assert resolve_brand("deepseek_harness").halo_light == (77, 107, 254, 0.25)
    assert resolve_brand("deepseek_harness").halo_dark == (115, 140, 255, 0.30)
    assert resolve_brand("codex").halo_light == (15, 23, 42, 0.18)
    assert resolve_brand("zcode").halo_dark == (226, 232, 240, 0.14)

    # Pixmap cache hits by canonical (brand_id, size, glyph_size, dark, dpr) & zero box/clipping
    clear_icon_cache()
    slot30 = halo_slot_size(30)
    assert slot30 == 50
    for dark in (False, True):
        for bid in (*BRAND_ORDER, "system_idle", "unknown_custom"):
            p1 = render_agent_halo_pixmap(bid, size=slot30, glyph_size=30, dark=dark, dpr=2.0)
            p2 = render_agent_halo_pixmap(bid, size=slot30, glyph_size=30, dark=dark, dpr=2.0)
            assert p1 is p2 and not p1.isNull()
            assert p1.devicePixelRatio() == 2.0 and p1.width() == slot30 * 2
            img = p1.toImage()
            w, h = img.width(), img.height()
            # Corners must be 100% transparent (no boxed frame/fill) and edges must not clip halo
            for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
                assert img.pixelColor(cx, cy).alpha() == 0, (bid, dark, cx, cy)
            max_edge = max(
                max(max(img.pixelColor(x, 0).alpha(), img.pixelColor(x, h - 1).alpha()) for x in range(w)),
                max(max(img.pixelColor(0, y).alpha(), img.pixelColor(w - 1, y).alpha()) for y in range(h)),
            )
            assert max_edge <= 4, (bid, dark, max_edge)

    # Verify soft blue brand halo exists beneath Antigravity on light surface
    ag_img = render_agent_halo_pixmap("antigravity", size=slot30, glyph_size=30, dark=False, dpr=2.0).toImage()
    halo_pixels = [
        ag_img.pixelColor(x, y)
        for x in range(ag_img.width())
        for y in range(ag_img.height())
        if 8 <= ag_img.pixelColor(x, y).alpha() <= 80 and ag_img.pixelColor(x, y).blue() > ag_img.pixelColor(x, y).red()
    ]
    assert len(halo_pixels) >= 20

    # Alias normalization shares the same cached QPixmap
    assert (
        render_agent_halo_pixmap("codex_cli", size=slot30, glyph_size=30, dark=False, dpr=2.0)
        is render_agent_halo_pixmap("codex", size=slot30, glyph_size=30, dark=False, dpr=2.0)
    )
    assert (
        render_agent_halo_pixmap("dsh", size=slot30, glyph_size=30, dark=False, dpr=2.0)
        is render_agent_halo_pixmap("deepseek_harness", size=slot30, glyph_size=30, dark=False, dpr=2.0)
    )
    assert (
        render_agent_halo_pixmap("cbc", size=slot30, glyph_size=30, dark=False, dpr=2.0)
        is render_agent_halo_pixmap("codebuddy", size=slot30, glyph_size=30, dark=False, dpr=2.0)
    )
    assert (
        render_agent_halo_pixmap("codebuddy", size=slot30, glyph_size=30, dark=False, dpr=2.0)
        is not render_agent_halo_pixmap("workbuddy", size=slot30, glyph_size=30, dark=False, dpr=2.0)
    )

    # AgentsPage & StatusPage icon proportions (30px card bare icon, 20px status tile & feed icons)
    agents_page = AgentsPage(lambda *a, **k: None)
    status_page = StatusPage(lambda: None, lambda: None)
    try:
        agents_page.render([
            dict(id="antigravity", name="Antigravity", status="connected_active", installed=True,
                 can_enable=False, can_repair=False, can_disable=True),
        ])
        card_badge = agents_page._cards["antigravity"].badge
        assert card_badge.glyph_size == 30 and card_badge.slot_size >= 48

        status_page.render({
            "monitoring": True, "mode": "lan",
            "agents_connected": list(BRAND_ORDER), "agents_awaiting_trust": [],
            "paired_phone_count": 1,
            "recent_events": [{"source": "qoder_cli", "kind": "run.started", "observed_at": 1700000000}],
        })
        assert len(status_page._agent_badges) == 10
        assert all(b.glyph_size == 20 and b.slot_size >= 32 for b in status_page._agent_badges)
        feed_badge = status_page.events._rows[0][1]
        assert feed_badge.glyph_size == 20 and feed_badge.slot_size >= 32
    finally:
        agents_page.widget.deleteLater()
        status_page.widget.deleteLater()

