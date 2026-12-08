"""High-DPI bare official vector icons with Option 02 (v2-tinted-halo) dual-layer shadows."""
from collections import OrderedDict
from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene, QWidget

from desktop_ui._brand_svg_paths import (
    AG_PATH, CLAUDE_PATH, CODEBUDDY_SVG_BODY, CODEX_PATH, DEEPSEEK_PATH,
    QODER_BACK_PATH, QODER_FRONT_PATH, QODER_TAIL_PATH, QWEN_PATHS,
    WORKBUDDY_EYES_PATH, WORKBUDDY_HEAD_PATH,
)
from desktop_ui.theme_palette import current_palette


@dataclass(frozen=True)
class AgentBrandMeta:
    brand_id: str
    display_name: str
    form_chip: str
    accent_light: str
    accent_dark: str
    optical_scale: float
    halo_light: tuple[int, int, int, float]
    halo_dark: tuple[int, int, int, float]
    awaiting_trust_guidance: str | None = None


BRAND_ORDER = (
    "antigravity", "codex", "claude", "workbuddy", "codebuddy", "kimi_code",
    "zcode", "qwen_code", "qoder", "deepseek_harness",
)

BRAND_REGISTRY: dict[str, AgentBrandMeta] = {
    "antigravity": AgentBrandMeta("antigravity", "Antigravity", "IDE · Agent", "#4285F4", "#63A1FF", 1.02, (66, 133, 244, 0.24), (99, 161, 255, 0.30)),
    "codex": AgentBrandMeta(
        "codex", "Codex CLI / Desktop", "CLI · Desktop", "#111318", "#F8FAFC", 0.96, (15, 23, 42, 0.18), (226, 232, 240, 0.14),
        "请在 Codex CLI 输入 /hooks，或在 Codex Desktop 打开 Settings → Hooks 确认信任 AgentMonitor 后，点击「检查接入」。",
    ),
    "claude": AgentBrandMeta("claude", "Claude Code", "CLI · IDE", "#D97757", "#EA9274", 0.98, (217, 119, 87, 0.26), (234, 146, 116, 0.30)),
    "workbuddy": AgentBrandMeta("workbuddy", "WorkBuddy", "Desktop · Agent", "#0EC7A8", "#24E6C0", 1.04, (14, 199, 168, 0.25), (36, 230, 192, 0.28)),
    "codebuddy": AgentBrandMeta("codebuddy", "CodeBuddy CLI", "CLI · Agent", "#7C3AED", "#A78BFA", 0.98, (124, 58, 237, 0.25), (167, 139, 250, 0.30)),
    "kimi_code": AgentBrandMeta("kimi_code", "Kimi Code", "CLI · Desktop", "#117DFB", "#449BFF", 1.02, (35, 137, 255, 0.25), (68, 155, 255, 0.30)),
    "zcode": AgentBrandMeta("zcode", "ZCode", "ADE · CLI", "#111318", "#F8FAFC", 0.90, (15, 23, 42, 0.18), (226, 232, 240, 0.14)),
    "qwen_code": AgentBrandMeta("qwen_code", "Qwen Code", "CLI · Desktop", "#082DFF", "#5B7BFF", 0.98, (8, 45, 255, 0.22), (91, 123, 255, 0.29)),
    "qoder": AgentBrandMeta("qoder", "Qoder", "IDE · CLI", "#2ADB5C", "#42EA74", 0.98, (42, 219, 92, 0.24), (66, 234, 116, 0.27)),
    "deepseek_harness": AgentBrandMeta(
        "deepseek_harness", "DeepSeek Harness", "CLI · Web · Desktop",
        "#4D6BFE", "#738CFF", 0.98, (77, 107, 254, 0.25), (115, 140, 255, 0.30),
    ),
}

