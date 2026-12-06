#!/usr/bin/env python3
"""P0-C: isolated collector -> TLS loopback relay -> simulated phone evidence."""
from datetime import datetime
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.adapters import antigravity_hook, codex_hook
from collector.adapters.launcher_adapter import LauncherAdapter
from collector.outbox import now_utc
from collector.redactor import Redactor
from scripts.p0_e2e_lab import (CANARY, WINDOW, check, check_clean, emit, laboratory, ms, payload,
                                quiet, relay_factory)
from scripts.p0_e2e_recovery import (abandoned_drain, authority_paging, heartbeat, lost_response,
                                     offline_waits, ordering, reconnect, restart)
from shared.protocol import validate_event

RUNS = {"demo-run-01": "TASK-01", "demo-run-02": "TASK-02", "demo-run-03": "TASK-03"}


def latency(lab, phone):
    samples = []

    def measure(event, queued, received, frame):
        stamps = dict(source=event["observed_at"], enqueued=queued,
                      post=lab.post_started[event["event_id"]], server_received=received,
                      broadcast=frame["server_broadcast_at"], phone_received=phone.received,
                      merged=phone.merged)
        times = list(stamps.items())
        stages = {a + "_to_" + b: ms(t1, t2) for (a, t1), (b, t2) in zip(times, times[1:])}
        check(min(stages.values()) >= 0, "non-monotonic loopback UTC timestamps")
        samples.append(dict(event_type=event["event_type"], utc=stamps, stages_ms=stages,
                            source_to_merge_ms=ms(stamps["source"], stamps["merged"])))

    with lab.ws() as ws:
        phone.read(ws)
        base = phone.local["cursor_seq"]
        batch = []
        for kind in ("run.started", "tool.started", "tool.finished"):
            event = emit(lab, kind, payload())
            batch.append((event, now_utc()))
        lab.drain()
        frame = phone.read(ws)
        check(frame["type"] == "snapshot_update" and phone.local["cursor_seq"] == base + len(batch)
              and phone.runs()["sample"]["work_state"] == "running", "normal batch not coalesced")
        history = lab.get(f"events?after_cursor={base}")["events"]
        for (event, queued), entry in zip(batch, history, strict=True):
            check(event == entry["event"], "normal arrival mismatch")
            measure(event, queued, entry["received_at"], frame)
        check(samples[0]["stages_ms"]["server_received_to_broadcast"] >= WINDOW * 1000,
              "normal window flushed prematurely")
        quiet(ws)
        for n, kind in enumerate(("approval.requested", "reply.requested", "stop_failure",
                                  "turn.ended", "run.completed")):
            identity = payload(f"critical-{n}")
            emit(lab, "turn.started", identity)  # arm a real normal timer for each probe
            event = emit(lab, kind, {**identity, "request_id": "request-1"})
            queued = now_utc()
            lab.drain()
            frame = phone.read(ws)
            check(frame["type"] == "critical_update" and frame["alert_event"] == event,
                  "critical event did not bypass pending normal batch")
            measure(event, queued, frame["server_received_at"], frame)
            check(samples[-1]["stages_ms"]["server_received_to_broadcast"] < WINDOW * 1000,
                  "critical event exceeded coalescing window")
        quiet(ws)
    totals = [row["source_to_merge_ms"] for row in samples[3:]]
    return dict(window_ms=WINDOW * 1000, production_window_ms=10000, normal_frames=1,
                normal_events=len(batch), unchanged_frames=0, quiet_observation_ms=WINDOW * 1400,
                critical_ms=dict(min=min(totals), median=statistics.median(totals), max=max(totals)),
                samples=samples)


