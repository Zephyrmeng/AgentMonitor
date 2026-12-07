"""High-DPI bare official vector icons with Option 02 (v2-tinted-halo) dual-layer shadows."""
from collections import OrderedDict
from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene, QWidget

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
    "antigravity", "codex", "claude", "workbuddy", "kimi_code",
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
    "workbuddy": "workbuddy", "codebuddy": "workbuddy",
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
    for lx, ly, cx, cy, ex, ey in segs:
        path.lineTo(lx, ly)
        path.quadTo(cx, cy, ex, ey)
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
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if template:
            painter.scale(size / 24.0, size / 24.0)
            painter.setPen(_round_pen("#111111", 2.0))
            for start, span in ((124, 28), (79, 22), (28, 28)):
                painter.drawArc(QRectF(3.4, 3.5, 17.2, 17.2), start * 16, span * 16)
            painter.setPen(_round_pen("#111111", 2.1))
            painter.drawPath(_pulse_path((2.8, 13.1), _MONO_PULSE, (21.2, 13.1)))
            painter.setPen(_round_pen("#111111", 2.0))
            painter.drawLine(QPointF(9.9, 19.7), QPointF(14.1, 19.7))
        else:
            painter.scale(size / 72.0, size / 72.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#323548"))
            painter.drawRoundedRect(QRectF(2.0, 2.0, 68.0, 68.0), 17.0, 17.0)
            painter.translate(36.0, 36.0)
            painter.scale(0.79, 0.79)
            painter.translate(-54.0, -54.0)
            for color, start, span in (("#579DF8", 126, 28), ("#F6A641", 79, 22), ("#4BCE8B", 26, 28)):
                painter.setPen(_round_pen(color, 5.3))
                painter.drawArc(QRectF(33.4, 33.3, 41.2, 41.2), start * 16, span * 16)
            painter.setPen(_round_pen("#FFFFFF", 5.2))
            painter.drawPath(_pulse_path((35.0, 55.3), _COLOR_PULSE, (73.0, 55.3)))
            painter.setPen(_round_pen("#7D86A3", 4.3))
            painter.drawLine(QPointF(49.55, 72.65), QPointF(58.45, 72.65))
        painter.end()
        icon.addPixmap(pixmap)
    icon.setIsMask(template)
    return icon


# Strictly bare official vector paths (viewBox="0 0 24 24"), synced 1:1 with official_icons.js.
_AG_PATH = "M 12.006 3.02 q 1.736 -0.02 2.682 1.303 q 0.945 1.323 1.648 2.985 q 0.612 1.46 1.212 3.288 q 0.6 1.829 1.256 3.683 q 0.65 1.779 1.387 3.342 q 0.736 1.564 1.703 2.643 q 0.123 0.148 0.118 0.323 t -0.13 0.284 q -0.142 0.129 -0.31 0.135 t -0.31 -0.117 q -1.745 -1.627 -2.933 -3.434 q -1.189 -1.807 -2.296 -3.02 q -0.85 -0.95 -1.823 -1.51 q -0.972 -0.56 -2.204 -0.54 q -1.233 -0.02 -2.205 0.54 t -1.822 1.51 q -1.108 1.213 -2.296 3.02 T 2.75 20.889 q -0.14 0.123 -0.31 0.117 t -0.311 -0.135 q -0.123 -0.11 -0.129 -0.284 t 0.117 -0.323 q 0.967 -1.06 1.704 -2.633 t 1.387 -3.352 q 0.655 -1.854 1.255 -3.683 t 1.212 -3.288 q 0.704 -1.662 1.649 -2.985 t 2.682 -1.304 Z"
_CODEX_PATH = "M 22.282 9.821 a 6 6 0 0 0 -0.516 -4.91 a 6.05 6.05 0 0 0 -6.51 -2.9 A 6.065 6.065 0 0 0 4.981 4.18 a 6 6 0 0 0 -3.998 2.9 a 6.05 6.05 0 0 0 0.743 7.097 a 5.98 5.98 0 0 0 0.51 4.911 a 6.05 6.05 0 0 0 6.515 2.9 A 6 6 0 0 0 13.26 24 a 6.06 6.06 0 0 0 5.772 -4.206 a 6 6 0 0 0 3.997 -2.9 a 6.06 6.06 0 0 0 -0.747 -7.073 M 13.26 22.43 a 4.48 4.48 0 0 1 -2.876 -1.04 l 0.141 -0.081 l 4.779 -2.758 a 0.8 0.8 0 0 0 0.392 -0.681 v -6.737 l 2.02 1.168 a 0.07 0.07 0 0 1 0.038 0.052 v 5.583 a 4.504 4.504 0 0 1 -4.494 4.494 M 3.6 18.304 a 4.47 4.47 0 0 1 -0.535 -3.014 l 0.142 0.085 l 4.783 2.759 a 0.77 0.77 0 0 0 0.78 0 l 5.843 -3.369 v 2.332 a 0.08 0.08 0 0 1 -0.033 0.062 L 9.74 19.95 a 4.5 4.5 0 0 1 -6.14 -1.646 M 2.34 7.896 a 4.5 4.5 0 0 1 2.366 -1.973 V 11.6 a 0.77 0.77 0 0 0 0.388 0.677 l 5.815 3.354 l -2.02 1.168 a 0.08 0.08 0 0 1 -0.071 0 l -4.83 -2.786 A 4.504 4.504 0 0 1 2.34 7.872 z m 16.597 3.855 l -5.833 -3.387 L 15.119 7.2 a 0.08 0.08 0 0 1 0.071 0 l 4.83 2.791 a 4.494 4.494 0 0 1 -0.676 8.105 v -5.678 a 0.79 0.79 0 0 0 -0.407 -0.667 m 2.01 -3.023 l -0.141 -0.085 l -4.774 -2.782 a 0.78 0.78 0 0 0 -0.785 0 L 9.409 9.23 V 6.897 a 0.07 0.07 0 0 1 0.028 -0.061 l 4.83 -2.787 a 4.5 4.5 0 0 1 6.68 4.66 z m -12.64 4.135 l -2.02 -1.164 a 0.08 0.08 0 0 1 -0.038 -0.057 V 6.075 a 4.5 4.5 0 0 1 7.375 -3.453 l -0.142 0.08 L 8.704 5.46 a 0.8 0.8 0 0 0 -0.393 0.681 z m 1.097 -2.365 l 2.602 -1.5 l 2.607 1.5 v 2.999 l -2.597 1.5 l -2.607 -1.5 Z"
_CLAUDE_PATH = "M 4.7144 15.9555 l 4.7174 -2.6471 l 0.079 -0.2307 l -0.079 -0.1275 h -0.2307 l -0.7893 -0.0486 l -2.6956 -0.0729 l -2.3375 -0.0971 l -2.2646 -0.1214 l -0.5707 -0.1215 l -0.5343 -0.7042 l 0.0546 -0.3522 l 0.4797 -0.3218 l 0.686 0.0608 l 1.5179 0.1032 l 2.2767 0.1578 l 1.6514 0.0972 l 2.4468 0.255 h 0.3886 l 0.0546 -0.1579 l -0.1336 -0.0971 l -0.1032 -0.0972 L 6.973 9.8356 l -2.55 -1.6879 l -1.3356 -0.9714 l -0.7225 -0.4918 l -0.3643 -0.4614 l -0.1578 -1.0078 l 0.6557 -0.7225 l 0.8803 0.0607 l 0.2246 0.0607 l 0.8925 0.686 l 1.9064 1.4754 l 2.4893 1.8336 l 0.3643 0.3035 l 0.1457 -0.1032 l 0.0182 -0.0728 l -0.164 -0.2733 l -1.3539 -2.4467 l -1.445 -2.4893 l -0.6435 -1.032 l -0.17 -0.6194 c -0.0607 -0.255 -0.1032 -0.4674 -0.1032 -0.7285 L 6.287 0.1335 L 6.6997 0 l 0.9957 0.1336 l 0.419 0.3642 l 0.6192 1.4147 l 1.0018 2.2282 l 1.5543 3.0296 l 0.4553 0.8985 l 0.2429 0.8318 l 0.091 0.255 h 0.1579 v -0.1457 l 0.1275 -1.706 l 0.2368 -2.0947 l 0.2307 -2.6957 l 0.0789 -0.7589 l 0.3764 -0.9107 l 0.7468 -0.4918 l 0.5828 0.2793 l 0.4797 0.686 l -0.0668 0.4433 l -0.2853 1.8517 l -0.5586 2.9021 l -0.3643 1.9429 h 0.2125 l 0.2429 -0.2429 l 0.9835 -1.3053 l 1.6514 -2.0643 l 0.7286 -0.8196 l 0.85 -0.9046 l 0.5464 -0.4311 h 1.0321 l 0.759 1.1293 l -0.34 1.1657 l -1.0625 1.3478 l -0.8804 1.1414 l -1.2628 1.7 l -0.7893 1.36 l 0.0729 0.1093 l 0.1882 -0.0183 l 2.8535 -0.607 l 1.5421 -0.2794 l 1.8396 -0.3157 l 0.8318 0.3886 l 0.091 0.3946 l -0.3278 0.8075 l -1.967 0.4857 l -2.3072 0.4614 l -3.4364 0.8136 l -0.0425 0.0304 l 0.0486 0.0607 l 1.5482 0.1457 l 0.6618 0.0364 h 1.621 l 3.0175 0.2247 l 0.7892 0.522 l 0.4736 0.6376 l -0.079 0.4857 l -1.2142 0.6193 l -1.6393 -0.3886 l -3.825 -0.9107 l -1.3113 -0.3279 h -0.1822 v 0.1093 l 1.0929 1.0686 l 2.0035 1.8092 l 2.5075 2.3314 l 0.1275 0.5768 l -0.3218 0.4554 l -0.34 -0.0486 l -2.2039 -1.6575 l -0.85 -0.7468 l -1.9246 -1.621 h -0.1275 v 0.17 l 0.4432 0.6496 l 2.3436 3.5214 l 0.1214 1.0807 l -0.17 0.3521 l -0.6071 0.2125 l -0.6679 -0.1214 l -1.3721 -1.9246 L 14.38 17.959 l -1.1414 -1.9428 l -0.1397 0.079 l -0.674 7.2552 l -0.3156 0.3703 l -0.7286 0.2793 l -0.6071 -0.4614 l -0.3218 -0.7468 l 0.3218 -1.4753 l 0.3886 -1.9246 l 0.3157 -1.53 l 0.2853 -1.9004 l 0.17 -0.6314 l -0.0121 -0.0425 l -0.1397 0.0182 l -1.4328 1.9672 l -2.1796 2.9446 l -1.7243 1.8456 l -0.4128 0.164 l -0.7164 -0.3704 l 0.0667 -0.6618 l 0.4008 -0.5889 l 2.386 -3.0357 l 1.4389 -1.882 l 0.929 -1.0868 l -0.0062 -0.1579 h -0.0546 l -6.3385 4.1164 l -1.1293 0.1457 l -0.4857 -0.4554 l 0.0608 -0.7467 l 0.2307 -0.2429 l 1.9064 -1.3114 Z"
_WORKBUDDY_HEAD_PATH = "M 6.4 3.8 C 7.7 3.6 9.3 5.0 10.2 5.9 C 11.3 5.7 12.7 5.7 13.8 5.9 C 14.7 5.0 16.3 3.6 17.6 3.8 C 19.0 4.0 19.7 5.8 19.8 7.5 C 20.6 8.8 21.0 10.4 21.0 12.4 C 21.0 17.1 17.6 20.2 12.0 20.2 C 6.4 20.2 3.0 17.1 3.0 12.4 C 3.0 10.4 3.4 8.8 4.2 7.5 C 4.3 5.8 5.0 4.0 6.4 3.8 Z M 9.5 9.3 C 7.5 9.3 6.0 10.8 6.0 12.8 L 6.0 13.6 C 6.0 15.6 7.5 17.1 9.5 17.1 L 14.5 17.1 C 16.5 17.1 18.0 15.6 18.0 13.6 L 18.0 12.8 C 18.0 10.8 16.5 9.3 14.5 9.3 Z"
_WORKBUDDY_EYES_PATH = "M 9.6 11.1 C 10.26 11.1 10.8 11.64 10.8 12.3 L 10.8 14.1 C 10.8 14.76 10.26 15.3 9.6 15.3 C 8.94 15.3 8.4 14.76 8.4 14.1 L 8.4 12.3 C 8.4 11.64 8.94 11.1 9.6 11.1 Z M 14.4 11.1 C 15.06 11.1 15.6 11.64 15.6 12.3 L 15.6 14.1 C 15.6 14.76 15.06 15.3 14.4 15.3 C 13.74 15.3 13.2 14.76 13.2 14.1 L 13.2 12.3 C 13.2 11.64 13.74 11.1 14.4 11.1 Z"
_QWEN_PATHS = (
    "M 10.60 3.65 Q 10.60 3.31 10.90 3.13 L 11.70 2.67 Q 12.00 2.50 12.30 2.67 L 19.32 6.73 Q 20.23 7.25 20.23 8.30 L 20.23 12.63 Q 20.23 13.68 19.32 13.15 L 11.51 8.64 Q 10.60 8.12 10.60 7.07 Z",
    "M 19.93 14.79 Q 20.23 14.96 20.23 15.30 L 20.23 16.40 Q 20.23 16.75 19.93 16.92 L 12.91 20.98 Q 12.00 21.50 11.09 20.98 L 7.34 18.81 Q 6.43 18.29 7.34 17.76 L 15.15 13.25 Q 16.06 12.73 16.97 13.25 Z",
    "M 5.63 17.46 Q 5.34 17.63 5.04 17.46 L 4.07 16.92 Q 3.77 16.75 3.77 16.40 L 3.77 8.30 Q 3.77 7.25 4.68 6.73 L 8.43 4.56 Q 9.34 4.04 9.34 5.09 L 9.34 14.11 Q 9.34 15.16 8.43 15.68 Z",
)
_QODER_BACK_PATH = "M 10.6 5.2 L 15.8 5.2 C 18.8 5.2 21.0 7.4 21.0 10.4 L 21.0 15.4 C 21.0 18.4 18.8 20.6 15.8 20.6 L 10.6 20.6 C 7.6 20.6 5.4 18.4 5.4 15.4 L 5.4 10.4 C 5.4 7.4 7.6 5.2 10.6 5.2 Z M 11.1 8.8 C 9.9 8.8 9.0 9.7 9.0 10.9 L 9.0 14.9 C 9.0 16.1 9.9 17.0 11.1 17.0 L 15.3 17.0 C 16.5 17.0 17.4 16.1 17.4 14.9 L 17.4 10.9 C 17.4 9.7 16.5 8.8 15.3 8.8 Z"
_QODER_FRONT_PATH = "M 8.2 2.8 L 13.4 2.8 C 16.4 2.8 18.6 5.0 18.6 8.0 L 18.6 13.0 C 18.6 16.0 16.4 18.2 13.4 18.2 L 8.2 18.2 C 5.2 18.2 3.0 16.0 3.0 13.0 L 3.0 8.0 C 3.0 5.0 5.2 2.8 8.2 2.8 Z M 8.7 6.4 C 7.5 6.4 6.6 7.3 6.6 8.5 L 6.6 12.5 C 6.6 13.7 7.5 14.6 8.7 14.6 L 12.9 14.6 C 14.1 14.6 15.0 13.7 15.0 12.5 L 15.0 8.5 C 15.0 7.3 14.1 6.4 12.9 6.4 Z"
_QODER_TAIL_PATH = "M 13.2 13.2 C 13.7 12.7 14.6 12.7 15.1 13.2 L 20.8 18.9 C 21.3 19.4 20.9 20.6 20.0 20.6 L 16.7 20.6 C 16.1 20.6 15.6 20.3 15.2 19.9 L 13.2 17.9 C 12.4 17.1 12.4 14.0 13.2 13.2 Z"
_DEEPSEEK_PATH = (
    "M 23.748 4.482 c -0.254 -0.124 -0.364 0.113 -0.512 0.234 -0.051 0.039 -0.094 0.09 -0.137 0.136 "
    "-0.372 0.397 -0.806 0.657 -1.373 0.626 -0.829 -0.046 -1.537 0.214 -2.163 0.848 -0.133 -0.782 -0.575 -1.248 "
    "-1.247 -1.548 -0.352 -0.156 -0.708 -0.311 -0.955 -0.65 -0.172 -0.241 -0.219 -0.51 -0.305 -0.774 "
    "-0.055 -0.16 -0.11 -0.323 -0.293 -0.35 -0.2 -0.031 -0.278 0.136 -0.356 0.276 -0.313 0.572 -0.434 1.202 "
    "-0.422 1.84 0.027 1.436 0.633 2.58 1.838 3.393 0.137 0.093 0.172 0.187 0.129 0.323 -0.082 0.28 -0.18 0.552 "
    "-0.266 0.833 -0.055 0.179 -0.137 0.217 -0.329 0.14 a 5.526 5.526 0 0 1 -1.736 -1.18 c -0.857 -0.828 "
    "-1.631 -1.742 -2.597 -2.458 a 11.365 11.365 0 0 0 -0.689 -0.471 c -0.985 -0.957 0.13 -1.743 0.388 -1.836 "
    "0.27 -0.098 0.093 -0.432 -0.779 -0.428 -0.872 0.004 -1.67 0.295 -2.687 0.684 a 3.055 3.055 0 0 1 -0.465 0.137 "
    "9.597 9.597 0 0 0 -2.883 -0.102 c -1.885 0.21 -3.39 1.102 -4.497 2.623 C 0.082 8.606 -0.231 10.684 0.152 12.85 "
    "c 0.403 2.284 1.569 4.175 3.36 5.653 1.858 1.533 3.997 2.284 6.438 2.14 1.482 -0.085 3.133 -0.284 4.994 -1.86 "
    "0.47 0.234 0.962 0.327 1.78 0.397 0.63 0.059 1.236 -0.03 1.705 -0.128 0.735 -0.156 0.684 -0.837 0.419 -0.961 "
    "-2.155 -1.004 -1.682 -0.595 -2.113 -0.926 1.096 -1.296 2.746 -2.642 3.392 -7.003 0.05 -0.347 0.007 -0.565 0 -0.845 "
    "-0.004 -0.17 0.035 -0.237 0.23 -0.256 a 4.173 4.173 0 0 0 1.545 -0.475 c 1.396 -0.763 1.96 -2.015 2.093 -3.517 "
    "0.02 -0.23 -0.004 -0.467 -0.247 -0.588 z M 11.581 18 c -2.089 -1.642 -3.102 -2.183 -3.52 -2.16 -0.392 0.024 "
    "-0.321 0.471 -0.235 0.763 0.09 0.288 0.207 0.486 0.371 0.739 0.114 0.167 0.192 0.416 -0.113 0.603 -0.673 0.416 "
    "-1.842 -0.14 -1.897 -0.167 -1.361 -0.802 -2.5 -1.86 -3.301 -3.307 -0.774 -1.393 -1.224 -2.887 -1.298 -4.482 "
    "-0.02 -0.386 0.093 -0.522 0.477 -0.592 a 4.696 4.696 0 0 1 1.529 -0.039 c 2.132 0.312 3.946 1.265 5.468 2.774 "
    "0.868 0.86 1.525 1.887 2.202 2.891 0.72 1.066 1.494 2.082 2.48 2.914 0.348 0.292 0.625 0.514 0.891 0.677 "
    "-0.802 0.09 -2.14 0.11 -3.054 -0.614 z m 1 -6.44 a 0.306 0.306 0 0 1 0.415 -0.287 0.302 0.302 0 0 1 0.2 0.288 "
    "0.306 0.306 0 0 1 -0.31 0.307 0.303 0.303 0 0 1 -0.304 -0.308 z m 3.11 1.596 c -0.2 0.081 -0.399 0.151 -0.59 0.16 "
    "a 1.245 1.245 0 0 1 -0.798 -0.254 c -0.274 -0.23 -0.47 -0.358 -0.552 -0.758 a 1.73 1.73 0 0 1 0.016 -0.588 "
    "c 0.07 -0.327 -0.008 -0.537 -0.239 -0.727 -0.187 -0.156 -0.426 -0.199 -0.688 -0.199 a 0.559 0.559 0 0 1 -0.254 -0.078 "
    "0.253 0.253 0 0 1 -0.161 -0.318 c 0.039 -0.12 0.164 -0.191 0.285 -0.179 0.445 0.04 0.91 0.144 1.27 0.422 "
    "0.398 0.312 0.636 0.789 0.874 1.25 0.183 0.359 0.39 1.135 0.305 1.503 z"
)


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
            f'<path d="{_AG_PATH}" fill="url(#ag-b)"/><path d="{_AG_PATH}" fill="url(#ag-g)"/>'
            f'<path d="{_AG_PATH}" fill="url(#ag-y)"/><path d="{_AG_PATH}" fill="url(#ag-r)"/>'
        )
    if brand_id == "codex":
        c = "#F8FAFC" if dark else "#111318"
        return _svg(f'<g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{_CODEX_PATH}" fill="{c}"/></g>')
    if brand_id == "claude":
        c = "#EA9274" if dark else "#D97757"
        return _svg(f'<g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{_CLAUDE_PATH}" fill="{c}"/></g>')
    if brand_id == "workbuddy":
        c0, c1 = ("#24E6C0", "#0CE09A") if dark else ("#0EC7A8", "#00C885")
        return _svg(
            f'<defs><linearGradient id="wb-g" gradientUnits="userSpaceOnUse" x1="3.5" y1="4" x2="20.5" y2="20.5">'
            f'<stop offset="0%" stop-color="{c0}"/><stop offset="100%" stop-color="{c1}"/></linearGradient></defs>'
            f'<g transform="rotate(-14 12 12)"><path d="{_WORKBUDDY_HEAD_PATH}" fill="url(#wb-g)" fill-rule="evenodd"/>'
            f'<path d="{_WORKBUDDY_EYES_PATH}" fill="url(#wb-g)"/></g>'
        )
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
        return _svg("".join(f'<path d="{p}" fill="{c}"/>' for p in _QWEN_PATHS))
    if brand_id == "qoder":
        top, bot, back = ("#58F386", "#2ADB5C", "#42EA74") if dark else ("#32E364", "#1CC74F", "#2ADB5C")
        return _svg(
            f'<defs><linearGradient id="qd-f" gradientUnits="userSpaceOnUse" x1="3" y1="3" x2="21" y2="21">'
            f'<stop offset="0%" stop-color="{top}"/><stop offset="100%" stop-color="{bot}"/></linearGradient></defs>'
            f'<path d="{_QODER_BACK_PATH}" fill="{back}" fill-opacity="0.46" fill-rule="evenodd"/>'
            f'<path d="{_QODER_FRONT_PATH}" fill="url(#qd-f)" fill-rule="evenodd"/>'
            f'<path d="{_QODER_TAIL_PATH}" fill="url(#qd-f)"/>'
        )
    if brand_id == "deepseek_harness":
        c = "#738CFF" if dark else "#4D6BFE"
        return _svg(
            f'<g transform="translate(12 12) scale(0.90) translate(-12 -12)">'
            f'<path d="{_DEEPSEEK_PATH}" fill="{c}" fill-rule="evenodd"/></g>'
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
    effect.setBlurRadius(radius_px)
    effect.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
    item.setGraphicsEffect(effect)
    scene.addItem(item)
    out = QImage(source.size(), QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    bounds = QRectF(0.0, 0.0, float(source.width()), float(source.height()))
    scene.render(painter, bounds, bounds)
    painter.end()
    scene.clear()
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
    gx = (pw - scaled_px) / 2.0
    gy = max(1.0, (pw - scaled_px) / 2.0 - y_lift)

    base = QImage(pw, pw, QImage.Format.Format_ARGB32_Premultiplied)
    base.fill(Qt.GlobalColor.transparent)
    bp = QPainter(base)
    bp.setRenderHint(QPainter.RenderHint.Antialiasing)
    bp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(bp, QRectF(gx, gy, scaled_px, scaled_px))
    bp.end()

    final = QImage(pw, pw, QImage.Format.Format_ARGB32_Premultiplied)
    final.fill(Qt.GlobalColor.transparent)
    fp = QPainter(final)
    for dy, blur_css, color in _halo_layers(meta, glyph, dark):
        silhouette = QImage(pw, pw, QImage.Format.Format_ARGB32_Premultiplied)
        silhouette.fill(Qt.GlobalColor.transparent)
        sp = QPainter(silhouette)
        sp.drawImage(QPointF(0.0, dy * dpr_val), base)
        sp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        sp.fillRect(silhouette.rect(), color)
        sp.end()
        fp.drawImage(0, 0, _blur_image(silhouette, blur_css * _BLUR_SCALE * dpr_val))
    fp.drawImage(0, 0, base)
    fp.end()

    pixmap = QPixmap.fromImage(final)
    pixmap.setDevicePixelRatio(dpr_val)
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
    x = rect.left() + (rect.width() - slot) / 2.0
    y = rect.top() + (rect.height() - slot) / 2.0
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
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
        self._agent_id = agent_id
        self._size = slot
        self._glyph_size = resolved_glyph
        self._active = active
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(slot, slot)

    @property
    def glyph_size(self) -> int:
        return self._glyph_size

    @property
    def slot_size(self) -> int:
        return self._size

    def set_agent(self, agent_id: str | None, *, active: bool | None = None) -> None:
        changed = agent_id != self._agent_id
        self._agent_id = agent_id
        if active is not None and active != self._active:
            self._active = active
            changed = True
        if changed:
            self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._size, self._size)

    def paintEvent(self, event):
        painter = QPainter(self)
        device = painter.device()
        target_dpr = float(device.devicePixelRatioF()) if device is not None else 1.0
        pixmap = render_agent_halo_pixmap(
            self._agent_id, size=self._size, glyph_size=self._glyph_size,
            dark=current_palette().dark, dpr=max(self.devicePixelRatioF(), target_dpr),
        )
        painter.drawPixmap(0, 0, pixmap)
        painter.end()


AgentBrandBadge = AgentBadgeWidget
