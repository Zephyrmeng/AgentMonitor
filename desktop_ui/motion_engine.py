"""Physics-based Animate UI spring engine, tokens, tempo, reduced motion, and deterministic clock."""
from dataclasses import dataclass
import math, os, time, weakref
from typing import Callable

from PySide6.QtCore import QEasingCurve, QObject, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QWidget

SCALE_PRESS, SCALE_CHOICE, SCALE_TOOLTIP = 0.97, 0.985, 0.7
SCALE_POPOVER, SCALE_MENU, SCALE_DIALOG = 0.8, 0.9, 0.8
SCALE_ICON, SCALE_TOAST, SCALE_FILL, SCALE_ACTION = 0.5, 0.96, 0.7, 0.9
SHIFT_TABS, SHIFT_HANDOFF, SHIFT_SHAKE, SHIFT_STEP = 12, 6, 3, 24
DURATION_PRESS_MS, DURATION_SWAP_MS, DURATION_SELECTION_MS = 120, 150, 260
DURATION_DISCLOSURE_MS, DURATION_PANEL_IN_MS, COPY_FEEDBACK_MS = 350, 300, 1600

EASE_OUT, EASE_SOFT = (0.23, 1.0, 0.32, 1.0), (0.215, 0.61, 0.355, 1.0)
EASE_DRAWER, EASE_DRAW = (0.34, 1.2, 0.64, 1.0), (0.0, 0.0, 0.58, 1.0)
EASE_IN_OUT, EASE_AWAY = (0.77, 0.0, 0.175, 1.0), (0.33, 0.17, 0.67, 0.5)
EASE_IN, EASE_ARRIVE = (0.4, 0.0, 1.0, 1.0), (0.11, 0.0, 0.5, 0.0)
EASE_COLOR, EASE_LEAVE = (0.25, 0.1, 0.25, 1.0), (0.0, 0.0, 0.58, 1.0)
EASE_ENTER, EASE_RESIZE = (0.25, 0.1, 0.35, 1.0), (0.4, 0.0, 0.1, 1.0)
EASE_FILL, EASE_LINEAR = (0.4, 0.0, 0.2, 1.0), (0.0, 0.0, 1.0, 1.0)


@dataclass(frozen=True)
class SpringSpec:
    stiffness: float
    damping: float
    mass: float = 1.0
    rest_delta: float = 0.001
    rest_speed: float = 0.01


@dataclass(frozen=True)
class TweenSpec:
    duration_ms: float
    curve: tuple[float, float, float, float] = EASE_OUT
    delay_ms: float = 0.0


SPRING_PRESS = SpringSpec(550.0, 30.0, rest_delta=0.001, rest_speed=10.0)
SPRING_POP, SPRING_TOOLTIP = SpringSpec(400.0, 29.0), SpringSpec(400.0, 31.0)
SPRING_DIALOG, SPRING_TOAST = SpringSpec(150.0, 25.0), SpringSpec(280.0, 24.0)
SPRING_SELECTION, SPRING_HIGHLIGHT = SpringSpec(300.0, 30.0), SpringSpec(500.0, 40.0)
SPRING_REFLOW, SPRING_HANDOFF, SPRING_MORPH = SpringSpec(500.0, 40.0), SpringSpec(450.0, 43.0), SpringSpec(660.0, 52.0)
SPRING_HEIGHT, SPRING_SLIDE = SpringSpec(300.0, 30.0, rest_delta=0.01), SpringSpec(300.0, 35.0, rest_delta=0.01)
SPRING_THUMB, SPRING_SLIDER = SpringSpec(300.0, 25.0), SpringSpec(400.0, 32.0)
SPRING_BOUNCE, SPRING_CHECK_POP = SpringSpec(200.0, 16.0), SpringSpec(500.0, 24.0)
SPRING_ENTRANCE, SPRING_NUMBER = SpringSpec(200.0, 20.0), SpringSpec(90.0, 50.0)
SPRING_PROGRESS = SpringSpec(300.0, 35.0, rest_delta=0.01, rest_speed=0.1)