SYSTEM_IDLE_BRAND = AgentBrandMeta("system_idle", "AgentMonitor", "空闲监控态", "#2575F5", "#78B8FF", 1.00, (37, 130, 244, 0.23), (80, 176, 255, 0.28))
UNKNOWN_BRAND = AgentBrandMeta("unknown", "本地 Agent", "本地 Agent", "#3A4D6B", "#DCE6F5", 1.00, (58, 77, 107, 0.20), (186, 210, 245, 0.18))

_ALIAS_TO_BRAND: dict[str, str] = {
    "antigravity": "antigravity",
    "codex": "codex", "codex_cli": "codex", "codex_desktop": "codex",
    "claude": "claude", "claude_code": "claude",
    "workbuddy": "workbuddy",
    "codebuddy": "codebuddy", "codebuddy_cli": "codebuddy", "codebuddy-cli": "codebuddy", "cbc": "codebuddy",
    "kimi": "kimi_code", "kimi_cli": "kimi_code", "kimi_code": "kimi_code",
    "kimi_code_cli": "kimi_code", "kimi_code_desktop": "kimi_code", "kimi_code_vscode": "kimi_code",
    "zcode": "zcode", "z_code": "zcode",
    "qcode": "qwen_code", "qwen": "qwen_code", "qwen_code": "qwen_code",
    "qoder": "qoder", "qoder_cli": "qoder", "qoder-cn": "qoder",
    "qoder_cn": "qoder", "qodercn": "qoder", "qoderclicn": "qoder",
    "deepseek_harness": "deepseek_harness", "deepseek-harness": "deepseek_harness",
    "deepseek": "deepseek_harness", "dsh": "deepseek_harness",
    "system_idle": "system_idle",
}

_SOURCE_EXACT_NAMES = {
    "codex_cli": "Codex CLI", "codex_desktop": "Codex Desktop",
    "kimi_code_cli": "Kimi Code CLI", "kimi_code_desktop": "Kimi Code Desktop",
    "kimi_code_vscode": "Kimi Code", "qoder_cli": "Qoder CLI",
}


def resolve_brand(agent_id: str | None) -> AgentBrandMeta:
    key = (agent_id or "").strip().lower()
    canonical = _ALIAS_TO_BRAND.get(key)
    if canonical is None:
        canonical = next((target for alias, target in _ALIAS_TO_BRAND.items() if key.startswith(alias)), None)
    if canonical == "system_idle":
        return SYSTEM_IDLE_BRAND
    return BRAND_REGISTRY.get(canonical or "", UNKNOWN_BRAND)


def brand_order_index(agent_id: str | None) -> int:
    meta = resolve_brand(agent_id)
    return BRAND_ORDER.index(meta.brand_id) if meta.brand_id in BRAND_ORDER else len(BRAND_ORDER)


def agent_display_name(agent_id: str | None, fallback: str | None = None) -> str:
    key = (agent_id or "").strip().lower()
    if key in _SOURCE_EXACT_NAMES:
        return _SOURCE_EXACT_NAMES[key]
    meta = resolve_brand(key)
    if meta.brand_id != "unknown":
        return meta.display_name
    return fallback or agent_id or "已接入的 Agent"


def _round_pen(color: str | QColor, width: float) -> QPen:
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _pulse_path(start: tuple[float, float], segs: tuple[tuple, ...], end: tuple[float, float]) -> QPainterPath:
    path = QPainterPath(QPointF(*start))
    for lx, ly, cx, cy, ex, ey in segs: path.lineTo(lx, ly); path.quadTo(cx, cy, ex, ey)
    path.lineTo(*end)
    return path


_MONO_PULSE = (
    (6.1, 13.1, 7.1, 13.1, 7.6, 12.0), (8.9, 9.1, 9.6, 7.6, 10.3, 9.1),
    (13.1, 16.1, 13.8, 17.6, 14.5, 16.1), (15.8, 14.2, 16.3, 13.1, 17.4, 13.1),
)
_COLOR_PULSE = (
    (41.2, 55.3, 43.6, 55.3, 44.8, 53.1), (47.8, 47.1, 49.5, 43.7, 51.1, 47.2),
    (56.9, 63.4, 58.5, 66.9, 60.2, 63.5), (63.2, 57.5, 64.4, 55.3, 66.8, 55.3),
)


