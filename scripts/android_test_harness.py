#!/usr/bin/env python3
"""Check the P0 source tree, exercise a real loopback relay, or prepare a phone run."""

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import socket
import sys
from uuid import uuid4
from xml.etree import ElementTree

import httpx
import uvicorn
from websockets.asyncio.client import connect

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
for entry in (str(ROOT), str(SCRIPT_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from android_widget_checks import check_widget_structure
from relay import create_app
from relay.cli import credential_endpoint
from relay.stream import utc_now, wire_time
from shared.protocol import Reducer, merge_remote_snapshot
from shared.protocol.telemetry import _utc

ANDROID = ROOT / "android"
SOURCE = ANDROID / "app/src/main"
KOTLIN = SOURCE / "java/dev/agentmonitor"
FIXTURES = sorted((ROOT / "fixtures/events").glob("*.json"))
COLLECTOR = "local-harness-collector"
VIEWER = "local-harness-viewer"
WINDOW = 0.15
CRITICAL_BUDGET_MS = 1_000
NS = "{http://schemas.android.com/apk/res/android}"


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def check_structure():
    for name in ("settings.gradle.kts", "build.gradle.kts", "gradle.properties", "app/build.gradle.kts"):
        check((ANDROID / name).is_file(), f"Missing {name}")
    for name, marker in {
        "MonitorModels": ("snapshot_version", "WORKBUDDY", "KIMI_CODE", "ZCODE", "QWEN_CODE", "QODER", "DEEPSEEK_HARNESS"),
        "SnapshotStore": "incoming.snapshotVersion <= previous.snapshot.snapshotVersion",
        "DisplayMapper": ("数据截至", "WorkBuddy", "Kimi Code", "ZCode", "Qwen Code", "Qoder", "DeepSeek Harness"),
        "MonitorNotificationManager": "IMPORTANCE_HIGH",
        "AgentStatusWidgetReceiver": ("class AgentStatusWidgetReceiver : AppWidgetProvider()", "fun refreshAll("),
        "AgentCompactWidgetReceiver": ("class AgentCompactWidgetReceiver : AppWidgetProvider()", "fun refreshAll("),
        "AgentPureWhiteWidgets": (
            "class AgentStatusWhiteWidgetReceiver : AppWidgetProvider()",
            "class AgentCompactWhiteWidgetReceiver : AppWidgetProvider()",
            "class AgentMiniWhiteWidgetProvider : AppWidgetProvider()",
            "class AgentStripWhiteWidgetProvider : AppWidgetProvider()",
            "object LegacyWidgetRetirement",
            "fun shouldDisableLegacyWidgetProvider(",
        ),
        "MonitorApplication": "LegacyWidgetRetirement.reconcile(",
        "MonitorForegroundService": "onTimeout(",
        "MonitorRuntime": "refreshAllMonitorWidgets(",
        "WidgetModels": (
            "AgentStatusWidgetReceiver.refreshAll", "AgentCompactWidgetReceiver.refreshAll",
            "AgentMiniWidgetProvider.refreshAll", "AgentStripWidgetProvider.refreshAll",
            "AgentMiniWhiteWidgetProvider.refreshAll", "AgentStripWhiteWidgetProvider.refreshAll",
            "fun buildWidgetProjectGroups(",
        ),
        "WidgetBoardPolicy": ("STANDARD_WIDGET_2ROW_HEIGHT_DP", "STANDARD_WIDGET_3ROW_HEIGHT_DP", "resolveWidgetCardHeightDp(", "fun planBoardWidget("),
        "WidgetBoardRenderer": ("fun renderBoardWidget(", "object WidgetBoardUpdater"),
        "WidgetRenderFingerprint": "class WidgetRenderFingerprintStore",
        "WidgetSingleRowPolicy": ("fun planMini2x1(", "fun planStrip4x1("),
        "WidgetSingleRowRenderer": ("fun renderMini2x1(", "fun renderStrip4x1("),
        "AgentMiniWidgetProvider": ("class AgentMiniWidgetProvider : AppWidgetProvider()", "fun refreshAll("),
        "AgentStripWidgetProvider": ("class AgentStripWidgetProvider : AppWidgetProvider()", "fun refreshAll("),
        "RelayStreamClient": "after_cursor",
        "MainActivity": ("setContent", "AttentionScreen(", "DiagnosticsRoute(", "DiagnosticsScreen(", "PreviewOverlay(",
                         "slideInHorizontally(", "slideOutHorizontally("),
        "OverviewScreen": ("@Composable", "SampleModeBanner(", "buildProjectTree("),
        "OverviewComponents": ("OverviewConclusionCard(", "RunFilterBar(", "failureReasonLine("),
        "AttentionScreen": ("@Composable", "SampleModeBanner("),
        "UiV2Models": ("fun buildAttentionQueue(", "fun buildProjectTree(", "fun overviewConclusion("),
        "SoftGlassMotion": "fun Modifier.springPress(",
        "MonitorDisclosure": "@Composable",
        "RunDetailModels": "fun detailExplanation(",
        "RunDetailScreen": ("@Composable", "RunTechnicalDetails("),
        "SettingsModels": "fun statusDisplaySummary(",
        "SettingsSections": ("@Composable", "MoreStatusDisplaySettings("),
        "SettingsScreen": ("@Composable", "ConnectionSettings(", "onOpenDiagnostics"),
        "DiagnosticsScreen": ("@Composable", "fun DiagnosticsScreen("),
        "PreviewOverlay": ("@Composable", "animateEnterExit("),
    }.items():
        source_file = KOTLIN / f"{name}.kt"
        check(source_file.is_file(), f"Missing {source_file.name}")
        source = source_file.read_text(encoding="utf-8")
        for expected in (marker,) if isinstance(marker, str) else marker:
            check(expected in source, f"Missing {name} wiring for {expected}")
    for directory in (SOURCE / "res", ANDROID / "app/src/debug/res"):
        for xml in directory.rglob("*.xml"):
            ElementTree.parse(xml)

    manifest = ElementTree.parse(SOURCE / "AndroidManifest.xml").getroot()
    permission_nodes = manifest.findall("uses-permission") + manifest.findall("uses-permission-sdk-23")
    permissions = {node.get(NS + "name") for node in permission_nodes}
    check("android.permission.ACCESS_LOCAL_NETWORK" not in permissions,
          "AndroidManifest.xml must not declare ACCESS_LOCAL_NETWORK")
    check(len(permission_nodes) == 7 and permissions == {f"android.permission.{name}" for name in (
        "INTERNET", "ACCESS_NETWORK_STATE", "POST_NOTIFICATIONS", "POST_PROMOTED_NOTIFICATIONS",
        "FOREGROUND_SERVICE", "FOREGROUND_SERVICE_DATA_SYNC", "CAMERA",
    )}, "Unexpected Android permission set")
    service = manifest.find("application/service")
    check(service is not None and service.get(NS + "exported") == "false"
          and service.get(NS + "foregroundServiceType") == "dataSync"
          and service.get(NS + "name") == ".MonitorForegroundService", "Incorrect foreground service declaration")

    check_widget_structure(manifest, SOURCE, KOTLIN, NS, check)
    check_perf_invariants(KOTLIN, check)

    test_source = ANDROID / "app/src/test/java/dev/agentmonitor"
    for name in ("WidgetPaletteContrastTest", "SnapshotStoreTest", "UiAppearanceAndSampleTest",
                 "UiV2ModelTest", "SampleSessionTest", "WidgetSingleRowPolicyTest", "WidgetBoardRendererTest",
                 "PerfGlassMotionTest", "OverviewV3Test"):
        check((test_source / f"{name}.kt").is_file(), f"Missing JVM tests in {name}")
    print("Android source/Gradle/Manifest/widget/perf structure: OK (static check)")


_KT_STRIP_RE = re.compile(
    r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|/\*[\s\S]*?\*/|//[^\n]*'
)
_GENERIC_SHAPE_DECL_RE = re.compile(r"\b(?:class|object|fun|val)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_FOR_OR_EACH_RE = re.compile(r"\bfor\s*\(|\.(?:forEach|forEachIndexed)\s*(?:\(|\{)")


def _strip_kotlin_comments(source: str) -> str:
    return _KT_STRIP_RE.sub(
        lambda m: "\n" * m.group(0).count("\n") if m.group(0).startswith(("//", "/*")) else m.group(0),
        source,
    )


def _balanced_block(text: str, start: int, open_ch: str, close_ch: str) -> tuple[str, int]:
    depth, idx, n, in_str = 0, start, len(text), None
    while idx < n:
        ch = text[idx]
        if in_str:
            if ch == "\\" and in_str != '"""':
                idx += 2
            elif text.startswith(in_str, idx):
                idx, in_str = idx + len(in_str), None
            else:
                idx += 1
            continue
        if text.startswith('"""', idx):
            idx, in_str = idx + 3, '"""'
        elif ch in ('"', "'"):
            idx, in_str = idx + 1, ch
        else:
            if ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return text[start:idx + 1], idx + 1
            idx += 1
    return text[start:], n


def _iter_call_blocks(text: str, pattern: str) -> list[str]:
    blocks: list[str] = []
    for m in re.finditer(pattern, text):
        pos, parts = m.end() - 1, []
        if text[pos] == "(":
            paren, pos = _balanced_block(text, pos, "(", ")")
            parts.append(paren)
            while pos < len(text) and text[pos].isspace():
                pos += 1
        if pos < len(text) and text[pos] == "{":
            parts.append(_balanced_block(text, pos, "{", "}")[0])
        elif not parts or m.group(0).lstrip().startswith("for"):
            end = text.find("\n", pos)
            parts.append(text[pos:end if end != -1 else len(text)])
        blocks.append(" ".join(parts))
    return blocks


def check_perf_invariants(kotlin_dir: Path, check_fn=check) -> None:
    stripped = {
        kt.name: _strip_kotlin_comments(kt.read_text(encoding="utf-8"))
        for kt in sorted(kotlin_dir.glob("*.kt"))
    }
    generic_shapes: set[str] = {"Outline.Generic", "GenericShape", "G2SquircleShape", "monitorCardShape"}

    for name, src in stripped.items():
        check_fn("rememberInfiniteTransition" not in src, f"{name} must not use rememberInfiniteTransition")
        check_fn(
            not re.search(r"\b(?:G2SquircleShape|monitorCardShape)\b", src),
            f"{name} must not reintroduce G2SquircleShape/monitorCardShape",
        )
        for m in _GENERIC_SHAPE_DECL_RE.finditer(src):
            tail_nl = src.find("\n", m.end())
            line_tail = src[m.end():tail_nl if tail_nl != -1 else len(src)]
            brace = src.find("{", m.end())
            if "Outline.Generic" in line_tail or "GenericShape" in line_tail:
                generic_shapes.add(m.group(1))
            elif brace != -1 and src[m.end():brace].count("\n") <= 4:
                body = _balanced_block(src, brace, "{", "}")[0]
                if "Outline.Generic" in body or "GenericShape" in body:
                    generic_shapes.add(m.group(1))

    for name, src in stripped.items():
        for m in re.finditer(r"\bborder\s*\(", src):
            args = _balanced_block(src, m.end() - 1, "(", ")")[0]
            for bad in generic_shapes:
                pat = re.escape(bad) if "." in bad else rf"\b{re.escape(bad)}\b"
                check_fn(re.search(pat, args) is None, f"{name} must not pass {bad!r} into Modifier.border")

    backdrop = stripped["SoftGlassBackdrop.kt"]
    mc = re.search(r"\bfun\s+MonitorCard\s*\(", backdrop)
    check_fn(mc is not None, "Missing MonitorCard in SoftGlassBackdrop.kt")
    _, after_params = _balanced_block(backdrop, mc.end() - 1, "(", ")")
    mc_body = _balanced_block(backdrop, backdrop.index("{", after_params), "{", "}")[0]
    check_fn(".squircleBorder(" in mc_body and re.search(r"\bborder\s*\(", mc_body) is None,
             "MonitorCard must use pure-vector squircleBorder instead of Modifier.border")

    ov_screen, ov_comp = stripped["OverviewScreen.kt"], stripped["OverviewComponents.kt"]
    rd_comp, rd_screen = stripped["RunDetailComponents.kt"], stripped["RunDetailScreen.kt"]
    check_fn("flattenOverviewProjectSegments(" in ov_screen and "OverviewProjectSegmentItem(" in ov_screen,
             "OverviewScreen.kt must flatten project rows into LazyColumn items")
    check_fn("buildLineageListItems(" in rd_screen and "LineageSegmentItem(" in rd_screen,
             "RunDetailScreen.kt must flatten lineage rows into LazyColumn items")

    for name, src in (("OverviewScreen.kt", ov_screen), ("OverviewComponents.kt", ov_comp)):
        check_fn(not re.search(r"\bOverviewProjectCard\b", src), f"{name} must not reintroduce OverviewProjectCard")
        for body in _iter_call_blocks(src, _FOR_OR_EACH_RE.pattern):
            check_fn("OverviewRunCard(" not in body and "OverviewGroupHeading(" not in body,
                     f"{name} must not render OverviewRunCard/OverviewGroupHeading inside a non-lazy loop")
        for box in _iter_call_blocks(src, r"\b(?:item|MonitorCard)\s*(?:\(|\{)"):
            check_fn(not (_FOR_OR_EACH_RE.search(box) and ("OverviewRunCard(" in box or "OverviewGroupHeading(" in box)),
                     f"{name} must not loop session rows inside a single LazyColumn item or MonitorCard")

    for name, src in (("RunDetailComponents.kt", rd_comp), ("RunDetailScreen.kt", rd_screen)):
        check_fn(not re.search(r"\bLineageCard\b", src), f"{name} must not reintroduce LineageCard")
        for body in _iter_call_blocks(src, _FOR_OR_EACH_RE.pattern):
            check_fn("LineageRow(" not in body, f"{name} must not render LineageRow inside a non-lazy loop")
        for box in _iter_call_blocks(src, r"\b(?:item|MonitorCard)\s*(?:\(|\{)"):
            check_fn(not (_FOR_OR_EACH_RE.search(box) and "LineageRow(" in box),
                     f"{name} must not loop lineage rows inside a single LazyColumn item or MonitorCard")


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def build_async_write_client(url: str, *, timeout: float = 10) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=credential_endpoint(url), timeout=timeout,
                             trust_env=False, follow_redirects=False)


def fixture_events(path):
    return json.loads(path.read_text(encoding="utf-8"))


@asynccontextmanager
async def loopback_relay():
    app = create_app(":memory:", collector_token=COLLECTOR, viewer_tokens=[VIEWER],
                     normal_coalesce_seconds=WINDOW)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, port=port, access_log=False, log_level="warning", timeout_graceful_shutdown=1,
        ))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            deadline = asyncio.get_running_loop().time() + 5.0
            while not server.started:
                if task.done():
                    task.result()
                    raise RuntimeError("Relay exited before binding")
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError("Timed out waiting for loopback relay startup")
                await asyncio.sleep(0.01)
            async with build_async_write_client(f"http://127.0.0.1:{port}", timeout=5) as client:
                yield client, f"ws://127.0.0.1:{port}/ws/v1/stream"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)


async def receive(ws):
    received = await asyncio.wait_for(ws.recv(), timeout=3)
    return json.loads(received)


async def send_events(http, events, token=COLLECTOR):
    response = await http.post("/api/v1/events", headers=auth(token), json={"events": events})
    response.raise_for_status()
    return response.json()["results"]


def elapsed_ms(start, end):
    return (end - _utc(start)).total_seconds() * 1_000


def critical_latency(frame, seen):
    received_at = _utc(frame["server_received_at"])
    broadcast_at = _utc(frame["server_broadcast_at"])
    relay_ms = (broadcast_at - received_at).total_seconds() * 1_000
    observer_ms = (seen - received_at).total_seconds() * 1_000
    check(0 <= relay_ms <= observer_ms < CRITICAL_BUDGET_MS, "Critical time ordering/budget failed")
    return observer_ms


async def simulate_fixture(path):
    events = fixture_events(path)
    reference = Reducer()
    expected = [reference.apply_event(event) for event in events]
    critical = [(result.cursor_seq, event["event_id"]) for event, result in zip(events, expected)
                if result.should_alert and (event["event_type"] not in ("approval.requested", "reply.requested")
                                            or reference.wait_is_pending(event))]
    latest_critical = critical[-1][0] if critical else 0
    ordinary = any(result.applied and result.cursor_seq > latest_critical for result in expected)
    timings = []
    async with loopback_relay() as (http, url):
        initial = (await http.get("/api/v1/snapshot", headers=auth(VIEWER))).raise_for_status().json()
        async with connect(url + f"?after_cursor={initial['cursor_seq']}",
                           additional_headers=auth(VIEWER), open_timeout=3, proxy=None) as ws:
            first = await receive(ws)
            check(first == {"type": "replay_events", "events": [], "should_alert": False,
                            "authority_id": initial["authority_id"], "cursor_seq": initial["cursor_seq"]},
                  "Empty recovery frame is incorrect")
            handoff = await receive(ws)
            check(handoff["type"] == "snapshot", "Missing authoritative WebSocket snapshot")
            current = merge_remote_snapshot(initial, handoff["snapshot"], received_at=utc_now())
            actual = await send_events(http, events)
            check([item["should_alert"] for item in actual] == [item.should_alert for item in expected],
                  "Relay diverged from reducer alert decisions")
            check([item["cursor_seq"] for item in actual] == [item.cursor_seq for item in expected],
                  "Relay diverged from expected arrival cursors")
            for cursor, event_id in critical:
                frame = await receive(ws)
                check(frame["type"] == "critical_update" and frame["cursor_seq"] == cursor
                      and frame["alert_event"]["event_id"] == event_id, "Wrong critical event on stream")
                timings.append(critical_latency(frame, utc_now()))
                newer = merge_remote_snapshot(current, frame["snapshot"], received_at=utc_now())
                check(newer is not current, "Critical snapshot version did not advance")
                current = newer
            if ordinary:
                frame = await receive(ws)
                check(frame["type"] == "snapshot_update"
                      and frame["cursor_seq"] == len(reference.timeline), "Wrong coalesced snapshot")
                newer = merge_remote_snapshot(current, frame["snapshot"], received_at=utc_now())
                check(newer is not current, "Coalesced snapshot version did not advance")

        async with connect(url + "?after_cursor=0", additional_headers=auth(VIEWER),
                           open_timeout=3, proxy=None) as ws:
            replay, recovered = await receive(ws), await receive(ws)
            entries = replay["events"]
            check(replay["type"] == "replay_events" and replay["should_alert"] is False
                  and all(e["is_replay"] and not e["should_alert"] for e in entries),
                  "History may alert during reconnect")
            check([e["event"] for e in entries] == [e["event"] for e in reference.timeline],
                  "History did not replay unique events in arrival order")
            snapshot = recovered["snapshot"]
            projected = reference.build_snapshot(snapshot["generated_at"])
            check(recovered["type"] == "snapshot"
                  and snapshot["snapshot_version"] > handoff["snapshot"]["snapshot_version"]
                  and all(snapshot[key] == value for key, value in projected.items()
                          if key != "snapshot_version"), "Recovery disagrees with the reducer")

    print(f"{path.name}: {len(events)} arrivals, {len(reference.timeline)} unique, "
          f"{len(timings)} live critical frames, coalesced frame={'yes' if ordinary else 'no'}")
    return timings


def demo_events():
    first = fixture_events(FIXTURES[0])[0]
    tag = "demo-" + uuid4().hex[:12]
    base = {"protocol_version": 1, "producer_id": "phone-harness", "producer_epoch": tag}
    payload = {**first["payload"], "project_id": tag, "task_id": tag, "task_id_confirmed": True,
               "run_id": tag, "parent_run_id": None, "session_id": tag, "turn_id": tag,
               "request_id": None}
    return [
        {**base, "seq": 1, "event_id": tag + "-1", "event_type": "collector.heartbeat",
         "payload": {"status": "alive"}},
        {**base, "seq": 2, "event_id": tag + "-2", "event_type": "run.started",
         "payload": payload},
        {**base, "seq": 3, "event_id": tag + "-3", "event_type": "approval.requested",
         "payload": {**payload, "request_id": tag + "-request"}},
    ]


async def live_probe():
    heartbeat, ordinary, critical = demo_events()
    async with loopback_relay() as (http, url):
        async with connect(url, additional_headers=auth(VIEWER), open_timeout=3, proxy=None) as ws:
            check((await receive(ws))["type"] == "snapshot", "Fresh connection requires a snapshot")
            stamp = wire_time()
            await send_events(http, [{**e, "observed_at": stamp} for e in (heartbeat, ordinary)])
            frame = await receive(ws)
            normal_ms = elapsed_ms(stamp, utc_now())
            check(frame["type"] == "snapshot_update" and frame["cursor_seq"] == 2
                  and WINDOW * 1_000 <= normal_ms < 2_000, "Ordinary time window check failed")
            stamp = wire_time()
            await send_events(http, [{**critical, "observed_at": stamp}])
            frame = await receive(ws)
            live_ms = elapsed_ms(stamp, utc_now())
            check(frame["type"] == "critical_update" and frame["cursor_seq"] == 3
                  and 0 <= live_ms < CRITICAL_BUDGET_MS, "Live event-source latency check failed")
    print(f"Fresh source to loopback receiver: normal={normal_ms:.1f} ms "
          f"(window={WINDOW * 1_000:.0f} ms), critical={live_ms:.1f} ms")


async def phone_demo(url, step_seconds, token):
    heartbeat, ordinary, critical = demo_events()
    async with build_async_write_client(url) as http:
        stamp = wire_time()
        await send_events(http, [{**e, "observed_at": stamp} for e in (heartbeat, ordinary)], token)
        print(f"Ordinary source time {stamp}; record the status card and widget.", flush=True)
        await asyncio.sleep(step_seconds)
        stamp = wire_time()
        await send_events(http, [{**critical, "observed_at": stamp}], token)
        print(f"Approval source time {stamp}; record the alert, status card and widget.")


def matrix():
    rows = (
        ("锁屏持续卡", "锁屏 5/30 分钟，观察普通状态", "稳定卡片、静默；两个绝对时间可读"),
        ("Glance 小组件", "添加到桌面后推普通和关键事件", "上次状态、待处理、时间和链路；普通刷新目标 10–30 s"),
        ("五类关键提醒", "审批、答复、失败、本轮结束、任务完成", "独立渠道，记录每类弹出与声音；相同事件 ID 只提醒一次"),
        ("网络切换", "有 TLS 中继时切换 Wi-Fi / 移动网络 / 飞行模式", "断线保留工作状态；恢复时先快照再补历史；无补发提醒"),
        ("Mac 心跳超时", "中继保持可达并停止心跳超过 90 s", "显示 Mac 心跳已过期，工作状态和待处理不变"),
        ("进程回收", "杀应用进程，再打开并显式启动", "旧组件可读，恢复快照、接收时间和生命周期记录可核对"),
        ("Doze / HyperOS 后台", "对比默认与无限制电池，核对自启动及锁屏权限", "记录前台服务存活、重连时长和关键提醒缺失情况"),
        ("Android 15+ 同步限时", "缩短测试设备系统限时或实测 6 小时后台", "收到超时后停止；返回前台显式重新开启"),
        ("权限与只读", "撤回通知权限；用 viewer 尝试 HTTP 写入和命令", "记录系统表现；写入 403，命令固定 READ_ONLY_V1"),
    )
    print("# 小米 17 Pro / HyperOS 4 真机验收记录\n")
    print("日期 / 构建 / API / HyperOS / 网络 / 时钟偏差 / 权限与电池设置：____\n")
    print("| 场景 | 操作 | 预期 | 源 UTC / 实际可见 / 延迟 | 结果及证据 |")
    print("| --- | --- | --- | --- | --- |")
    for name, action, expected in rows:
        print(f"| {name} | {action} | {expected} | ____ | 待测 ____ |")


async def self_check():
    check_structure()
    check(len(FIXTURES) == 8, "Expected all eight P0 fixture scenarios")
    elapsed = []
    for path in FIXTURES:
        elapsed.extend(await simulate_fixture(path))
    check(bool(elapsed), "No critical samples collected")
    print(f"Critical relay receipt to loopback receiver: n={len(elapsed)}, "
          f"min={min(elapsed):.1f} ms, max={max(elapsed):.1f} ms")
    await live_probe()
    print("PASS: eight fixture scenarios, silent replay, projection and loopback timing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--self-check", action="store_true")
    modes.add_argument("--matrix", action="store_true", help="Print a phone test matrix as Markdown")
    modes.add_argument("--phone-demo", action="store_true", help="Send a fresh heartbeat, run and approval")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--step-seconds", type=float, default=12)
    args = parser.parse_args()
    if args.matrix:
        matrix()
    elif args.self_check:
        asyncio.run(self_check())
    else:
        token = os.environ.get("AGENT_MONITOR_COLLECTOR_TOKEN")
        if not token:
            parser.error("Set AGENT_MONITOR_COLLECTOR_TOKEN")
        if not 0 <= args.step_seconds <= 3600:
            parser.error("Enter a step interval between 0 and 3600 seconds")
        asyncio.run(phone_demo(args.url, args.step_seconds, token))


if __name__ == "__main__":
    main()