def isolation(lab, phone):
    mapping = Redactor({"workspaces": {p: {"project_id": p} for p in ("one", "two")}})

    def codex(session, name, **extra):
        return codex_hook.observe(dict(session_id=session, cwd="one" if session == "A" else "two",
                                       turn_id="first", hook_event_name=name, prompt=CANARY, **extra),
                                  "codex_cli", mapping, lab.queue)

    def ag(name):
        return antigravity_hook.observe(dict(conversationId="C", cwd="two", turnId="first",
                                             hookEventName=name, lastUserInput=CANARY), mapping, lab.queue)

    a = codex("A", "SessionStart")["payload"]["run_id"]
    b = codex("B", "SessionStart")["payload"]["run_id"]
    c = ag("SessionStart")["payload"]["run_id"]
    with lab.ws() as ws:
        phone.read(ws)
        lab.drain()
        phone.read(ws)
        check([phone.runs()[k]["work_state"] for k in (a, b, c)] == ["running"] * 3 and
              [phone.runs()[k]["project_id"] for k in (a, b, c)] == ["one", "two", "two"],
              "expected three simultaneous runs in two projects")
        request = codex("B", "PermissionRequest", request_id="only-request")
        binding = request["payload"]
        lab.drain()
        check(phone.read(ws).get("alert_event") == request, "missing approval alert")

        def check_wait():
            check(phone.local["summary"]["pending_attention_count"] == 1 and
                  phone.runs()[b]["work_state"] == "approval_requested", "approval count/state")
            item, = phone.local["pending_items"]
            check(all(item[k] == binding[k] for k in ("run_id", "session_id", "turn_id", "request_id")),
                  "wrong pinned approval binding")
        check_wait()
        error = codex("A", "PostToolUse", tool_response={"exit_code": 1})
        codex("A", "PostToolUse")
        ag("Stop")
        lab.drain()
        phone.read(ws)
        check_wait()
        # Present a mismatched resolution at the explicit V1 observation boundary.
        emit(lab, "approval.resolved", {**binding, "request_id": "other"})
        lab.drain()
        phone.refresh()
        check_wait()
        states = phone.runs()
        check(states[c]["work_state"] == "turn_ended" and states[a]["work_state"] == "running"
              and states[a]["last_tool_error"]["event_id"] == error["event_id"]
              and states[a]["last_tool_error"]["error_code"] == "nonzero_exit", "tool/Stop state")
        emit(lab, "approval.resolved", binding)
        lab.drain()
        phone.read(ws)
        check(phone.local["pending_items"] == [] and phone.local["summary"]["pending_attention_count"] == 0
              and phone.runs()[b]["work_state"] == "running", "exact resolution failed")
    return dict(projects=2, simultaneous_runs=3, run_a="running", last_tool_error="nonzero_exit",
                run_c="turn_ended", pending_before=1, mismatched_resolution_pending=1, pending_after=0,
                resolution_source="explicit_v1_observation")