def pulse_icon(template: bool = False) -> QIcon:
    icon = QIcon()
    sizes = (16, 18, 20, 32, 36, 40) if template else (16, 20, 24, 32, 48, 64, 128, 256)
    for size in sizes:
        pixmap = QPixmap(size, size); pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if template:
            painter.scale(size / 24.0, size / 24.0)
            painter.setPen(_round_pen("#111111", 2.0))
            for start, span in ((124, 28), (79, 22), (28, 28)):
                painter.drawArc(QRectF(3.4, 3.5, 17.2, 17.2), start * 16, span * 16)
            painter.setPen(_round_pen("#111111", 2.1))
            painter.drawPath(_pulse_path((2.8, 13.1), _MONO_PULSE, (21.2, 13.1)))
            painter.setPen(_round_pen("#111111", 2.0)); painter.drawLine(QPointF(9.9, 19.7), QPointF(14.1, 19.7))
        else:
            painter.scale(size / 72.0, size / 72.0); painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#323548"))
            painter.drawRoundedRect(QRectF(2.0, 2.0, 68.0, 68.0), 17.0, 17.0)
            painter.translate(36.0, 36.0); painter.scale(0.79, 0.79); painter.translate(-54.0, -54.0)
            for color, start, span in (("#579DF8", 126, 28), ("#F6A641", 79, 22), ("#4BCE8B", 26, 28)):
                painter.setPen(_round_pen(color, 5.3))
                painter.drawArc(QRectF(33.4, 33.3, 41.2, 41.2), start * 16, span * 16)
            painter.setPen(_round_pen("#FFFFFF", 5.2))
            painter.drawPath(_pulse_path((35.0, 55.3), _COLOR_PULSE, (73.0, 55.3)))
            painter.setPen(_round_pen("#7D86A3", 4.3)); painter.drawLine(QPointF(49.55, 72.65), QPointF(58.45, 72.65))
        painter.end(); icon.addPixmap(pixmap)
    icon.setIsMask(template)
    return icon


def _svg(body: str) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">{body}</svg>'


