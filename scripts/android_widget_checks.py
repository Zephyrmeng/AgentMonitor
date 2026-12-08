"""Static widget resource, 9-patch, halo WebP, preview WebP, manifest, layout and file-size checks."""

from __future__ import annotations

from pathlib import Path
import struct
from xml.etree import ElementTree
import zlib


NINE_PATCH_SURFACES: tuple[str, ...] = (
    "widget_pure_white_bg",
    "widget_low_fx_bg",
    "widget_single_pure_white_bg",
    "widget_single_low_fx_bg",
    "widget_single_right_zone_pure_white_bg",
)

REMOVED_NINE_PATCH_SURFACES: tuple[str, ...] = (
    "widget_translucent_bg",
    "widget_clear_bg",
    "widget_glass_bg",
    "widget_single_translucent_bg",
    "widget_single_clear_bg",
    "widget_single_right_zone_bg",
)

REMOVED_BADGE_BRANDS: tuple[str, ...] = (
    "antigravity", "codex", "claude", "workbuddy", "codebuddy", "kimi",
    "zcode", "qwen", "qoder", "deepseek", "unknown", "system",
)

CORE_HALO_ICONS: tuple[str, ...] = (
    "antigravity", "codex", "claude", "workbuddy", "codebuddy", "kimi",
    "zcode", "qwen", "qoder", "deepseek", "system_idle",
)
ALL_HALO_ICONS: tuple[str, ...] = CORE_HALO_ICONS + ("unknown", "system_muted")
HALO_ICON_SIZE = (256, 256)
HALO_ICON_MAX_BYTES = 48 * 1024

PREVIEW_IMAGE_SPECS: dict[str, tuple[int, int]] = {
    "widget_preview_img_2x1": (504, 213),
    "widget_preview_img_4x1": (1032, 213),
    "widget_preview_img_4x2": (1044, 510),
    "widget_preview_img_4x3": (1044, 798),
}
PREVIEW_SINGLE_MAX_BYTES = 64 * 1024
PREVIEW_TOTAL_MAX_BYTES = 320 * 1024

ALLOWED_REMOTE_VIEWS = {"FrameLayout", "LinearLayout", "ViewFlipper", "TextView", "ImageView"}
MAX_FILE_LINES = 500


