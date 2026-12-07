#!/usr/bin/env python3
"""Generate deterministic xxxhdpi 02-Tinted-Halo bare official agent icons (lossless VP8L WebP)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen
from PySide6.QtSvg import QSvgRenderer

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
RES = ROOT / "android/app/src/main/res"

# Logical layout: 64dp canvas with 40dp bare icon box (ratio 0.625, 12dp safe halo pad per side).
# Output is xxxhdpi (4px/dp -> 256x256 px), rendered with 4x supersampling (1024x1024) foreground.
CANVAS_DP = 64.0
GLYPH_DP = 40.0
DENSITY_SCALE = 4
SUPERSAMPLE = 4
CANVAS_PX = int(CANVAS_DP * DENSITY_SCALE)
MAX_ICON_BYTES = 48 * 1024

AG_PATH = (
    "M 12.006 3.02 q 1.736 -0.02 2.682 1.303 q 0.945 1.323 1.648 2.985 q 0.612 1.46 1.212 3.288 "
    "q 0.6 1.829 1.256 3.683 q 0.65 1.779 1.387 3.342 q 0.736 1.564 1.703 2.643 q 0.123 0.148 0.118 0.323 "
    "t -0.13 0.284 q -0.142 0.129 -0.31 0.135 t -0.31 -0.117 q -1.745 -1.627 -2.933 -3.434 "
    "q -1.189 -1.807 -2.296 -3.02 q -0.85 -0.95 -1.823 -1.51 q -0.972 -0.56 -2.204 -0.54 "
    "q -1.233 -0.02 -2.205 0.54 t -1.822 1.51 q -1.108 1.213 -2.296 3.02 T 2.75 20.889 "
    "q -0.14 0.123 -0.31 0.117 t -0.311 -0.135 q -0.123 -0.11 -0.129 -0.284 t 0.117 -0.323 "
    "q 0.967 -1.06 1.704 -2.633 t 1.387 -3.352 q 0.655 -1.854 1.255 -3.683 t 1.212 -3.288 "
    "q 0.704 -1.662 1.649 -2.985 t 2.682 -1.304 Z"
)
CODEX_PATH = (
    "M 22.282 9.821 a 6 6 0 0 0 -0.516 -4.91 a 6.05 6.05 0 0 0 -6.51 -2.9 A 6.065 6.065 0 0 0 4.981 4.18 "
    "a 6 6 0 0 0 -3.998 2.9 a 6.05 6.05 0 0 0 0.743 7.097 a 5.98 5.98 0 0 0 0.51 4.911 a 6.05 6.05 0 0 0 6.515 2.9 "
    "A 6 6 0 0 0 13.26 24 a 6.06 6.06 0 0 0 5.772 -4.206 a 6 6 0 0 0 3.997 -2.9 a 6.06 6.06 0 0 0 -0.747 -7.073 "
    "M 13.26 22.43 a 4.48 4.48 0 0 1 -2.876 -1.04 l 0.141 -0.081 l 4.779 -2.758 a 0.8 0.8 0 0 0 0.392 -0.681 "
    "v -6.737 l 2.02 1.168 a 0.07 0.07 0 0 1 0.038 0.052 v 5.583 a 4.504 4.504 0 0 1 -4.494 4.494 "
    "M 3.6 18.304 a 4.47 4.47 0 0 1 -0.535 -3.014 l 0.142 0.085 l 4.783 2.759 a 0.77 0.77 0 0 0 0.78 0 "
    "l 5.843 -3.369 v 2.332 a 0.08 0.08 0 0 1 -0.033 0.062 L 9.74 19.95 a 4.5 4.5 0 0 1 -6.14 -1.646 "
    "M 2.34 7.896 a 4.5 4.5 0 0 1 2.366 -1.973 V 11.6 a 0.77 0.77 0 0 0 0.388 0.677 l 5.815 3.354 "
    "l -2.02 1.168 a 0.08 0.08 0 0 1 -0.071 0 l -4.83 -2.786 A 4.504 4.504 0 0 1 2.34 7.872 z "
    "m 16.597 3.855 l -5.833 -3.387 L 15.119 7.2 a 0.08 0.08 0 0 1 0.071 0 l 4.83 2.791 "
    "a 4.494 4.494 0 0 1 -0.676 8.105 v -5.678 a 0.79 0.79 0 0 0 -0.407 -0.667 m 2.01 -3.023 l -0.141 -0.085 "
    "l -4.774 -2.782 a 0.78 0.78 0 0 0 -0.785 0 L 9.409 9.23 V 6.897 a 0.07 0.07 0 0 1 0.028 -0.061 "
    "l 4.83 -2.787 a 4.5 4.5 0 0 1 6.68 4.66 z m -12.64 4.135 l -2.02 -1.164 a 0.08 0.08 0 0 1 -0.038 -0.057 "
    "V 6.075 a 4.5 4.5 0 0 1 7.375 -3.453 l -0.142 0.08 L 8.704 5.46 a 0.8 0.8 0 0 0 -0.393 0.681 z "
    "m 1.097 -2.365 l 2.602 -1.5 l 2.607 1.5 v 2.999 l -2.597 1.5 l -2.607 -1.5 Z"
)
CLAUDE_PATH = (
    "M 4.7144 15.9555 l 4.7174 -2.6471 l 0.079 -0.2307 l -0.079 -0.1275 h -0.2307 l -0.7893 -0.0486 "
    "l -2.6956 -0.0729 l -2.3375 -0.0971 l -2.2646 -0.1214 l -0.5707 -0.1215 l -0.5343 -0.7042 l 0.0546 -0.3522 "
    "l 0.4797 -0.3218 l 0.686 0.0608 l 1.5179 0.1032 l 2.2767 0.1578 l 1.6514 0.0972 l 2.4468 0.255 h 0.3886 "
    "l 0.0546 -0.1579 l -0.1336 -0.0971 l -0.1032 -0.0972 L 6.973 9.8356 l -2.55 -1.6879 l -1.3356 -0.9714 "
    "l -0.7225 -0.4918 l -0.3643 -0.4614 l -0.1578 -1.0078 l 0.6557 -0.7225 l 0.8803 0.0607 l 0.2246 0.0607 "
    "l 0.8925 0.686 l 1.9064 1.4754 l 2.4893 1.8336 l 0.3643 0.3035 l 0.1457 -0.1032 l 0.0182 -0.0728 "
    "l -0.164 -0.2733 l -1.3539 -2.4467 l -1.445 -2.4893 l -0.6435 -1.032 l -0.17 -0.6194 "
    "c -0.0607 -0.255 -0.1032 -0.4674 -0.1032 -0.7285 L 6.287 0.1335 L 6.6997 0 l 0.9957 0.1336 l 0.419 0.3642 "
    "l 0.6192 1.4147 l 1.0018 2.2282 l 1.5543 3.0296 l 0.4553 0.8985 l 0.2429 0.8318 l 0.091 0.255 h 0.1579 "
    "v -0.1457 l 0.1275 -1.706 l 0.2368 -2.0947 l 0.2307 -2.6957 l 0.0789 -0.7589 l 0.3764 -0.9107 "
    "l 0.7468 -0.4918 l 0.5828 0.2793 l 0.4797 0.686 l -0.0668 0.4433 l -0.2853 1.8517 l -0.5586 2.9021 "
    "l -0.3643 1.9429 h 0.2125 l 0.2429 -0.2429 l 0.9835 -1.3053 l 1.6514 -2.0643 l 0.7286 -0.8196 "
    "l 0.85 -0.9046 l 0.5464 -0.4311 h 1.0321 l 0.759 1.1293 l -0.34 1.1657 l -1.0625 1.3478 l -0.8804 1.1414 "
    "l -1.2628 1.7 l -0.7893 1.36 l 0.0729 0.1093 l 0.1882 -0.0183 l 2.8535 -0.607 l 1.5421 -0.2794 "
    "l 1.8396 -0.3157 l 0.8318 0.3886 l 0.091 0.3946 l -0.3278 0.8075 l -1.967 0.4857 l -2.3072 0.4614 "
    "l -3.4364 0.8136 l -0.0425 0.0304 l 0.0486 0.0607 l 1.5482 0.1457 l 0.6618 0.0364 h 1.621 "
    "l 3.0175 0.2247 l 0.7892 0.522 l 0.4736 0.6376 l -0.079 0.4857 l -1.2142 0.6193 l -1.6393 -0.3886 "
    "l -3.825 -0.9107 l -1.3113 -0.3279 h -0.1822 v 0.1093 l 1.0929 1.0686 l 2.0035 1.8092 l 2.5075 2.3314 "
    "l 0.1275 0.5768 l -0.3218 0.4554 l -0.34 -0.0486 l -2.2039 -1.6575 l -0.85 -0.7468 l -1.9246 -1.621 "
    "h -0.1275 v 0.17 l 0.4432 0.6496 l 2.3436 3.5214 l 0.1214 1.0807 l -0.17 0.3521 l -0.6071 0.2125 "
    "l -0.6679 -0.1214 l -1.3721 -1.9246 L 14.38 17.959 l -1.1414 -1.9428 l -0.1397 0.079 l -0.674 7.2552 "
    "l -0.3156 0.3703 l -0.7286 0.2793 l -0.6071 -0.4614 l -0.3218 -0.7468 l 0.3218 -1.4753 l 0.3886 -1.9246 "
    "l 0.3157 -1.53 l 0.2853 -1.9004 l 0.17 -0.6314 l -0.0121 -0.0425 l -0.1397 0.0182 l -1.4328 1.9672 "
    "l -2.1796 2.9446 l -1.7243 1.8456 l -0.4128 0.164 l -0.7164 -0.3704 l 0.0667 -0.6618 l 0.4008 -0.5889 "
    "l 2.386 -3.0357 l 1.4389 -1.882 l 0.929 -1.0868 l -0.0062 -0.1579 h -0.0546 l -6.3385 4.1164 "
    "l -1.1293 0.1457 l -0.4857 -0.4554 l 0.0608 -0.7467 l 0.2307 -0.2429 l 1.9064 -1.3114 Z"
)
WORKBUDDY_HEAD_PATH = (
    "M 6.4 3.8 C 7.7 3.6 9.3 5.0 10.2 5.9 C 11.3 5.7 12.7 5.7 13.8 5.9 C 14.7 5.0 16.3 3.6 17.6 3.8 "
    "C 19.0 4.0 19.7 5.8 19.8 7.5 C 20.6 8.8 21.0 10.4 21.0 12.4 C 21.0 17.1 17.6 20.2 12.0 20.2 "
    "C 6.4 20.2 3.0 17.1 3.0 12.4 C 3.0 10.4 3.4 8.8 4.2 7.5 C 4.3 5.8 5.0 4.0 6.4 3.8 Z "
    "M 9.5 9.3 C 7.5 9.3 6.0 10.8 6.0 12.8 L 6.0 13.6 C 6.0 15.6 7.5 17.1 9.5 17.1 L 14.5 17.1 "
    "C 16.5 17.1 18.0 15.6 18.0 13.6 L 18.0 12.8 C 18.0 10.8 16.5 9.3 14.5 9.3 Z"
)
WORKBUDDY_EYES_PATH = (
    "M 9.6 11.1 C 10.26 11.1 10.8 11.64 10.8 12.3 L 10.8 14.1 C 10.8 14.76 10.26 15.3 9.6 15.3 "
    "C 8.94 15.3 8.4 14.76 8.4 14.1 L 8.4 12.3 C 8.4 11.64 8.94 11.1 9.6 11.1 Z "
    "M 14.4 11.1 C 15.06 11.1 15.6 11.64 15.6 12.3 L 15.6 14.1 C 15.6 14.76 15.06 15.3 14.4 15.3 "
    "C 13.74 15.3 13.2 14.76 13.2 14.1 L 13.2 12.3 C 13.2 11.64 13.74 11.1 14.4 11.1 Z"
)
QWEN_PATHS = (
    "M 10.60 3.65 Q 10.60 3.31 10.90 3.13 L 11.70 2.67 Q 12.00 2.50 12.30 2.67 L 19.32 6.73 Q 20.23 7.25 20.23 8.30 L 20.23 12.63 Q 20.23 13.68 19.32 13.15 L 11.51 8.64 Q 10.60 8.12 10.60 7.07 Z",
    "M 19.93 14.79 Q 20.23 14.96 20.23 15.30 L 20.23 16.40 Q 20.23 16.75 19.93 16.92 L 12.91 20.98 Q 12.00 21.50 11.09 20.98 L 7.34 18.81 Q 6.43 18.29 7.34 17.76 L 15.15 13.25 Q 16.06 12.73 16.97 13.25 Z",
    "M 5.63 17.46 Q 5.34 17.63 5.04 17.46 L 4.07 16.92 Q 3.77 16.75 3.77 16.40 L 3.77 8.30 Q 3.77 7.25 4.68 6.73 L 8.43 4.56 Q 9.34 4.04 9.34 5.09 L 9.34 14.11 Q 9.34 15.16 8.43 15.68 Z",
)
QODER_BACK = (
    "M 10.6 5.2 L 15.8 5.2 C 18.8 5.2 21.0 7.4 21.0 10.4 L 21.0 15.4 C 21.0 18.4 18.8 20.6 15.8 20.6 "
    "L 10.6 20.6 C 7.6 20.6 5.4 18.4 5.4 15.4 L 5.4 10.4 C 5.4 7.4 7.6 5.2 10.6 5.2 Z M 11.1 8.8 "
    "C 9.9 8.8 9.0 9.7 9.0 10.9 L 9.0 14.9 C 9.0 16.1 9.9 17.0 11.1 17.0 L 15.3 17.0 C 16.5 17.0 17.4 16.1 17.4 14.9 "
    "L 17.4 10.9 C 17.4 9.7 16.5 8.8 15.3 8.8 Z"
)
QODER_FRONT = (
    "M 8.2 2.8 L 13.4 2.8 C 16.4 2.8 18.6 5.0 18.6 8.0 L 18.6 13.0 C 18.6 16.0 16.4 18.2 13.4 18.2 "
    "L 8.2 18.2 C 5.2 18.2 3.0 16.0 3.0 13.0 L 3.0 8.0 C 3.0 5.0 5.2 2.8 8.2 2.8 Z M 8.7 6.4 "
    "C 7.5 6.4 6.6 7.3 6.6 8.5 L 6.6 12.5 C 6.6 13.7 7.5 14.6 8.7 14.6 L 12.9 14.6 C 14.1 14.6 15.0 13.7 15.0 12.5 "
    "L 15.0 8.5 C 15.0 7.3 14.1 6.4 12.9 6.4 Z"
)
QODER_TAIL = (
    "M 13.2 13.2 C 13.7 12.7 14.6 12.7 15.1 13.2 L 20.8 18.9 C 21.3 19.4 20.9 20.6 20.0 20.6 "
    "L 16.7 20.6 C 16.1 20.6 15.6 20.3 15.2 19.9 L 13.2 17.9 C 12.4 17.1 12.4 14.0 13.2 13.2 Z"
)
DEEPSEEK_PATH = (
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
MUTED_MONITOR_FILL = (
    "M 3.183 5.224 A 3.2 3.2 0 0 0 2.5 7.2 L 2.5 13.4 A 3.2 3.2 0 0 0 5.7 16.6 L 14.559 16.6 Z "
    "M 8.041 4.0 L 18.3 4.0 A 3.2 3.2 0 0 1 21.5 7.2 L 21.5 13.4 A 3.2 3.2 0 0 1 20.092 16.051 Z"
)
MUTED_MONITOR_RING = (
    "M 2.454 4.495 A 4.225 4.225 0 0 0 1.475 7.2 L 1.475 13.4 A 4.225 4.225 0 0 0 5.7 17.625 L 15.584 17.625 Z "
    "M 7.016 2.975 L 18.3 2.975 A 4.225 4.225 0 0 1 22.525 7.2 L 22.525 13.4 A 4.225 4.225 0 0 1 20.827 16.786 Z "
    "M 3.916 5.956 A 2.175 2.175 0 0 0 3.525 7.2 L 3.525 13.4 A 2.175 2.175 0 0 0 5.7 15.575 L 13.534 15.575 Z "
    "M 9.066 5.025 L 18.3 5.025 A 2.175 2.175 0 0 1 20.475 7.2 L 20.475 13.4 A 2.175 2.175 0 0 1 19.347 15.306 Z"
)


@dataclass(frozen=True)
class HaloIconSpec:
    key: str
    optical_scale: float
    light_rgb: tuple[int, int, int]
    light_alpha: float
    dark_rgb: tuple[int, int, int]
    dark_alpha: float


CORE_HALO_SPECS: tuple[HaloIconSpec, ...] = (
    HaloIconSpec("antigravity", 1.02, (66, 133, 244), 0.24, (99, 161, 255), 0.30),
    HaloIconSpec("codex", 0.96, (15, 23, 42), 0.18, (226, 232, 240), 0.14),
    HaloIconSpec("claude", 0.98, (217, 119, 87), 0.26, (234, 146, 116), 0.30),
    HaloIconSpec("workbuddy", 1.04, (14, 199, 168), 0.25, (36, 230, 192), 0.28),
    HaloIconSpec("kimi", 1.02, (35, 137, 255), 0.25, (68, 155, 255), 0.30),
    HaloIconSpec("zcode", 0.90, (15, 23, 42), 0.18, (226, 232, 240), 0.14),
    HaloIconSpec("qwen", 0.98, (8, 45, 255), 0.22, (91, 123, 255), 0.29),
    HaloIconSpec("qoder", 0.98, (42, 219, 92), 0.24, (66, 234, 116), 0.27),
    HaloIconSpec("deepseek", 0.98, (77, 107, 254), 0.25, (115, 140, 255), 0.30),
    HaloIconSpec("system_idle", 1.00, (37, 130, 244), 0.23, (80, 176, 255), 0.28),
)
FALLBACK_HALO_SPECS: tuple[HaloIconSpec, ...] = (
    HaloIconSpec("unknown", 0.96, (15, 23, 42), 0.16, (192, 210, 232), 0.14),
    HaloIconSpec("system_muted", 1.00, (90, 106, 130), 0.14, (148, 168, 196), 0.16),
)
ALL_HALO_SPECS: tuple[HaloIconSpec, ...] = CORE_HALO_SPECS + FALLBACK_HALO_SPECS


def build_official_svg(key: str, dark: bool) -> str:
    s = "d" if dark else "l"
    if key == "antigravity":
        b0, b1 = ("#63A1FF" if dark else "#4E8EF7"), "#4285F4"
        g, y, r = ("#42BE65" if dark else "#34A853"), ("#FCC934" if dark else "#FBBC05"), ("#F25A4E" if dark else "#EA4335")
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<linearGradient id="ag-{s}-b" gradientUnits="userSpaceOnUse" x1="1" y1="21.5" x2="23" y2="2.5">'
            f'<stop offset="0%" stop-color="{b0}"/><stop offset="100%" stop-color="{b1}"/></linearGradient>'
            f'<radialGradient id="ag-{s}-g" gradientUnits="userSpaceOnUse" cx="7.4" cy="10.4" r="7.5">'
            f'<stop offset="0%" stop-color="{g}" stop-opacity="0.98"/><stop offset="58%" stop-color="{g}" stop-opacity="0.60"/>'
            f'<stop offset="100%" stop-color="{b1}" stop-opacity="0"/></radialGradient>'
            f'<radialGradient id="ag-{s}-y" gradientUnits="userSpaceOnUse" cx="10.6" cy="4.2" r="6.3">'
            f'<stop offset="0%" stop-color="{y}" stop-opacity="1"/><stop offset="56%" stop-color="{y}" stop-opacity="0.74"/>'
            f'<stop offset="100%" stop-color="{y}" stop-opacity="0"/></radialGradient>'
            f'<radialGradient id="ag-{s}-r" gradientUnits="userSpaceOnUse" cx="15.9" cy="6.9" r="7.3">'
            f'<stop offset="0%" stop-color="{r}" stop-opacity="0.98"/><stop offset="58%" stop-color="{r}" stop-opacity="0.62"/>'
            f'<stop offset="100%" stop-color="{b1}" stop-opacity="0"/></radialGradient></defs>'
            f'<path d="{AG_PATH}" fill="url(#ag-{s}-b)"/><path d="{AG_PATH}" fill="url(#ag-{s}-g)"/>'
            f'<path d="{AG_PATH}" fill="url(#ag-{s}-y)"/><path d="{AG_PATH}" fill="url(#ag-{s}-r)"/></svg>'
        )
    if key == "codex":
        c = "#F8FAFC" if dark else "#111318"
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{CODEX_PATH}" fill="{c}"/></g></svg>'
    if key == "claude":
        c = "#EA9274" if dark else "#D97757"
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{CLAUDE_PATH}" fill="{c}"/></g></svg>'
    if key == "workbuddy":
        c0, c1 = ("#24E6C0", "#0CE09A") if dark else ("#0EC7A8", "#00C885")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<linearGradient id="wb-{s}" gradientUnits="userSpaceOnUse" x1="3.5" y1="4" x2="20.5" y2="20.5">'
            f'<stop offset="0%" stop-color="{c0}"/><stop offset="100%" stop-color="{c1}"/></linearGradient></defs>'
            f'<g transform="rotate(-14 12 12)"><path d="{WORKBUDDY_HEAD_PATH}" fill="url(#wb-{s})" fill-rule="evenodd"/>'
            f'<path d="{WORKBUDDY_EYES_PATH}" fill="url(#wb-{s})"/></g></svg>'
        )
    if key == "kimi":
        h0, h1, h2 = ("#2991FF", "#5AAAFF", "#85C3FF") if dark else ("#117DFB", "#449BFF", "#77B6FF")
        dot, bar, cur = ("#5AA7FF", "#0D3D6E", "#57AEFF") if dark else ("#1783FF", "#002E58", "#007CFF")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<radialGradient id="km-{s}" gradientUnits="userSpaceOnUse" cx="9.4" cy="9.6" r="9.4">'
            f'<stop offset="0%" stop-color="{h0}"/><stop offset="76%" stop-color="{h1}"/><stop offset="100%" stop-color="{h2}"/>'
            f'</radialGradient></defs><circle cx="10.4" cy="11.0" r="7.5" fill="url(#km-{s})"/>'
            f'<path d="M 19.6 2.5 C 20.95 2.5 22.0 3.55 22.0 4.9 C 22.0 6.25 20.95 7.3 19.6 7.3 L 18.1 7.3 '
            f'C 17.65 7.3 17.3 6.95 17.3 6.5 L 17.3 4.9 C 17.3 3.55 18.35 2.5 19.6 2.5 Z" fill="{dot}"/>'
            '<g transform="rotate(-8 10.6 9.8)"><rect x="7.4" y="7.5" width="2.0" height="4.2" rx="1.0" fill="#FFFFFF"/>'
            '<rect x="11.7" y="7.5" width="2.0" height="4.2" rx="1.0" fill="#FFFFFF"/></g>'
            f'<rect x="2.2" y="14.4" width="19.4" height="7.1" rx="2.9" fill="{bar}"/>'
            '<path d="M 6.0 16.3 L 8.6 17.95 L 6.0 19.6" stroke="#FFFFFF" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<line x1="10.8" y1="19.5" x2="14.7" y2="19.5" stroke="{cur}" stroke-width="1.75" stroke-linecap="round"/></svg>'
        )
    if key == "zcode":
        c = "#F8FAFC" if dark else "#111318"
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<path d="M 3.4 3.6 L 13.4 3.6 L 10.35 7.8 L 3.4 7.8 Z" fill="{c}"/>'
            f'<path d="M 15.6 3.6 L 20.6 3.6 L 8.4 20.4 L 3.4 20.4 Z" fill="{c}"/>'
            f'<path d="M 13.65 16.2 L 20.6 16.2 L 20.6 20.4 L 10.6 20.4 Z" fill="{c}"/></svg>'
        )
    if key == "qwen":
        c = "#5B7BFF" if dark else "#082DFF"
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">' + "".join(f'<path d="{p}" fill="{c}"/>' for p in QWEN_PATHS) + "</svg>"
    if key == "qoder":
        top, bot, back = ("#58F386", "#2ADB5C", "#42EA74") if dark else ("#32E364", "#1CC74F", "#2ADB5C")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<linearGradient id="qd-{s}" gradientUnits="userSpaceOnUse" x1="3" y1="3" x2="21" y2="21">'
            f'<stop offset="0%" stop-color="{top}"/><stop offset="100%" stop-color="{bot}"/></linearGradient></defs>'
            f'<path d="{QODER_BACK}" fill="{back}" fill-opacity="0.46" fill-rule="evenodd"/>'
            f'<path d="{QODER_FRONT}" fill="url(#qd-{s})" fill-rule="evenodd"/>'
            f'<path d="{QODER_TAIL}" fill="url(#qd-{s})"/></svg>'
        )
    if key == "deepseek":
        c = "#738CFF" if dark else "#4D6BFE"
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{DEEPSEEK_PATH}" fill="{c}" fill-rule="evenodd"/></g></svg>'
        )
    if key == "system_idle":
        g0, g1, fc, fa = ("#78B8FF", "#2CE2C8", "#48A0FF", "0.18") if dark else ("#2575F5", "#0EB4A6", "#2575F5", "0.11")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<linearGradient id="si-{s}" gradientUnits="userSpaceOnUse" x1="2" y1="4" x2="22" y2="20">'
            f'<stop offset="0%" stop-color="{g0}"/><stop offset="100%" stop-color="{g1}"/></linearGradient></defs>'
            f'<rect x="2.5" y="4.0" width="19" height="12.6" rx="3.2" ry="3.2" fill="{fc}" fill-opacity="{fa}" stroke="url(#si-{s})" stroke-width="2.1"/>'
            f'<path d="M 9.2 10.4 L 11.2 12.4 L 15.0 8.5" stroke="url(#si-{s})" stroke-width="2.15" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<line x1="8.2" y1="20.0" x2="15.8" y2="20.0" stroke="url(#si-{s})" stroke-width="2.15" stroke-linecap="round"/></svg>'
        )
    if key == "system_muted":
        c, fa = ("#9CB0CA", "0.10") if dark else ("#687A94", "0.08")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<path d="{MUTED_MONITOR_FILL}" fill="{c}" fill-opacity="{fa}"/>'
            f'<path d="{MUTED_MONITOR_RING}" fill="{c}" fill-rule="evenodd"/>'
            f'<line x1="8.2" y1="20.0" x2="15.8" y2="20.0" stroke="{c}" stroke-width="2.05" stroke-linecap="round" stroke-opacity="0.75"/>'
            f'<path d="M 4.8 3.8 L 19.2 18.2" stroke="{c}" stroke-width="2.1" stroke-linecap="round"/></svg>'
        )
    if key == "unknown":
        c = "#C0D2E8" if dark else "#44556E"
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<path d="M7,4.5 H17 A4,4 0 0,1 21,8.5 V15.5 A4,4 0 0,1 17,19.5 H7 A4,4 0 0,1 3,15.5 V8.5 A4,4 0 0,1 7,4.5 Z" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M8,10 L10.8,12.2 L8,14.4" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M13,14.4 H16" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
        )
    raise ValueError(f"Unsupported icon key: {key}")


def _boxes_for_gauss(sigma: float, passes: int = 4) -> list[int]:
    if sigma <= 0.15:
        return []
    wl = max(1, int(math.floor(math.sqrt((12.0 * sigma * sigma / passes) + 1.0))))
    if wl % 2 == 0:
        wl -= 1
    wl = max(1, wl)
    m = int(round((12.0 * sigma * sigma - passes * wl * wl - 4.0 * passes * wl - 3.0 * passes) / (-4.0 * wl - 4.0)))
    return [wl if i < m else wl + 2 for i in range(passes)]


def _box_blur_axis(src: list[float], w: int, h: int, radius: int, horizontal: bool) -> list[float]:
    if radius <= 0:
        return src[:]
    inv = 1.0 / (2 * radius + 1)
    dst = [0.0] * (w * h)
    outer, inner = (h, w) if horizontal else (w, h)
    for o in range(outer):
        acc = 0.0
        for i in range(min(inner, radius + 1)):
            acc += src[o * w + i if horizontal else i * w + o]
        for i in range(inner):
            dst[o * w + i if horizontal else i * w + o] = acc * inv
            add_i, sub_i = i + radius + 1, i - radius
            if add_i < inner:
                acc += src[o * w + add_i if horizontal else add_i * w + o]
            if sub_i >= 0:
                acc -= src[o * w + sub_i if horizontal else sub_i * w + o]
    return dst


def _gaussian_blur_alpha(alpha: list[float], w: int, h: int, sigma: float) -> list[float]:
    buf = alpha[:]
    for width in _boxes_for_gauss(sigma, passes=4):
        r = (width - 1) // 2
        if r > 0:
            buf = _box_blur_axis(_box_blur_axis(buf, w, h, r, True), w, h, r, False)
    return buf


def _shift_y_linear(alpha: list[float], w: int, h: int, dy: float) -> list[float]:
    out = [0.0] * (w * h)
    for y in range(h):
        sy = y - dy
        y0 = int(math.floor(sy))
        frac = sy - y0
        row_out = y * w
        if 0 <= y0 < h:
            w0, row0 = 1.0 - frac, y0 * w
            for x in range(w):
                out[row_out + x] += alpha[row0 + x] * w0
        if 0 <= y0 + 1 < h and frac > 0.0:
            row1 = (y0 + 1) * w
            for x in range(w):
                out[row_out + x] += alpha[row1 + x] * frac
    return out


def _render_foreground(spec: HaloIconSpec, dark: bool) -> QImage:
    ss_canvas = CANVAS_PX * SUPERSAMPLE
    glyph_ss = GLYPH_DP * spec.optical_scale * DENSITY_SCALE * SUPERSAMPLE
    origin = (ss_canvas - glyph_ss) * 0.5
    hi = QImage(ss_canvas, ss_canvas, QImage.Format.Format_ARGB32_Premultiplied)
    hi.fill(0)
    renderer = QSvgRenderer(QByteArray(build_official_svg(spec.key, dark).encode("utf-8")))
    if not renderer.isValid():
        raise RuntimeError(f"Invalid SVG for {spec.key} (dark={dark})")
    painter = QPainter(hi)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(origin, origin, glyph_ss, glyph_ss))
    painter.end()
    return hi.scaled(
        CANVAS_PX, CANVAS_PX, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation,
    ).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def _shadow_image(alpha: list[float], w: int, h: int, rgb: tuple[int, int, int], strength: float) -> QImage:
    r, g, b = rgb
    buf = bytearray(w * h * 4)
    for idx, a_val in enumerate(alpha):
        a = min(255, max(0, int(round(a_val * strength * 255.0))))
        if a == 0:
            continue
        off = idx * 4
        buf[off], buf[off + 1], buf[off + 2], buf[off + 3] = (b * a + 127) // 255, (g * a + 127) // 255, (r * a + 127) // 255, a
    return QImage(bytes(buf), w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()


def render_halo_icon(spec: HaloIconSpec, dark: bool) -> QImage:
    fg = _render_foreground(spec, dark)
    raw = bytes(fg.constBits())
    alpha = [raw[i * 4 + 3] / 255.0 for i in range(CANVAS_PX * CANVAS_PX)]
    if dark:
        c_dy, c_sig, c_rgb, c_a = 0.9 * DENSITY_SCALE, 0.6 * DENSITY_SCALE, (2, 6, 14), 0.42
        h_dy, h_sig, h_rgb, h_a = 2.4 * DENSITY_SCALE, 3.6 * DENSITY_SCALE, spec.dark_rgb, spec.dark_alpha
    else:
        c_dy, c_sig, c_rgb, c_a = 0.9 * DENSITY_SCALE, 0.55 * DENSITY_SCALE, (15, 23, 42), 0.10
        h_dy, h_sig, h_rgb, h_a = 3.0 * DENSITY_SCALE, 3.3 * DENSITY_SCALE, spec.light_rgb, spec.light_alpha
    halo_field = _gaussian_blur_alpha(_shift_y_linear(alpha, CANVAS_PX, CANVAS_PX, h_dy), CANVAS_PX, CANVAS_PX, h_sig)
    contact_field = _gaussian_blur_alpha(_shift_y_linear(alpha, CANVAS_PX, CANVAS_PX, c_dy), CANVAS_PX, CANVAS_PX, c_sig)

    out = QImage(CANVAS_PX, CANVAS_PX, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(0)
    painter = QPainter(out)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.drawImage(0, 0, _shadow_image(halo_field, CANVAS_PX, CANVAS_PX, h_rgb, h_a))
    painter.drawImage(0, 0, _shadow_image(contact_field, CANVAS_PX, CANVAS_PX, c_rgb, c_a))
    painter.drawImage(0, 0, fg)
    painter.end()
    final = out.convertToFormat(QImage.Format.Format_ARGB32)
    max_edge = max(
        max(((final.pixel(x, 0) >> 24) & 0xFF, (final.pixel(x, CANVAS_PX - 1) >> 24) & 0xFF) for x in range(CANVAS_PX))
        + max(((final.pixel(0, y) >> 24) & 0xFF, (final.pixel(CANVAS_PX - 1, y) >> 24) & 0xFF) for y in range(CANVAS_PX))
    )
    if max_edge > 1:
        raise AssertionError(f"Halo clipped on outer border for {spec.key} (dark={dark}): max_edge={max_edge}")
    return final


def _write_verification_sheet(sheet_path: Path, rendered: dict[tuple[str, bool], QImage]) -> None:
    cols, cell_w, cell_h, pad = len(ALL_HALO_SPECS), 128, 152, 20
    sheet = QImage(cols * cell_w + pad * 2, cell_h * 2 + pad * 3 + 34, QImage.Format.Format_ARGB32)
    sheet.fill(QColor("#E2E8F0"))
    p = QPainter(sheet)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    for row_idx, (dark, bg_hex, fg_hex, title) in enumerate((
        (False, "#FFFFFF", "#0F172A", "Light Ceramic Porcelain (drawable-xxxhdpi · 02 Tinted Halo)"),
        (True, "#151B27", "#F1F5F9", "Dark Carbon Ink (drawable-night-xxxhdpi · 02 Ambient Glow)"),
    )):
        y0 = pad + row_idx * (cell_h + pad + 16)
        p.fillRect(pad, y0, cols * cell_w, cell_h + 16, QColor(bg_hex))
        p.setPen(QPen(QColor("#94A3B8" if not dark else "#334155"), 1))
        p.drawRect(pad, y0, cols * cell_w, cell_h + 16)
        p.setPen(QColor(fg_hex))
        p.setFont(QFont("PingFang SC", 11, QFont.Weight.Bold))
        p.drawText(pad + 12, y0 + 20, title)
        for col_idx, spec in enumerate(ALL_HALO_SPECS):
            cx, cy = pad + col_idx * cell_w, y0 + 28
            p.drawImage(QRectF(cx + 12, cy + 4, 104, 104), rendered[(spec.key, dark)])
            p.setPen(QColor(fg_hex))
            p.setFont(QFont("Menlo", 9))
            p.drawText(QRectF(cx, cy + 110, cell_w, 24), Qt.AlignmentFlag.AlignCenter, spec.key)
    p.end()
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    if not sheet.save(str(sheet_path), "PNG"):
        raise RuntimeError(f"Failed to save verification sheet {sheet_path}")


def generate_all(preview_sheet: Path | None = None) -> dict[str, str]:
    digests: dict[str, str] = {}
    rendered: dict[tuple[str, bool], QImage] = {}
    for dark, folder in ((False, "drawable-xxxhdpi"), (True, "drawable-night-xxxhdpi")):
        out_dir = RES / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        for spec in ALL_HALO_SPECS:
            img = render_halo_icon(spec, dark)
            rendered[(spec.key, dark)] = img
            out_path = out_dir / f"ic_halo_agent_{spec.key}.webp"
            if not img.save(str(out_path), "WEBP", 100):
                raise RuntimeError(f"Failed to save {out_path}")
            raw = out_path.read_bytes()
            if raw[:4] != b"RIFF" or raw[8:12] != b"WEBP" or raw[12:16] != b"VP8L":
                raise AssertionError(f"{out_path} is not lossless VP8L WebP")
            if len(raw) > MAX_ICON_BYTES:
                raise AssertionError(f"{out_path} exceeds {MAX_ICON_BYTES} bytes ({len(raw)})")
            digests[f"{folder}/{out_path.name}"] = hashlib.sha256(raw).hexdigest()
    if preview_sheet is not None:
        _write_verification_sheet(preview_sheet, rendered)
    return digests


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-determinism", action="store_true", help="Run twice and assert identical SHA-256")
    parser.add_argument("--preview-sheet", type=Path, default=None, help="Optional PNG verification collage output")
    args = parser.parse_args(argv)
    _app = QGuiApplication.instance() or QGuiApplication([])
    first = generate_all(preview_sheet=args.preview_sheet)
    if args.verify_determinism:
        second = generate_all(preview_sheet=None)
        if first != second:
            raise AssertionError("Non-deterministic WebP output detected across consecutive runs")
    total_bytes = sum((RES / rel).stat().st_size for rel in first)
    print(f"Generated {len(first)} lossless VP8L halo icons ({total_bytes / 1024:.1f} KB total, deterministic=OK).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