def _bare_svg(brand_id: str, dark: bool) -> str:
    if brand_id == "antigravity":
        b0, b1 = ("#63A1FF", "#4285F4") if dark else ("#4E8EF7", "#4285F4")
        g, y, r = ("#42BE65", "#FCC934", "#F25A4E") if dark else ("#34A853", "#FBBC05", "#EA4335")
        return _svg(
            f'<defs><linearGradient id="ag-b" gradientUnits="userSpaceOnUse" x1="1" y1="21.5" x2="23" y2="2.5">'
            f'<stop offset="0%" stop-color="{b0}"/><stop offset="100%" stop-color="{b1}"/></linearGradient>'
            f'<radialGradient id="ag-g" gradientUnits="userSpaceOnUse" cx="7.4" cy="10.4" r="7.5">'
            f'<stop offset="0%" stop-color="{g}" stop-opacity="0.98"/><stop offset="58%" stop-color="{g}" stop-opacity="0.60"/>'
            f'<stop offset="100%" stop-color="{b1}" stop-opacity="0"/></radialGradient>'
            f'<radialGradient id="ag-y" gradientUnits="userSpaceOnUse" cx="10.6" cy="4.2" r="6.3">'
            f'<stop offset="0%" stop-color="{y}" stop-opacity="1"/><stop offset="56%" stop-color="{y}" stop-opacity="0.74"/>'
            f'<stop offset="100%" stop-color="{y}" stop-opacity="0"/></radialGradient>'
            f'<radialGradient id="ag-r" gradientUnits="userSpaceOnUse" cx="15.9" cy="6.9" r="7.3">'
            f'<stop offset="0%" stop-color="{r}" stop-opacity="0.98"/><stop offset="58%" stop-color="{r}" stop-opacity="0.62"/>'
            f'<stop offset="100%" stop-color="{b1}" stop-opacity="0"/></radialGradient></defs>'
            f'<path d="{AG_PATH}" fill="url(#ag-b)"/><path d="{AG_PATH}" fill="url(#ag-g)"/>'
            f'<path d="{AG_PATH}" fill="url(#ag-y)"/><path d="{AG_PATH}" fill="url(#ag-r)"/>'
        )
    if brand_id == "codex":
        c = "#F8FAFC" if dark else "#111318"
        return _svg(f'<g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{CODEX_PATH}" fill="{c}"/></g>')
    if brand_id == "claude":
        c = "#EA9274" if dark else "#D97757"
        return _svg(f'<g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{CLAUDE_PATH}" fill="{c}"/></g>')
    if brand_id == "workbuddy":
        c0, c1 = ("#24E6C0", "#0CE09A") if dark else ("#0EC7A8", "#00C885")
        return _svg(
            f'<defs><linearGradient id="wb-g" gradientUnits="userSpaceOnUse" x1="3.5" y1="4" x2="20.5" y2="20.5">'
            f'<stop offset="0%" stop-color="{c0}"/><stop offset="100%" stop-color="{c1}"/></linearGradient></defs>'
            f'<g transform="rotate(-14 12 12)"><path d="{WORKBUDDY_HEAD_PATH}" fill="url(#wb-g)" fill-rule="evenodd"/>'
            f'<path d="{WORKBUDDY_EYES_PATH}" fill="url(#wb-g)"/></g>'
        )
    if brand_id == "codebuddy":
        c0, c1 = ("#A78BFA", "#7C3AED") if dark else ("#8B5CF6", "#6D28D9")
        return _svg(CODEBUDDY_SVG_BODY.format(c0=c0, c1=c1))
    if brand_id == "kimi_code":
        h0, h1, h2 = ("#2991FF", "#5AAAFF", "#85C3FF") if dark else ("#117DFB", "#449BFF", "#77B6FF")
        dot, bar, cur = ("#5AA7FF", "#0D3D6E", "#57AEFF") if dark else ("#1783FF", "#002E58", "#007CFF")
        return _svg(
            f'<defs><radialGradient id="km-h" gradientUnits="userSpaceOnUse" cx="9.4" cy="9.6" r="9.4">'
            f'<stop offset="0%" stop-color="{h0}"/><stop offset="76%" stop-color="{h1}"/>'
            f'<stop offset="100%" stop-color="{h2}"/></radialGradient></defs>'
            '<circle cx="10.4" cy="11.0" r="7.5" fill="url(#km-h)"/>'
            f'<path d="M 19.6 2.5 C 20.95 2.5 22.0 3.55 22.0 4.9 C 22.0 6.25 20.95 7.3 19.6 7.3 '
            f'L 18.1 7.3 C 17.65 7.3 17.3 6.95 17.3 6.5 L 17.3 4.9 C 17.3 3.55 18.35 2.5 19.6 2.5 Z" fill="{dot}"/>'
            '<g transform="rotate(-8 10.6 9.8)">'
            '<rect x="7.4" y="7.5" width="2.0" height="4.2" rx="1.0" fill="#FFFFFF"/>'
            '<rect x="11.7" y="7.5" width="2.0" height="4.2" rx="1.0" fill="#FFFFFF"/></g>'
            f'<rect x="2.2" y="14.4" width="19.4" height="7.1" rx="2.9" fill="{bar}"/>'
            '<path d="M 6.0 16.3 L 8.6 17.95 L 6.0 19.6" stroke="#FFFFFF" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<line x1="10.8" y1="19.5" x2="14.7" y2="19.5" stroke="{cur}" stroke-width="1.75" stroke-linecap="round"/>'
        )
    if brand_id == "zcode":
        c = "#F8FAFC" if dark else "#111318"
        return _svg(
            f'<path d="M 3.4 3.6 L 13.4 3.6 L 10.35 7.8 L 3.4 7.8 Z" fill="{c}"/>'
            f'<path d="M 15.6 3.6 L 20.6 3.6 L 8.4 20.4 L 3.4 20.4 Z" fill="{c}"/>'
            f'<path d="M 13.65 16.2 L 20.6 16.2 L 20.6 20.4 L 10.6 20.4 Z" fill="{c}"/>'
        )
    if brand_id == "qwen_code":
        c = "#5B7BFF" if dark else "#082DFF"
        return _svg("".join(f'<path d="{p}" fill="{c}"/>' for p in QWEN_PATHS))
    if brand_id == "qoder":
        top, bot, back = ("#58F386", "#2ADB5C", "#42EA74") if dark else ("#32E364", "#1CC74F", "#2ADB5C")
        return _svg(
            f'<defs><linearGradient id="qd-f" gradientUnits="userSpaceOnUse" x1="3" y1="3" x2="21" y2="21">'
            f'<stop offset="0%" stop-color="{top}"/><stop offset="100%" stop-color="{bot}"/></linearGradient></defs>'
            f'<path d="{QODER_BACK_PATH}" fill="{back}" fill-opacity="0.46" fill-rule="evenodd"/>'
            f'<path d="{QODER_FRONT_PATH}" fill="url(#qd-f)" fill-rule="evenodd"/>'
            f'<path d="{QODER_TAIL_PATH}" fill="url(#qd-f)"/>'
        )
    if brand_id == "deepseek_harness":
        c = "#738CFF" if dark else "#4D6BFE"
        return _svg(
            f'<g transform="translate(12 12) scale(0.90) translate(-12 -12)">'
            f'<path d="{DEEPSEEK_PATH}" fill="{c}" fill-rule="evenodd"/></g>'
        )
    if brand_id == "system_idle":
        g0, g1 = ("#78B8FF", "#2CE2C8") if dark else ("#2575F5", "#0EB4A6")
        f_hex, f_op = ("#48A0FF", "0.18") if dark else ("#2575F5", "0.11")
        return _svg(
            f'<defs><linearGradient id="si-g" gradientUnits="userSpaceOnUse" x1="2" y1="4" x2="22" y2="20">'
            f'<stop offset="0%" stop-color="{g0}"/><stop offset="100%" stop-color="{g1}"/></linearGradient></defs>'
            f'<rect x="2.5" y="4.0" width="19" height="12.6" rx="3.2" fill="{f_hex}" fill-opacity="{f_op}" stroke="url(#si-g)" stroke-width="2.1"/>'
            '<path d="M9.2 10.4L11.2 12.4L15.0 8.5" stroke="url(#si-g)" stroke-width="2.15" stroke-linecap="round" stroke-linejoin="round"/>'
            '<line x1="8.2" y1="20.0" x2="15.8" y2="20.0" stroke="url(#si-g)" stroke-width="2.15" stroke-linecap="round"/>'
        )
    # unknown fallback: official three-arc pulse mark (zero box/frame)
    a1, a2, a3, pulse = ("#7CB0F5", "#76CCA0", "#8FA3C0", "#DCE6F5") if dark else ("#5A8FD6", "#76A998", "#8FA2BE", "#3A4D6B")
    return _svg(
        '<g transform="translate(12 12) scale(0.2711) translate(-54 -54)">'
        f'<path d="M33.0,34.4 A27.6,27.6 0 0,1 65.8,29.0" stroke="{a1}" stroke-width="6.5" stroke-linecap="round"/>'
        f'<path d="M75.5,36.8 A27.6,27.6 0 0,1 78.7,66.4" stroke="{a3}" stroke-width="6.5" stroke-linecap="round"/>'
        f'<path d="M71.0,75.8 A27.6,27.6 0 0,1 28.4,64.5" stroke="{a2}" stroke-width="6.5" stroke-linecap="round"/>'
        f'<path d="M30,56 H41.5 L47,41.5 L54.5,67.5 L61,50 L66,56 H78" stroke="{pulse}" stroke-width="5.6" stroke-linecap="round" stroke-linejoin="round"/>'
        "</g>"
    )