def synthetic_launcher_history(lab, phone):
    runs_dir = lab.folder / "launcher-runs"
    delegate_dir = lab.folder / "delegate-runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    delegate_dir.mkdir(parents=True, exist_ok=True)
    aliases = {"project": {"demo-app": "project-demo-app"},
               "task": {task: "task-" + task.lower() for task in RUNS.values()},
               "run": {run: run for run in (*RUNS, "orchestrator-main")}}
    spaces = {str(lab.folder / "worktrees" / task.lower()):
              dict(project_id="project-demo-app", worktree_id="wt-" + task.lower())
              for task in RUNS.values()}
    windows = [
        ("2026-06-01T08:00:00Z", "2026-06-01T08:00:10Z"),
        ("2026-06-01T08:00:03Z", "2026-06-01T08:00:14Z"),
        ("2026-06-01T08:00:05Z", "2026-06-01T08:00:18Z"),
    ]
    lifecycle_lines = []
    for idx, ((run, task), (t_start, t_end)) in enumerate(zip(RUNS.items(), windows, strict=True), 1):
        ev_dir = delegate_dir / f"20260601T08000{idx}-000000000{idx}"
        ev_dir.mkdir(parents=True, exist_ok=True)
        ev_path = ev_dir / "events.jsonl"
        session_raw = f"synthetic-session-{idx}"
        ev_path.write_text("\n".join(json.dumps(row) for row in [
            {"type": "thread.started", "thread_id": session_raw},
            {"type": "turn.started"},
            {"type": "turn.completed"},
        ]) + "\n", encoding="utf-8")
        record = {
            "schema_version": 1, "project_id": "demo-app", "task_id": task, "run_id": run,
            "parent_run_id": "orchestrator-main", "worktree": str(lab.folder / "worktrees" / task.lower()),
            "dry_run": False, "started_at": t_start, "finished_at": t_end, "exit_code": 0,
            "status": "completed", "session_id": session_raw, "thread_id": session_raw,
            "events_path": str(ev_path), "error_code": None,
        }
        (runs_dir / f"{run}.json").write_text(json.dumps(record), encoding="utf-8")
        lifecycle_lines.append(json.dumps({**record, "event_kind": "launcher.run_started", "observed_at": t_start, "status": "running"}))
        lifecycle_lines.append(json.dumps({**record, "event_kind": "launcher.run_finished", "observed_at": t_end}))
    (runs_dir / "launcher-events.jsonl").write_text("\n".join(lifecycle_lines) + "\n", encoding="utf-8")
    adapter = LauncherAdapter(Redactor(dict(aliases=aliases, workspaces=spaces)), runs_dir, delegate_dir)
    streams = {run: adapter.events(run) for run in RUNS}
    ordered = sorted((event for stream in streams.values() for event in stream),
                     key=lambda e: datetime.fromisoformat(e["observed_at"].replace("Z", "+00:00")))
    for run, stream in streams.items():
        for event in stream:
            validate_event(event)
            p = event["payload"]
            check(event["is_replay"] is True and event["producer_id"] == "mac-launcher" and
                  p["source"] == "codex_cli" and p["run_id"] == run and p["request_id"] is None and
                  p["project_id"] == "project-demo-app" and p["task_id"] == "task-" + RUNS[run].lower()
                  and p["parent_run_id"] == "orchestrator-main" and p["worktree_id"] == "wt-" + RUNS[run].lower()
                  and p["task_id_confirmed"] is True, "unexpected launcher identity")
            for label, value in (("event", event["event_id"]), ("epoch", event["producer_epoch"]),
                                 ("session", p["session_id"]), ("turn", p["turn_id"])):
                check(re.fullmatch(label + "-[a-f0-9]{32}", value), "unredacted launcher identifier")
    for event in ordered:
        check(lab.queue.enqueue(event), "launcher FIFO rejected event")
    with lab.ws() as ws:
        phone.read(ws)
        cursor = phone.local["cursor_seq"]
        lab.drain()
        phone.refresh()
        runs = phone.runs()
        check(set(runs) == set(RUNS), "unexpected synthetic launcher instance set")
        records = []
        while True:
            page = lab.get(f"events?after_cursor={cursor}&authority_id={phone.local['authority_id']}")
            check(page["cursor_valid"] and not page["reset_required"], "launcher history cursor invalid")
            records.extend(page["events"])
            if not page["has_more"]:
                break
            check(page["page_last_cursor"] > cursor, "launcher history page failed to advance")
            cursor = page["page_last_cursor"]
        check([r["event"] for r in records if r["event"]["producer_id"] == "mac-launcher"] == ordered,
              "launcher observations changed in transit")
        phone.verify_silent_updates(ws)
    rows = []
    fields = ("run_id", "project_id", "task_id", "task_id_confirmed", "parent_run_id", "worktree_id", "work_state")
    check(len({r["session_id"] for r in runs.values()}) == 3, "launcher sessions collapsed")
    for run, task in RUNS.items():
        item = runs[run]
        check(tuple(item[k] for k in fields) == (run, "project-demo-app", "task-" + task.lower(), True,
              "orchestrator-main", "wt-" + task.lower(), "completed"), "phone projection mismatch")
        rows.append(dict(**{k: item[k] for k in fields}, events=len(streams[run]),
                         started_at=streams[run][0]["observed_at"], finished_at=streams[run][-1]["observed_at"]))
    start, end = max(r["started_at"] for r in rows[1:]), min(r["finished_at"] for r in rows[1:])
    check(ms(start, end) > 0, "synthetic runs did not overlap")
    return dict(events=len(ordered), runs=rows, overlap_utc=[start, end], overlap_ms=ms(start, end),
                alerts=0, redacted_envelopes_checked=len(ordered))