TRANSITION_MENU = TweenSpec(220.0, EASE_SOFT)
TRANSITION_OVERLAY, TRANSITION_DIALOG_FADE = TweenSpec(400.0, EASE_SOFT), TweenSpec(400.0, EASE_SOFT)
TRANSITION_FADE, TRANSITION_COLOR = TweenSpec(200.0, EASE_OUT), TweenSpec(200.0, EASE_COLOR)
TRANSITION_REVEAL, TRANSITION_DISCLOSURE = TweenSpec(300.0, EASE_OUT), TweenSpec(350.0, EASE_SOFT)
TRANSITION_PANEL_OUT, TRANSITION_PANEL_IN = TweenSpec(150.0, EASE_LEAVE), TweenSpec(300.0, EASE_ENTER)
TRANSITION_SWAP, TRANSITION_SPIN = TweenSpec(150.0, EASE_OUT), TweenSpec(300.0, EASE_OUT)
TRANSITION_DISMISS, TRANSITION_SHAKE = TweenSpec(200.0, EASE_AWAY), TweenSpec(400.0, EASE_IN_OUT)
TRANSITION_DRAWER, TRANSITION_DRAWER_OUT = TweenSpec(400.0, EASE_DRAWER), TweenSpec(160.0, EASE_IN)
TRANSITION_SHEET, TRANSITION_INSTANT = TweenSpec(400.0, EASE_SOFT), TweenSpec(0.0, EASE_LINEAR)


def clamp01(value: float) -> float:
    return 0.0 if value <= 0.0 else (1.0 if value >= 1.0 else value)


def lerp_color(start: QColor, end: QColor, progress: float) -> QColor:
    """Linear RGBA interpolation with strict [0, 255] clamping safe for spring overshoot."""
    t = clamp01(float(progress))
    ch = lambda a, b: max(0, min(255, int(round(a + (b - a) * t))))
    return QColor(ch(start.red(), end.red()), ch(start.green(), end.green()),
                  ch(start.blue(), end.blue()), ch(start.alpha(), end.alpha()))


def make_bezier_curve(curve: tuple[float, float, float, float]) -> QEasingCurve:
    c = QEasingCurve(QEasingCurve.Type.BezierSpline)
    c.addCubicBezierSegment(QPointF(curve[0], curve[1]), QPointF(curve[2], curve[3]), QPointF(1.0, 1.0))
    return c

ease_out_curve = lambda: make_bezier_curve(EASE_OUT)
ease_soft_curve = lambda: make_bezier_curve(EASE_SOFT)