_HALO_PIXMAP_CACHE: OrderedDict[tuple[str, int, int, bool, int], QPixmap] = OrderedDict()
_HALO_CACHE_LIMIT = 256
_BLUR_SCALE = 2.2  # Calibrates Qt QGraphicsBlurEffect radius to match CSS drop-shadow diffuse spread


def clear_icon_cache() -> None:
    _HALO_PIXMAP_CACHE.clear()


def halo_padding(glyph_size: int) -> int:
    """Minimum per-side transparent margin so dual-layer brand halo never clips."""
    if glyph_size >= 44:
        return 16
    if glyph_size >= 26:
        return 10
    if glyph_size >= 20:
        return 7
    return 5


def halo_slot_size(glyph_size: int) -> int:
    return glyph_size + 2 * halo_padding(glyph_size)


def _resolve_glyph_size(slot_size: int, glyph_size: int | None) -> int:
    if glyph_size is not None:
        return max(8, min(glyph_size, slot_size))
    for threshold, pad in ((76, 16), (46, 10), (34, 7)):
        if slot_size >= threshold:
            return max(8, slot_size - 2 * pad)
    return max(8, min(slot_size - 10, int(round(slot_size * 0.62))))


def _halo_layers(meta: AgentBrandMeta, glyph_size: int, dark: bool) -> tuple[tuple[float, float, QColor], ...]:
    if dark:
        r, g, b, a = meta.halo_dark
        dy = 3.0 if glyph_size >= 38 else (2.0 if glyph_size >= 24 else 1.6)
        blur = 10.0 if glyph_size >= 38 else (7.0 if glyph_size >= 24 else 5.2)
        return (
            (dy, blur, QColor(r, g, b, int(round(a * 255)))),
            (1.0, 1.4, QColor(2, 6, 14, int(round(0.42 * 255)))),
        )
    r, g, b, a = meta.halo_light
    dy, blur = (4.0, 9.0) if glyph_size >= 44 else ((3.2, 7.5) if glyph_size >= 26 else ((2.5, 5.8) if glyph_size >= 20 else (1.6, 3.6)))
    contact_blur = 1.2 if glyph_size >= 24 else 0.9
    return (
        (dy, blur, QColor(r, g, b, int(round(a * 255)))),
        (1.0, contact_blur, QColor(15, 23, 42, int(round(0.10 * 255)))),
    )