SCENARIOS = (latency, isolation, restart, reconnect, ordering, heartbeat, synthetic_launcher_history,
             offline_waits, authority_paging, lost_response, abandoned_drain)
TITLES = ("普通合并与关键直通", "双项目三实例审批隔离", "中继重启与幂等补发", "手机断线重连",
          "同回合乱序与跨回合恢复", "心跳超时与只读拒绝", "合成 Launcher 历史回放", "采集端离线积压审批",
          "权威回退、换库与历史分页", "在途淘汰与响应丢失重投", "采集器中断后的等待超时提醒")


def run_scenario(scenario):
    with laboratory(stale=1 if scenario is heartbeat else 90) as (lab, phone):
        details = scenario(lab, phone)
        check_clean(details, (lab.viewer, lab.writer))
        return details


def global_metadata():
    home = Path.home()
    monitored = (".codex/hooks.json", ".codex/config.toml", ".gemini/config/hooks.json",
                 "Library/LaunchAgents")
    entries = []
    for relative in monitored:
        try:
            info = (home / relative).stat()
            entries.append((info.st_ino, info.st_size, info.st_mtime_ns))
        except FileNotFoundError:
            entries.append(None)
    return entries


def summary(report):
    lines = ["# P0-C 端到端恢复实测", "", f"采样结束于 {report['finished_at']}。", "",
             "| 场景 | 验收层次 |", "| --- | --- |"]
    scenarios = report["scenarios"]
    for title, scenario in zip(TITLES, SCENARIOS, strict=True):
        row = scenarios[scenario.__name__]
        lines.append(f"| {title} | {row['status']} |")
    if report["passed"]:
        delay = scenarios["latency"]
        first = delay["samples"][0]["source_to_merge_ms"]
        critical = delay["critical_ms"]
        retry = scenarios["restart"]
        sync = scenarios["reconnect"]
        hist = scenarios["synthetic_launcher_history"]
        waits = scenarios["offline_waits"]
        timeout = scenarios["abandoned_drain"]
        lines += ["", "积压发送每批 1 条。对重复确认和迟到答复两个反例，"
                  f"新 Outbox 的 WS 提醒数分别为 {waits['acked_confirmation_duplicate']['alerts']}、"
                  f"{waits['acked_reply_first']['alerts']}，旧库升级后分别为 "
                  f"{waits['legacy_confirmation_duplicate']['alerts']}、{waits['legacy_reply_first']['alerts']}。"
                  f"切换空 Relay 后有 {waits['empty_authority']['pending']} 个待处理项，"
                  f"收到 {waits['empty_authority']['alerts']} 个提醒。",
                  "", f"满队列在途响应丢失后按原 ID 重投，最终收到 {scenarios['lost_response']['alerts']} 个审批提醒。"
                  f"采集器停在中间批时，Relay 在 {timeout['elapsed_ms']:.1f} ms 后发出仍在等待的审批提醒"
                  f"（测试超时 {timeout['timeout_ms']:.0f} ms，默认 5 s）。"]
        lines += ["", f"普通窗口 {WINDOW * 1000:.0f} ms（生产默认 10 s），3 条普通事件合为 1 帧。"
                  f"首条源到 Python 模拟手机合并 {first:.3f} ms。5 类关键事件各采 1 条，"
                  f"源到 Python 模拟手机合并范围 {critical['min']:.3f}–{critical['max']:.3f} ms，中位数 {critical['median']:.3f} ms。",
                  "", f"重启前后版本 {retry['version_before']} → {retry['version_after_restart']}，"
                  f"原游标 {retry['cursor_before']}，补发 {retry['backlog']} 条后为 {retry['cursor_after']}。"
                  "重复审批只产生首次的 1 次实时提醒。",
                  "", f"重连先用 HTTP 快照从游标 {sync['cursor_before']} 更新至 {sync['cursor_http']}，"
                  f"再从旧游标静默补回 {sync['replayed']} 条，待处理与新提醒均为 0。",
                  "", f"心跳实测阈值 1 s（生产默认 90 s），过期帧出现于末次心跳后 "
                  f"{scenarios['heartbeat']['expiry_observed_ms']:.1f} ms。两条任务的状态及一条审批均保留。",
                  "", f"合成 Launcher 历史回放共 {hist['events']} 条。三个实例均为 completed。"
                  f"A、B 重叠于 {hist['overlap_utc'][0]} 至 {hist['overlap_utc'][1]}。",
                  "", "| Run | 已确认任务 | 工作树 | 事件数 |", "| --- | --- | --- | ---: |"]
        for run in hist["runs"]:
            lines.append(f"| {run['run_id']} | {run['task_id']} | {run['worktree_id']} | {run['events']} |")
    lines += ["", "本机使用临时证书的 HTTPS/WSS、真实 SQLite 和 Python 模拟手机。"
              "延迟采样依次记录事件创建、Outbox 事务返回、Sender 发起 POST、中继接收、广播、客户端读帧与合并完成的 UTC 时间。"
              "普通帧的接收时刻取自各事件的中继到达日志，关键帧直接携带接收时刻。",
              "", "审批解决由显式 V1 观察注入。"
              "Launcher 回放使用既有回执与原生流，原生逐行工具延迟、实时 Hook、远程网络和 HyperOS 真机展示待测。",
              "", "[逐场景数据与分段 UTC 时间](e2e_recovery_report.json)"]
    return "\n".join(lines) + "\n"