def eval_cubic_bezier(curve: tuple[float, float, float, float], x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0 or curve == EASE_LINEAR:
        return min(1.0, x)
    x1, y1, x2, y2 = curve
    cx, bx, ax = 3.0 * x1, 3.0 * (x2 - x1) - 3.0 * x1, 1.0 - 3.0 * x2 + 3.0 * x1
    cy, by, ay = 3.0 * y1, 3.0 * (y2 - y1) - 3.0 * y1, 1.0 - 3.0 * y2 + 3.0 * y1
    sx, sy = (lambda u: ((ax * u + bx) * u + cx) * u), (lambda u: ((ay * u + by) * u + cy) * u)
    u = x
    for _ in range(6):
        err = sx(u) - x
        if abs(err) < 1e-6:
            return sy(u)
        slope = (3.0 * ax * u + 2.0 * bx) * u + cx
        if abs(slope) < 1e-6:
            break
        u = max(0.0, min(1.0, u - err / slope))
    lo, hi = 0.0, 1.0
    for _ in range(12):
        mid = (lo + hi) * 0.5
        lo, hi = (mid, hi) if sx(mid) < x else (lo, mid)
    return sy((lo + hi) * 0.5)


def step_spring(
    value: float, velocity: float, target: float, dt_s: float, spec: SpringSpec, *, tempo: float = 1.0,
) -> tuple[float, float]:
    """Closed-form analytical damped spring preserving velocity on retarget."""
    if dt_s <= 0.0:
        return value, velocity
    ts = max(0.1, float(tempo))
    k, d, m = spec.stiffness / (ts * ts), spec.damping / ts, max(spec.mass, 1e-4)
    x0, v0, w0 = value - target, velocity, math.sqrt(k / m)
    zeta = d / (2.0 * math.sqrt(k * m))
    if zeta < 1.0 - 1e-6:
        wd = w0 * math.sqrt(1.0 - zeta * zeta)
        env, b = math.exp(-zeta * w0 * dt_s), (v0 + zeta * w0 * x0) / wd
        ct, st = math.cos(wd * dt_s), math.sin(wd * dt_s)
        x = env * (x0 * ct + b * st)
        v = env * ((-zeta * w0 * x0 + wd * b) * ct + (-zeta * w0 * b - wd * x0) * st)
    elif zeta <= 1.0 + 1e-6:
        env, b = math.exp(-w0 * dt_s), v0 + w0 * x0
        x, v = env * (x0 + b * dt_s), env * (b - w0 * (x0 + b * dt_s))
    else:
        s = w0 * math.sqrt(zeta * zeta - 1.0)
        r1, r2 = -zeta * w0 + s, -zeta * w0 - s
        c1 = (v0 - r2 * x0) / (r1 - r2)
        c2, e1, e2 = x0 - c1, math.exp(r1 * dt_s), math.exp(r2 * dt_s)
        x, v = c1 * e1 + c2 * e2, c1 * r1 * e1 + c2 * r2 * e2
    return target + x, v


class MotionConfig(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self._tempo_override: float | None = None
        self._reduced_override: bool | None = None
        self._bound_app_ref: weakref.ref[QApplication] | None = None

    def ensure_bound(self) -> None:
        app = QApplication.instance()
        if app is not None and (self._bound_app_ref is None or self._bound_app_ref() is not app):
            self._bound_app_ref = weakref.ref(app)
            try:
                app.styleHints().accessibility().motionPreferenceChanged.connect(self.changed.emit)
            except (AttributeError, RuntimeError):
                pass

    def tempo(self) -> float:
        if self._tempo_override is not None:
            return self._tempo_override
        raw = os.environ.get("AGENT_MONITOR_MOTION_TEMPO", "").strip()
        try:
            return max(0.25, min(5.0, float(raw))) if raw else 1.0
        except ValueError:
            return 1.0

    def set_tempo(self, tempo: float | None) -> None:
        self._tempo_override = None if tempo is None else max(0.25, min(5.0, float(tempo)))
        self.changed.emit()

    def set_reduced_motion(self, reduced: bool | None) -> None:
        self._reduced_override = reduced
        self.changed.emit()

    def prefers_reduced_motion(self, *, app_getter=None) -> bool:
        if self._reduced_override is not None:
            return self._reduced_override
        flag = os.environ.get("AGENT_MONITOR_REDUCE_MOTION", "").strip().lower()
        if flag in {"1", "true", "yes", "on"}:
            return True
        if flag in {"0", "false", "no", "off"}:
            return False
        if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
            return True
        app = app_getter() if app_getter is not None else QApplication.instance()
        try:
            return bool(app and app.styleHints().accessibility().motionPreference() == Qt.MotionPreference.ReducedMotion)
        except (AttributeError, RuntimeError):
            return False


_MOTION_CONFIG = MotionConfig()

def motion_config() -> MotionConfig:
    _MOTION_CONFIG.ensure_bound()
    return _MOTION_CONFIG

def prefers_reduced_motion() -> bool:
    return motion_config().prefers_reduced_motion()

def _owner_window(owner: QWidget | None) -> tuple[bool, QWidget | None]:
    if owner is None:
        return True, None
    try:
        return True, owner.window()
    except RuntimeError:
        return False, None


class MotionClock(QObject):
    """Single shared 60Hz driver: zero idle CPU, A4 window pause, deterministic manual advance."""

    def __init__(self):
        super().__init__()
        self._channels, self._paused_loops = set(), set()
        self._hidden_windows: weakref.WeakSet[QWidget] = weakref.WeakSet()
        self._manual_mode, self._last_ts = False, None
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._on_tick)

    def set_manual_mode(self, enabled: bool) -> None:
        self._manual_mode = bool(enabled); self._sync_timer()

    def is_active(self) -> bool: return self._timer.isActive()
    def active_count(self) -> int: return len(self._channels)

    def is_window_hidden(self, owner: QWidget | None) -> bool:
        alive, win = _owner_window(owner)
        return (not alive) or bool(win is not None and (win in self._hidden_windows or win.isMinimized()))

    def set_window_visible(self, window: QWidget, visible: bool) -> None:
        if not visible:
            self._hidden_windows.add(window)
            for ch in list(self._channels):
                alive, win = _owner_window(getattr(ch, "owner", None))
                if not alive or win is window:
                    self._pause_or_snap(ch, alive)
        else:
            self._hidden_windows.discard(window)
            for ch in list(self._paused_loops):
                alive, win = _owner_window(getattr(ch, "owner", None))
                if not alive or win is None or win is window:
                    self._paused_loops.discard(ch)
                    if alive and getattr(ch, "running", False):
                        self._channels.add(ch)
        self._sync_timer()

    def _pause_or_snap(self, ch, alive: bool) -> None:
        self._channels.discard(ch)
        if alive:
            (self._paused_loops.add(ch) if getattr(ch, "is_loop", False) else ch.snap())

    def register(self, channel) -> None:
        if getattr(channel, "is_loop", False) and self.is_window_hidden(getattr(channel, "owner", None)):
            self._paused_loops.add(channel); return
        self._channels.add(channel); self._sync_timer()

    def unregister(self, channel) -> None:
        self._channels.discard(channel); self._paused_loops.discard(channel); self._sync_timer()

    def _sync_timer(self) -> None:
        try:
            if self._manual_mode or not self._channels:
                self._timer.stop(); self._last_ts = None
            elif not self._timer.isActive():
                self._last_ts = time.perf_counter(); self._timer.start()
        except RuntimeError:
            self._last_ts = None

    def _on_tick(self) -> None:
        now = time.perf_counter()
        dt_ms = 16.0 if self._last_ts is None else min(50.0, max(1.0, (now - self._last_ts) * 1000.0))
        self._last_ts = now
        self._step_all(dt_ms)

    def advance(self, dt_ms: float) -> None:
        rem = max(0.0, float(dt_ms))
        while rem > 1e-6:
            step = min(16.0, rem)
            self._step_all(step)
            rem -= step

    def _step_all(self, dt_ms: float) -> None:
        for ch in list(self._channels):
            alive, _ = _owner_window(getattr(ch, "owner", None))
            if not alive or self.is_window_hidden(getattr(ch, "owner", None)):
                self._pause_or_snap(ch, alive)
            elif not ch.step(dt_ms):
                self._channels.discard(ch)
        self._sync_timer()


_MOTION_CLOCK: MotionClock | None = None


def motion_clock() -> MotionClock:
    global _MOTION_CLOCK
    if _MOTION_CLOCK is None:
        _MOTION_CLOCK = MotionClock()
    return _MOTION_CLOCK


class _BaseChannel:
    is_loop = False

    def __init__(self, owner: QWidget | None, clock: MotionClock | None, on_change, on_finished):
        self.owner, self._clock = owner, clock
        self._on_change, self._on_finished, self.running = on_change, on_finished, False

    def _get_clock(self) -> MotionClock:
        return self._clock if self._clock is not None else motion_clock()

    def stop(self) -> None:
        self.running = False
        self._get_clock().unregister(self)

    def _finish(self) -> None:
        if self._on_finished:
            self._on_finished()


class SpringChannel(_BaseChannel):
    """Velocity-preserving physics spring channel registered on MotionClock."""

    def __init__(
        self, spec: SpringSpec, initial: float = 0.0, *, on_change: Callable[[float], None] | None = None,
        on_finished: Callable[[], None] | None = None, owner: QWidget | None = None,
        clock: MotionClock | None = None, rest_delta: float | None = None, rest_speed: float | None = None,
        pixel_space: bool = False,
    ):
        super().__init__(owner, clock, on_change, on_finished)
        self.spec, self.velocity = spec, 0.0
        self.value = self.target = float(initial)
        self._rest_delta = rest_delta if rest_delta is not None else (0.2 if pixel_space else 0.0008)
        self._rest_speed = rest_speed if rest_speed is not None else (1.0 if pixel_space else 0.006)

    def set_value(self, value: float) -> None:
        self.value = self.target = float(value)
        self.velocity = 0.0
        self.stop()
        if self._on_change:
            self._on_change(self.value)

    def set_target(self, target: float, *, instant: bool = False, reduced_instant: bool = True) -> None:
        target = float(target)
        skip = (instant or (reduced_instant and prefers_reduced_motion())
                or self._get_clock().is_window_hidden(self.owner)
                or (abs(self.value - target) <= self._rest_delta and abs(self.velocity) <= self._rest_speed))
        if skip:
            self.set_value(target)
            self._finish()
            return
        self.target, self.running = target, True
        self._get_clock().register(self)

    def snap(self) -> None:
        if self.running:
            self.set_value(self.target)
            self._finish()

    def step(self, dt_ms: float) -> bool:
        if not self.running:
            return False
        self.value, self.velocity = step_spring(
            self.value, self.velocity, self.target, dt_ms / 1000.0, self.spec, tempo=motion_config().tempo(),
        )
        settled = abs(self.value - self.target) <= self._rest_delta and abs(self.velocity) <= self._rest_speed
        if settled:
            self.value, self.velocity, self.running = self.target, 0.0, False
        if self._on_change:
            self._on_change(self.value)
        if settled:
            self._finish()
        return not settled


class TweenChannel(_BaseChannel):
    """Interruptible cubic-bezier tween channel scaled by global tempo."""

    def __init__(
        self, spec: TweenSpec, initial: float = 0.0, *, on_change: Callable[[float], None] | None = None,
        on_finished: Callable[[], None] | None = None, owner: QWidget | None = None,
        clock: MotionClock | None = None, keep_on_reduced: bool = False,
    ):
        super().__init__(owner, clock, on_change, on_finished)
        self.spec, self._keep_on_reduced = spec, keep_on_reduced
        self.value = self.start_value = self.target = float(initial)
        self._elapsed_ms = self._duration_ms = 0.0

    def set_value(self, value: float) -> None:
        self.value = self.start_value = self.target = float(value)
        self.stop()
        if self._on_change:
            self._on_change(self.value)

    def animate_to(self, target: float, *, spec: TweenSpec | None = None, instant: bool = False) -> None:
        if spec is not None:
            self.spec = spec
        target = float(target)
        skip = (instant or self.spec.duration_ms <= 0.0 or abs(self.value - target) <= 1e-5
                or (prefers_reduced_motion() and not self._keep_on_reduced)
                or self._get_clock().is_window_hidden(self.owner))
        if skip:
            self.set_value(target)
            self._finish()
            return
        self.start_value, self.target, self._elapsed_ms = self.value, target, 0.0
        self._duration_ms = self.spec.duration_ms * motion_config().tempo()
        self.running = True
        self._get_clock().register(self)

    def snap(self) -> None:
        if self.running:
            self.set_value(self.target)
            self._finish()

    def step(self, dt_ms: float) -> bool:
        if not self.running:
            return False
        self._elapsed_ms += dt_ms
        delay = self.spec.delay_ms * motion_config().tempo()
        if self._elapsed_ms < delay:
            return True
        progress = clamp01((self._elapsed_ms - delay) / max(self._duration_ms, 1e-4))
        self.value = self.start_value + (self.target - self.start_value) * eval_cubic_bezier(self.spec.curve, progress)
        done = progress >= 1.0
        if done:
            self.value, self.running = self.target, False
        if self._on_change:
            self._on_change(self.value)
        if done:
            self._finish()
        return not done


class LoopChannel(_BaseChannel):
    """Repeating [0..1) phase animation pausing off-screen and under reduced motion (A4)."""

    is_loop = True

    def __init__(self, period_ms: float, *, on_phase: Callable[[float], None], owner: QWidget | None = None,
                 clock: MotionClock | None = None, allow_reduced: bool = False):
        super().__init__(owner, clock, on_phase, None)
        self.period_ms, self._allow_reduced, self.phase = max(100.0, float(period_ms)), allow_reduced, 0.0

    def start(self) -> None:
        if prefers_reduced_motion() and not self._allow_reduced:
            self.stop()
        elif not self.running:
            self.running = True
            self._get_clock().register(self)

    def stop(self) -> None:
        self.phase = 0.0
        super().stop()

    snap = stop

    def step(self, dt_ms: float) -> bool:
        if not self.running or (prefers_reduced_motion() and not self._allow_reduced):
            self.stop()
            return False
        self.phase = (self.phase + dt_ms / max(self.period_ms * motion_config().tempo(), 100.0)) % 1.0
        self._on_change(self.phase)
        return True


class FieldShakeHelper:
    """Damped 3px horizontal error shake (interactions/field-error.md, transition.shake)."""

    def __init__(self, widget: QWidget):
        self._widget, self._offset, self._base_x = widget, 0, None
        self._tween = TweenChannel(TRANSITION_SHAKE, 0.0, on_change=self._apply, on_finished=self._reset, owner=widget)

    @property
    def current_offset(self) -> int:
        return self._offset

    def trigger(self) -> None:
        if prefers_reduced_motion():
            return
        if self._base_x is None:
            self._base_x = self._widget.x()
        self._tween.set_value(0.0)
        self._tween.animate_to(1.0, spec=TRANSITION_SHAKE)

    def _apply(self, t: float) -> None:
        self._offset = int(round(math.sin(t * math.pi * 6.0) * SHIFT_SHAKE * max(0.0, 1.0 - t)))
        if self._base_x is not None:
            self._widget.move(self._base_x + self._offset, self._widget.y())

    def _reset(self) -> None:
        if self._base_x is not None:
            self._widget.move(self._base_x, self._widget.y())
        self._offset, self._base_x = 0, None