def _read_png_rgba(path: Path, check) -> tuple[int, int, bytearray]:
    raw, pos, idat, w, h = path.read_bytes(), 8, bytearray(), 0, 0
    check(raw[:8] == b"\x89PNG\r\n\x1a\n", f"{path} invalid PNG signature")
    while pos < len(raw):
        length = struct.unpack(">I", raw[pos:pos + 4])[0]
        ctype, chunk = raw[pos + 4:pos + 8], raw[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, bd, ct, _, _, inter = struct.unpack(">IIBBBBB", chunk)
            check((bd, ct, inter) == (8, 6, 0), f"{path} requires 8-bit RGBA non-interlaced PNG")
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    data, stride = zlib.decompress(bytes(idat)), w * 4
    out, prev = bytearray(h * stride), bytearray(stride)
    for y in range(h):
        flt = data[y * (stride + 1)]
        row = bytearray(data[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = row[i - 4] if i >= 4 else 0
            b = prev[i]
            c = prev[i - 4] if i >= 4 else 0
            delta = (
                0,
                a,
                b,
                (a + b) >> 1,
                a if abs(b - c) <= abs(a - c) and abs(b - c) <= abs(a + b - 2 * c)
                else b if abs(a - c) <= abs(a + b - 2 * c) else c,
            )[flt]
            row[i] = (row[i] + delta) & 0xFF
        out[y * stride:(y + 1) * stride], prev = row, row
    return w, h, out


def _read_webp_meta(path: Path, check) -> tuple[int, int, bool, bytes]:
    raw = path.read_bytes()
    check(len(raw) >= 30 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP", f"{path} invalid WebP container")
    chunk = raw[12:16]
    if chunk == b"VP8L":
        check(raw[20] == 0x2F, f"{path} invalid VP8L signature byte")
        bits = struct.unpack("<I", raw[21:25])[0]
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        has_alpha = bool((bits >> 28) & 1)
        return w, h, has_alpha, chunk
    if chunk == b"VP8X":
        has_alpha = bool(raw[20] & 0x10)
        w = 1 + int.from_bytes(raw[24:27], "little")
        h = 1 + int.from_bytes(raw[27:30], "little")
        return w, h, has_alpha, chunk
    raise AssertionError(f"{path} uses unsupported WebP chunk {chunk!r} (expected lossless VP8L)")


def check_halo_icons(source_dir: Path, check) -> None:
    check(len(CORE_HALO_ICONS) == 11, "Expected 11 core tinted-halo icons (22 day/night assets)")
    for key in ALL_HALO_ICONS:
        for conflict_dir in ("drawable", "drawable-night", "drawable-nodpi", "drawable-night-nodpi"):
            for ext in (".webp", ".png", ".xml"):
                check(
                    not (source_dir / f"res/{conflict_dir}/ic_halo_agent_{key}{ext}").exists(),
                    f"Conflicting halo icon in {conflict_dir}: ic_halo_agent_{key}{ext}",
                )
        for res_dir in ("drawable-xxxhdpi", "drawable-night-xxxhdpi"):
            path = source_dir / f"res/{res_dir}/ic_halo_agent_{key}.webp"
            check(path.is_file(), f"Missing tinted-halo icon {path}")
            w, h, has_alpha, chunk = _read_webp_meta(path, check)
            check(chunk == b"VP8L", f"{path} must be lossless VP8L WebP")
            check((w, h) == HALO_ICON_SIZE, f"{path} size {(w, h)} != {HALO_ICON_SIZE}")
            check(has_alpha, f"{path} must carry an alpha channel")
            check(path.stat().st_size <= HALO_ICON_MAX_BYTES, f"{path} exceeds {HALO_ICON_MAX_BYTES} bytes")


def check_widget_previews(source_dir: Path, check) -> None:
    total_bytes = 0
    for name, expected_size in PREVIEW_IMAGE_SPECS.items():
        for conflict_dir in ("drawable", "drawable-night", "drawable-xxxhdpi", "drawable-night-xxxhdpi"):
            for ext in (".webp", ".png", ".xml"):
                check(
                    not (source_dir / f"res/{conflict_dir}/{name}{ext}").exists(),
                    f"Conflicting preview image in {conflict_dir}: {name}{ext}",
                )
        for res_dir in ("drawable-nodpi", "drawable-night-nodpi"):
            path = source_dir / f"res/{res_dir}/{name}.webp"
            check(path.is_file(), f"Missing widget picker preview {path}")
            w, h, has_alpha, chunk = _read_webp_meta(path, check)
            check(chunk == b"VP8L", f"{path} must be lossless VP8L WebP")
            check((w, h) == expected_size, f"{path} size {(w, h)} != {expected_size}")
            check(has_alpha, f"{path} must carry transparent safe margin alpha")
            size_bytes = path.stat().st_size
            check(size_bytes <= PREVIEW_SINGLE_MAX_BYTES, f"{path} exceeds 64KB ({size_bytes} bytes)")
            total_bytes += size_bytes
    check(total_bytes <= PREVIEW_TOTAL_MAX_BYTES, f"8 widget previews exceed 320KB ({total_bytes} bytes)")


def check_widget_surfaces(source_dir: Path, ns: str, check) -> None:
    clear_px, black_px = b"\x00\x00\x00\x00", b"\x00\x00\x00\xff"
    for name in NINE_PATCH_SURFACES:
        for old_dir in ("drawable", "drawable-night"):
            check(not (source_dir / f"res/{old_dir}/{name}.xml").exists(), f"Conflicting legacy {old_dir}/{name}.xml")
        for res_dir in ("drawable-xxxhdpi", "drawable-night-xxxhdpi"):
            path = source_dir / f"res/{res_dir}/{name}.9.png"
            check(path.is_file(), f"Missing 9-patch {path}")
            w, h, buf = _read_png_rgba(path, check)
            px = lambda x, y: bytes(buf[(y * w + x) * 4:(y * w + x) * 4 + 4])
            check(
                all(px(x, y) == clear_px for x, y in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))),
                f"{path} non-transparent 9-patch corner",
            )
            for edge, coords, full in (
                ("top", [(x, 0) for x in range(1, w - 1)], False),
                ("left", [(0, y) for y in range(1, h - 1)], False),
                ("bottom", [(x, h - 1) for x in range(1, w - 1)], True),
                ("right", [(w - 1, y) for y in range(1, h - 1)], True),
            ):
                vals = [px(*pt) for pt in coords]
                check(all(v in (clear_px, black_px) for v in vals), f"{path} illegal {edge} border pixel")
                marks = [idx for idx, v in enumerate(vals) if v == black_px]
                check(marks and marks[-1] - marks[0] + 1 == len(marks), f"{path} invalid {edge} mark run")
                check(
                    len(marks) == len(coords) if full else 0 < marks[0] and marks[-1] < len(coords) - 1,
                    f"{path} {edge} mark out of range",
                )
    for dead in REMOVED_NINE_PATCH_SURFACES:
        for res_dir in ("drawable-xxxhdpi", "drawable-night-xxxhdpi"):
            check(not (source_dir / f"res/{res_dir}/{dead}.9.png").exists(), f"Redundant surface {res_dir}/{dead}.9.png must be removed")
    for dot in ("attention", "failed", "running"):
        check(not (source_dir / f"res/drawable/widget_status_dot_{dot}.xml").exists(), f"Status dot {dot} must be removed")
    for brand in REMOVED_BADGE_BRANDS:
        check(
            not (source_dir / f"res/drawable/widget_badge_bg_{brand}.xml").exists(),
            f"Legacy boxed badge widget_badge_bg_{brand}.xml must be removed",
        )
    for dead_xml in ("widget_divider_glass.xml", "widget_preview_tray_glass_bg.xml"):
        check(not (source_dir / f"res/drawable/{dead_xml}").exists(), f"Redundant drawable {dead_xml} must be removed")
    check_halo_icons(source_dir, check)
    check_widget_previews(source_dir, check)


def _check_receiver(manifest, name: str, info_name: str, ns: str, check, label: str | None = None) -> None:
    matches = manifest.findall(f"application/receiver[@{ns}name='.{name}']")
    check(len(matches) == 1, f"Expected one {name}")
    decl = matches[0]
    check(decl.get(ns + "exported") == "false", f"{name} must be package-private")
    if label is not None:
        check(decl.get(ns + "label") == label, f"{name} requires label={label}")
    check(
        decl.find(f"intent-filter/action[@{ns}name='android.appwidget.action.APPWIDGET_UPDATE']") is not None,
        f"{name} lacks the widget update action",
    )
    meta = decl.findall(f"meta-data[@{ns}name='android.appwidget.provider']")
    check(len(meta) == 1 and meta[0].get(ns + "resource") == f"@xml/{info_name}", f"{name} must reference {info_name}")


def _check_bottom_aligned_card_layout(layout_path: Path, expected_height: str, ns: str, check) -> None:
    check(layout_path.is_file(), f"Missing widget layout {layout_path.name}")
    layout_text = layout_path.read_text(encoding="utf-8")
    check("slide_status_dot" not in layout_text and "widget_status_dot_" not in layout_text,
          f"{layout_path.name} must not contain corner status dots")
    check("widget_badge_bg_" not in layout_text and "slide_badge_bg" not in layout_text,
          f"{layout_path.name} must not contain boxed badge frames")
    layout_root = ElementTree.parse(layout_path).getroot()
    for node in layout_root.iter():
        check(node.tag in ALLOWED_REMOTE_VIEWS, f"Non-whitelisted RemoteViews tag {node.tag} in {layout_path.name}")
    check(
        layout_root.tag == "FrameLayout" and layout_root.get(ns + "background") is None,
        f"{layout_path.name} outer container must be a transparent FrameLayout",
    )
    cards = list(layout_root)
    check(
        len(cards) == 1 and cards[0].get(ns + "layout_height") == expected_height
        and cards[0].get(ns + "layout_gravity") == "bottom",
        f"{layout_path.name} card container must be {expected_height} high and bottom-aligned",
    )


def _check_widget_strings(source_dir: Path, check) -> None:
    strings = {
        node.attrib["name"]: (node.text or "").strip()
        for node in ElementTree.parse(source_dir / "res/values/strings.xml").getroot().findall("string")
    }
    for key, expected in (
        ("widget_mini_name", "状态 · 2×1"),
        ("widget_strip_name", "横条 · 4×1"),
        ("widget_compact_name", "精简 · 4×2"),
        ("widget_name", "全览 · 4×3"),
    ):
        check(strings.get(key) == expected, f"strings.xml {key}={strings.get(key)!r} != {expected!r}")


def check_widget_structure(manifest, source_dir: Path, kotlin_dir: Path, ns: str, check) -> None:
    _check_widget_strings(source_dir, check)

    # 4 multi-row native AppWidgetProviders (2 primary Pure White + 2 retired legacy comparison hidden from picker)
    pure_white_source = (kotlin_dir / "AgentPureWhiteWidgets.kt").read_text(encoding="utf-8")
    for receiver, source_file, provider, label_res, rows, height, preview_img, preview_layout, retired in (
        ("AgentStatusWidgetReceiver", kotlin_dir / "AgentStatusWidgetReceiver.kt",
         "agent_status_widget_info", "@string/widget_name", "3", "154dp", "@drawable/widget_preview_img_4x3", "@layout/widget_preview_4x3", False),
        ("AgentCompactWidgetReceiver", kotlin_dir / "AgentCompactWidgetReceiver.kt",
         "agent_compact_widget_info", "@string/widget_compact_name", "2", "108dp", "@drawable/widget_preview_img_4x2", "@layout/widget_preview_4x2", False),
        ("AgentStatusWhiteWidgetReceiver", kotlin_dir / "AgentPureWhiteWidgets.kt",
         "agent_status_white_widget_info", "@string/widget_status_white_name", "3", "154dp", "@drawable/widget_preview_img_4x3", "@layout/widget_preview_4x3", True),
        ("AgentCompactWhiteWidgetReceiver", kotlin_dir / "AgentPureWhiteWidgets.kt",
         "agent_compact_white_widget_info", "@string/widget_compact_white_name", "2", "108dp", "@drawable/widget_preview_img_4x2", "@layout/widget_preview_4x2", True),
    ):
        _check_receiver(manifest, receiver, provider, ns, check, label_res)
        src = pure_white_source if source_file.name == "AgentPureWhiteWidgets.kt" else source_file.read_text(encoding="utf-8")
        check(
            f"class {receiver} : AppWidgetProvider()" in src and "WidgetRenderCache.evict(" in src,
            f"Incorrect {receiver} native AppWidgetProvider implementation",
        )
        info = ElementTree.parse(source_dir / f"res/xml/{provider}.xml").getroot()
        check(info.tag == "appwidget-provider", f"Invalid {provider} root")
        for attr, value in {
            "targetCellWidth": "4", "targetCellHeight": rows, "minWidth": "250dp", "minHeight": height,
            "minResizeWidth": "250dp", "minResizeHeight": height, "updatePeriodMillis": "0",
            "initialLayout": "@layout/widget_loading", "previewImage": preview_img, "previewLayout": preview_layout,
            "resizeMode": "horizontal|vertical", "widgetCategory": "home_screen",
        }.items():
            check(info.get(ns + attr) == value, f"{provider} requires {attr}={value}")
        features = info.get(ns + "widgetFeatures") or ""
        check(("hide_from_picker" in features) == retired, f"{provider} hide_from_picker mismatch (retired={retired})")

    for renderer_name in ("WidgetSingleRowRenderer.kt", "WidgetBoardRenderer.kt"):
        renderer_source = (kotlin_dir / renderer_name).read_text(encoding="utf-8")
        check("setAutoStart" not in renderer_source,
              f"{renderer_name} must not invoke non-remotable ViewFlipper.setAutoStart")
        check("ContextCompat.getColor" not in renderer_source and ".setTextColor(" not in renderer_source,
              f"{renderer_name} must use RemoteViews.setColor(..., \"setTextColor\", @ColorRes) for dynamic night mode")
        check('setColor(' in renderer_source and '"setTextColor"' in renderer_source,
              f"{renderer_name} must bind text color via RemoteViews.setColor with @ColorRes")
    board_renderer_source = (kotlin_dir / "WidgetBoardRenderer.kt").read_text(encoding="utf-8")
    check("removeAllViews" not in board_renderer_source and "addView" not in board_renderer_source,
          "WidgetBoardRenderer.kt must use fixed-slot RemoteViews.reapply() without removeAllViews/addView")

    for layout_name in (
        "widget_loading_single_row", "widget_preview_2x1", "widget_preview_4x1",
        "widget_mini_2x1", "widget_mini_2x1_static", "widget_strip_4x1", "widget_strip_4x1_static",
    ):
        _check_bottom_aligned_card_layout(source_dir / f"res/layout/{layout_name}.xml", "63dp", ns, check)

    for layout_name, expected_h in (
        ("widget_preview_4x2", "158dp"), ("widget_preview_4x3", "254dp"),
        ("widget_compact_4x2", "158dp"), ("widget_board_4x3", "254dp"),
    ):
        _check_bottom_aligned_card_layout(source_dir / f"res/layout/{layout_name}.xml", expected_h, ns, check)
    for board_layout, max_rows in (("widget_compact_4x2", 3), ("widget_board_4x3", 4)):
        board_tree = ElementTree.parse(source_dir / f"res/layout/{board_layout}.xml").getroot()
        check(len(list(board_tree.iter("ViewFlipper"))) == 0, f"{board_layout}.xml must not contain ViewFlipper")
        found_ids = {n.get(ns + "id").split("/", 1)[-1] for n in board_tree.iter() if n.get(ns + "id")}
        for req_id in ("widget_board_card", "widget_header_line_0", "widget_overview_bar", "widget_tasks_tray", "widget_empty_row") + tuple(
            f"widget_task_row_{i}" for i in range(max_rows)
        ):
            check(req_id in found_ids, f"{board_layout}.xml missing fixed slot id {req_id}")

    for slide_name in ("widget_mini_2x1_slide", "widget_strip_4x1_slide"):
        slide_path = source_dir / f"res/layout/{slide_name}.xml"
        check(slide_path.is_file(), f"Missing slide layout {slide_name}.xml")
        slide_text = slide_path.read_text(encoding="utf-8")
        check("slide_status_dot" not in slide_text and "widget_status_dot_" not in slide_text,
              f"{slide_name}.xml must not contain corner status dots")
        check("slide_badge_bg" not in slide_text and "widget_badge_bg_" not in slide_text,
              f"{slide_name}.xml must use bare tinted-halo icons without badge frames")
        for node in ElementTree.parse(slide_path).getroot().iter():
            check(node.tag in ALLOWED_REMOTE_VIEWS, f"Non-whitelisted RemoteViews tag {node.tag} in {slide_name}.xml")

    check_widget_surfaces(source_dir, ns, check)

    # 4 single-row AppWidgetProviders (2 primary Pure White + 2 retired legacy comparison hidden from picker)
    for provider_cls, label_res, info_name, cols, min_w, preview_img, preview_layout, desc_res, retired in (
        ("AgentMiniWidgetProvider", "@string/widget_mini_name", "agent_mini_widget_info", "2", "110dp",
         "@drawable/widget_preview_img_2x1", "@layout/widget_preview_2x1", "@string/widget_mini_description", False),
        ("AgentStripWidgetProvider", "@string/widget_strip_name", "agent_strip_widget_info", "4", "250dp",
         "@drawable/widget_preview_img_4x1", "@layout/widget_preview_4x1", "@string/widget_strip_description", False),
        ("AgentMiniWhiteWidgetProvider", "@string/widget_mini_white_name", "agent_mini_white_widget_info", "2", "110dp",
         "@drawable/widget_preview_img_2x1", "@layout/widget_preview_2x1", "@string/widget_mini_white_description", True),
        ("AgentStripWhiteWidgetProvider", "@string/widget_strip_white_name", "agent_strip_white_widget_info", "4", "250dp",
         "@drawable/widget_preview_img_4x1", "@layout/widget_preview_4x1", "@string/widget_strip_white_description", True),
    ):
        _check_receiver(manifest, provider_cls, info_name, ns, check, label_res)
        info = ElementTree.parse(source_dir / f"res/xml/{info_name}.xml").getroot()
        check(info.tag == "appwidget-provider", f"Invalid {info_name} root")
        for attr, value in {
            "targetCellWidth": cols, "targetCellHeight": "1", "minWidth": min_w, "minHeight": "40dp",
            "minResizeWidth": min_w, "minResizeHeight": "40dp", "updatePeriodMillis": "0",
            "initialLayout": "@layout/widget_loading_single_row", "previewImage": preview_img,
            "previewLayout": preview_layout, "resizeMode": "horizontal", "widgetCategory": "home_screen",
            "description": desc_res,
        }.items():
            check(info.get(ns + attr) == value, f"{info_name} requires {attr}={value}")
        features = info.get(ns + "widgetFeatures") or ""
        check(("hide_from_picker" in features) == retired, f"{info_name} hide_from_picker mismatch (retired={retired})")

    for root_layout, static_layout, required_ids in (
        ("widget_mini_2x1", "widget_mini_2x1_static",
         ("widget_mini_root", "widget_mini_flipper", "widget_mini_alert_pin")),
        ("widget_strip_4x1", "widget_strip_4x1_static",
         ("widget_strip_root", "widget_strip_flipper", "widget_strip_right_zone", "widget_strip_pill", "widget_strip_time_row")),
    ):
        for layout_name, expect_flipper in ((root_layout, True), (static_layout, False)):
            root_tree = ElementTree.parse(source_dir / f"res/layout/{layout_name}.xml").getroot()
            found_ids = {n.get(ns + "id").split("/", 1)[-1] for n in root_tree.iter() if n.get(ns + "id")}
            for req_id in required_ids:
                check(req_id in found_ids, f"{layout_name}.xml missing id {req_id}")
            flippers = list(root_tree.iter("ViewFlipper"))
            if expect_flipper:
                check(
                    len(flippers) == 1 and flippers[0].get(ns + "animateFirstView") == "false"
                    and flippers[0].get(ns + "autoStart") == "true" and flippers[0].get(ns + "flipInterval") == "4000",
                    f"{layout_name}.xml requires 1 ViewFlipper(animateFirstView=false, autoStart=true, flipInterval=4000)",
                )
            else:
                check(len(flippers) == 0, f"{layout_name}.xml static layout must not contain ViewFlipper")

    receivers = manifest.findall("application/receiver")
    check(len(receivers) == 8, f"Expected 8 widget receivers in AndroidManifest.xml, found {len(receivers)}")
    for kt in sorted(kotlin_dir.glob("*.kt")):
        kt_text = kt.read_text(encoding="utf-8")
        check("androidx.glance" not in kt_text and "GlanceAppWidget" not in kt_text,
              f"{kt.name} must not use GlanceAppWidget (causes API 33+ removeAllViews flicker)")
        line_count = len(kt_text.splitlines())
        check(line_count <= MAX_FILE_LINES, f"{kt.name} has {line_count} lines (limit {MAX_FILE_LINES})")
    scripts_dir = source_dir.parents[3] / "scripts"
    for py_name in (
        "generate_agent_halo_icons.py", "generate_widget_previews.py",
        "generate_widget_surfaces.py", "widget_surface_specs.py",
        "android_widget_checks.py", "android_test_harness.py",
    ):
        py_path = scripts_dir / py_name
        check(py_path.is_file(), f"Missing script {py_name}")
        line_count = len(py_path.read_text(encoding="utf-8").splitlines())
        check(line_count <= MAX_FILE_LINES, f"{py_name} has {line_count} lines (limit {MAX_FILE_LINES})")