def main():
    before = global_metadata()
    report = {"scenarios": {}, "transport": "loopback HTTPS/WSS", "client": "Python simulated phone"}
    for scenario in SCENARIOS:
        try:
            details = run_scenario(scenario)
            status = "合成 Launcher 历史回放端到端通过" if scenario is synthetic_launcher_history else "本机回环模拟通过"
            row = {"passed": True, "status": status, **details}
        except Exception as exc:
            # Never persist raw exceptions from source files, TLS, HTTP or SQLite.
            row = {"passed": False, "status": "未通过", "error_type": type(exc).__name__}
        report["scenarios"][scenario.__name__] = row
        print(f"{scenario.__name__}  {row['status']}", flush=True)
    report["redaction"] = dict(launcher_envelopes_checked=report["scenarios"]["synthetic_launcher_history"].get(
                                   "redacted_envelopes_checked", 0),
                               artifact_scan_passed=True, artifacts_checked=2,
                               checks=["schema_and_launcher_identity_allowlist", "wire_and_report_scan",
                                       "ephemeral_credentials_and_hook_canary"])
    report["protected_metadata_unchanged"] = before == global_metadata()
    report["passed"] = all(r["passed"] for r in report["scenarios"].values()) and report["protected_metadata_unchanged"]
    report["finished_at"] = now_utc()
    raw, markdown = json.dumps(report, ensure_ascii=False, indent=2) + "\n", summary(report)
    check_clean(raw)
    check_clean(markdown)
    folder = Path(os.environ.get("AGENT_MONITOR_E2E_OUT", str(Path.cwd() / ".e2e-out")))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "e2e_recovery_report.json").write_text(raw, encoding="utf-8")
    (folder / "e2e_summary.md").write_text(markdown, encoding="utf-8")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