def _blur_image(source: QImage, radius_px: float) -> QImage:
    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(QPixmap.fromImage(source))
    effect = QGraphicsBlurEffect()
    effect.setBlurRadius(radius_px); effect.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
    item.setGraphicsEffect(effect); scene.addItem(item)
    out = QImage(source.size(), QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    bounds = QRectF(0.0, 0.0, float(source.width()), float(source.height()))
    painter = QPainter(out); scene.render(painter, bounds, bounds); painter.end(); scene.clear()
    return out


def render_agent_halo_pixmap(
    agent_id: str | None, *, size: int, glyph_size: int | None = None, dark: bool = False, dpr: float = 1.0,
) -> QPixmap:
    """Offscreen-render & cache bare official vector + Option 02 tinted halo as a crisp QPixmap."""
    meta = resolve_brand(agent_id)
    slot = max(12, int(round(size)))
    glyph = _resolve_glyph_size(slot, glyph_size)
    dpr_val = max(1.0, float(dpr))
    key = (meta.brand_id, slot, glyph, bool(dark), int(round(dpr_val * 100)))
    cached = _HALO_PIXMAP_CACHE.get(key)
    if cached is not None:
        _HALO_PIXMAP_CACHE.move_to_end(key)
        return cached

    pw = max(1, int(round(slot * dpr_val)))
    renderer = QSvgRenderer(QByteArray(_bare_svg(meta.brand_id, dark).encode("utf-8")))
    scaled_px = glyph * meta.optical_scale * dpr_val
    y_lift = (1.5 if glyph >= 26 else 1.0) * dpr_val
    gx = (pw - scaled_px) / 2.0; gy = max(1.0, (pw - scaled_px) / 2.0 - y_lift)
    base = QImage(pw, pw, QImage.Format.Format_ARGB32_Premultiplied); base.fill(Qt.GlobalColor.transparent)
    bp = QPainter(base)
    bp.setRenderHint(QPainter.RenderHint.Antialiasing)
    bp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(bp, QRectF(gx, gy, scaled_px, scaled_px))
    bp.end()

    final = QImage(pw, pw, QImage.Format.Format_ARGB32_Premultiplied); final.fill(Qt.GlobalColor.transparent)
    fp = QPainter(final)
    for dy, blur_css, color in _halo_layers(meta, glyph, dark):
        silhouette = QImage(pw, pw, QImage.Format.Format_ARGB32_Premultiplied)
        silhouette.fill(Qt.GlobalColor.transparent)
        sp = QPainter(silhouette); sp.drawImage(QPointF(0.0, dy * dpr_val), base)
        sp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        sp.fillRect(silhouette.rect(), color); sp.end()
        fp.drawImage(0, 0, _blur_image(silhouette, blur_css * _BLUR_SCALE * dpr_val))
    fp.drawImage(0, 0, base); fp.end()

    pixmap = QPixmap.fromImage(final); pixmap.setDevicePixelRatio(dpr_val)
    _HALO_PIXMAP_CACHE[key] = pixmap
    while len(_HALO_PIXMAP_CACHE) > _HALO_CACHE_LIMIT:
        _HALO_PIXMAP_CACHE.popitem(last=False)
    return pixmap


def paint_agent_badge(
    painter: QPainter, rect: QRectF, agent_id: str | None, *, dark: bool, active: bool = False,
    glyph_size: int | None = None,
) -> None:
    """Paint bare official brand vector with Option 02 tinted halo (zero box, border, or fill)."""
    del active
    slot = max(12, int(round(min(rect.width(), rect.height()))))
    device = painter.device()
    dpr = float(device.devicePixelRatioF()) if device is not None and hasattr(device, "devicePixelRatioF") else 1.0
    pixmap = render_agent_halo_pixmap(agent_id, size=slot, glyph_size=glyph_size, dark=dark, dpr=dpr)
    x = rect.left() + (rect.width() - slot) / 2.0; y = rect.top() + (rect.height() - slot) / 2.0
    painter.save(); painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawPixmap(QPointF(x, y), pixmap)
    painter.restore()


class AgentBadgeWidget(QWidget):
    """Cached high-DPI bare official brand vector widget with Option 02 tinted halo."""

    def __init__(
        self, agent_id: str | None = None, *, size: int | None = None, glyph_size: int | None = None,
        active: bool = False, parent=None,
    ):
        super().__init__(parent)
        if size is None:
            resolved_glyph = 30 if glyph_size is None else max(8, int(glyph_size))
            slot = halo_slot_size(resolved_glyph)
        else:
            slot = max(12, int(size))
            resolved_glyph = _resolve_glyph_size(slot, glyph_size)
        self._agent_id, self._size, self._glyph_size, self._active = agent_id, slot, resolved_glyph, active
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(slot, slot)

    @property
    def glyph_size(self) -> int: return self._glyph_size

    @property
    def slot_size(self) -> int: return self._size

    def set_agent(self, agent_id: str | None, *, active: bool | None = None) -> None:
        changed = agent_id != self._agent_id
        self._agent_id = agent_id
        if active is not None and active != self._active:
            self._active = active
            changed = True
        if changed: self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._size, self._size)

    def paintEvent(self, event):
        painter = QPainter(self)
        device = painter.device(); target_dpr = float(device.devicePixelRatioF()) if device is not None else 1.0
        pixmap = render_agent_halo_pixmap(
            self._agent_id, size=self._size, glyph_size=self._glyph_size,
            dark=current_palette().dark, dpr=max(self.devicePixelRatioF(), target_dpr),
        )
        painter.drawPixmap(0, 0, pixmap); painter.end()


AgentBrandBadge = AgentBadgeWidget
