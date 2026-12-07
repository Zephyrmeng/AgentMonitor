---
name: hyperos-widget-and-device-qa
description: >-
  Use when designing, generating assets for, testing, or profiling Android AppWidgets
  and Compose UI for HyperOS 4 / Xiaomi devices and local Android emulators in AgentMonitor.
---

# HyperOS 4 Widget, Asset Pipeline & Device QA Runbook

## 1. HyperOS 4 Grid Geometry (520dpi / 3.25 px/dp Reference)

- Standard cell height formula measured on Xiaomi 17 Pro (`1220x2656 @ 520dpi`):
  `H_std(N) = 63 * N + 32.4 * (N - 1)` -> **1-row `63dp`**, **2-row `158dp`**, **3-row `254dp`**.
- HyperOS 4 allocates `H_std(N) + ~16-17dp` to third-party `AppWidgetHostView` containers bottom-aligned to the grid. Wrap widget cards in a transparent `match_parent` container with `BottomCenter` gravity and clamp visible card height to `63dp / 158dp / 254dp` (pass through if host height is smaller or user manually enlarges).

## 2. Deterministic Asset Pipeline (PySide6 venv)

Run from repository root with the desktop PySide6 Python environment, then verify dual-run SHA-256 determinism:

1. `.9.png` G2 continuous-curve (`cornerSmoothing=0.60`) card surfaces:
   `scripts/generate_widget_surfaces.py`
2. 02 tinted-halo bare brand icons (`drawable-xxxhdpi` & `drawable-night-xxxhdpi`, lossless `VP8L` WebP):
   `scripts/generate_agent_halo_icons.py`
3. Picker static `previewImage` WebPs (`drawable-nodpi` & `drawable-night-nodpi`, 4 sizes x day/night):
   `scripts/generate_widget_previews.py`
4. Gate check:
   `python -B scripts/android_test_harness.py --self-check` and `python3 -B scripts/check_public_export.py`

## 3. Non-Destructive Legacy Widget Retirement

When retiring temporary/legacy widget providers without breaking active user desktop instances:
1. Keep the Receiver registered and refreshing cleanly; add `android:widgetFeatures="hide_from_picker"` and a valid `previewImage`.
2. Check `AppWidgetManager.getAppWidgetIds(component).isEmpty()` at startup and in `onDisabled()`; call `setComponentEnabledSetting(..., COMPONENT_ENABLED_STATE_DISABLED, DONT_KILL_APP)` only when zero instances remain.

## 4. Safe Emulator & Xiaomi Dual-Display ADB Commands

- **Strict device isolation**: Always specify `-s emulator-5554` for emulator work; never touch physical devices without explicit user approval.
- **Xiaomi dual-display `screencap`**: `adb exec-out screencap -p` prepends a ~347-byte `[Warning] Multiple displays were found...` header when `-d` is omitted. Either pass `-d <primary_display_id>` from `dumpsys SurfaceFlinger --display-id`, or slice stdout starting at `b"\x89PNG\r\n\x1a\n"`.
- **Read-only scroll jank profiling (zero screen disruption)**:
  - `adb -s <serial> shell dumpsys gfxinfo dev.agentmonitor` (check `Slow UI thread`, `Slow bitmap uploads`, `Image: Surface` Alpha8 entries, GPU percentiles)
  - `adb -s <serial> shell dumpsys meminfo dev.agentmonitor` (check `Bitmap (malloced)` and `.apk` vs `.oat` mmap to distinguish code bottlenecks from `run-from-apk` debug JIT)
- **Emulator cold-start scroll repro**:
  `am force-stop dev.agentmonitor` -> launch -> `dumpsys gfxinfo dev.agentmonitor reset` -> swipe down -> collect `dumpsys gfxinfo dev.agentmonitor framestats` -> compare cold first scroll vs warm second scroll -> `adb -s emulator-5554 emu kill`.
