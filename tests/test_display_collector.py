"""Natural titles at the producer boundaries, durable hook binding and legacy delivery."""
import base64
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collector.adapters import antigravity_hook, codex_hook
from collector.adapters.launcher_adapter import LauncherAdapter
from collector.outbox import Outbox
from collector.redactor import Redactor, extract_prompt_title, safe_project_name, sanitize_display_text
from collector.sender import Sender
from shared.protocol import DISPLAY_FIELDS, Reducer


@pytest.mark.parametrize("unsafe", [
    "sk-" + "0" * 20, "Bearer example", "ghp_" + "a" * 12, "AKIA" + "A" * 16,
    "AIza" + "z" * 20, "-----BEGIN OPENSSH PRIVATE KEY-----", "https://u:p@example.org",
    "api_key=abc", "secret : value", '"password": "value"', "to\x00ken=abc",
    "glpat-" + "_a" * 4, "sk_live_" + "a" * 10, "rk_test_" + "b" * 10,
    "pk_live_" + "c" * 10, "xoxb-" + "a-" * 5, "npm_" + "d" * 12,
    "pypi-" + "_-" * 6, "hf_" + "f" * 12, "eyJabcdefgh.12345678",
    "eyJabcdefgh.12345678.abcdefgh",
    "amc_" + "0" * 24, "amv_" + "1" * 24, "amc1-" + "a" * 24, "amv1-" + "b" * 24,
    "amv_1234", "amc_!@#$", "amc1-xyz", "amv1-9!@",
])
def test_secrets_rejected_before_truncation_or_line_selection(unsafe):
    assert sanitize_display_text("题" * 90 + " " + unsafe, max_len=80) is None
    assert extract_prompt_title("# 公开标题\n" + unsafe) is None


@pytest.mark.parametrize("unsafe", ["/Users/example/Repo", r"C:\Users\Example\Repo",
                                    "修复 `/private/repo`", "git reset HEAD",
                                    "Traceback (most recent call last):", "def main():",
                                    'print("private")', "export SOME_VAR=local"])
def test_raw_content_is_not_a_title(unsafe):
    assert sanitize_display_text(unsafe, max_len=80) is None
    assert extract_prompt_title(unsafe) is None


def test_normalize_and_shorten():
    assert sanitize_display_text(" \r测试\t\n文本\x00\x7f  ", max_len=80) == "测试 文本"
    assert sanitize_display_text("甲乙 " + "a" * 80, max_len=4) == "甲乙…"
    assert sanitize_display_text("🚀" * 81, max_len=80) == "🚀" * 79 + "…"
    assert sanitize_display_text("标题", max_len=1) == "…"
    for value in (None, 1, {}, "\n\x00\t", "\ufeff \ufeff"):
        assert sanitize_display_text(value, max_len=80) is None
    assert extract_prompt_title("\n ## 修复 UI/UX · 预览\n请查看这些详细信息") == "修复 UI/UX · 预览"
    assert extract_prompt_title("\n ### \n ## 后续标题") is None
    assert extract_prompt_title("#\n\t") is None


def test_project_name_fallback_and_mapping():
    path = "/Users/example/Documents/Dev/AgentMonitor"
    redactor = Redactor({"workspaces": {path: {"project_name": "安卓监视器"}},
                         "aliases": {"project_names": {"p": "项目别名"}}})
    assert redactor.project_name(path, project_id="p") == "安卓监视器"
    assert redactor.project_name("/checkout/feature", project_id="p") == "项目别名"
    assert safe_project_name(path) == safe_project_name(path + "/") == "AgentMonitor"
    assert safe_project_name(r"C:\Users\example\项目甲") == "项目甲"
    for cwd in (None, "", "/", "~", ".", "..", str(Path.home()), "/home/example", "/Users/example",
                r"C:\Users\example", "C:/", "//server/share", "https://example.org/a", "/tmp/."):
        assert safe_project_name(cwd) is None


def test_codex_frozen_session_then_prompt_and_child(tmp_path):
    db = tmp_path / "outbox.sqlite"
    base = dict(session_id="session", cwd="/Users/example/Monitor")
    with Outbox(db) as queue:
        start = codex_hook.observe(dict(base, hook_event_name="SessionStart"), "codex_cli", Redactor(), queue)
        assert start["payload"]["project_name"] == "Monitor" and "run_title" not in start["payload"]
    with Outbox(db) as queue:
        def hook(name, **extra):
            record = dict(base, hook_event_name=name, **extra)
            return codex_hook.observe(record, "codex_cli", Redactor(), queue)["payload"]
        prompt = hook("UserPromptSubmit", prompt="\n# 实现标题\n这段正文只留在本机")
        assert prompt["run_id"] == start["payload"]["run_id"] and prompt["run_title"] == "实现标题"
        alias_title = hook("UserPromptSubmit", title="显式标题", prompt="其他文本")
        assert alias_title["run_title"] == "显式标题"
        child = hook("SubagentStart", agent_id="child", agent_role="测试员")
        assert child["run_id"] != prompt["run_id"] and child["parent_run_id"] == prompt["run_id"]
        assert child["run_title"] == "测试员"
        assert hook("SubagentStop", agent_id="child", description="验证归约器")["run_title"] == "验证归约器"
        assert "run_title" not in hook("SubagentStop", agent_id="child")
        assert "run_title" not in hook("UserPromptSubmit", prompt="password=private")
        for (raw,) in queue.db.execute("SELECT identity FROM hook_sessions"):
            assert set(json.loads(raw)) == {"source", "project_id", "worktree_id", "task_id",
                                            "task_id_confirmed", "run_id", "parent_run_id",
                                            "session_id", "capabilities"}
        assert "这段正文" not in str(queue.peek_batch(32))


def test_outbox_uses_frozen_task_confirmation():
    unconfirmed = Redactor().independent("codex_cli", "s", None)
    with Outbox(":memory:") as queue:
        queue.observe_hook(unconfirmed, "run.started")
        for identity in (unconfirmed, {**unconfirmed, "task_id_confirmed": True, "task_id": "claimed"}):
            event = queue.observe_hook({**identity, "task_title": "无依据"}, "run.observed")
            assert "task_title" not in event["payload"]
            assert event["payload"]["task_id_confirmed"] is False


def test_outbox_preserves_display_labels_when_worktree_or_unmapped_project_refines():
    frozen_identity = Redactor().independent("antigravity", "conv-wt", None)
    assert frozen_identity["project_id"] == "project-unmapped"
    assert frozen_identity["worktree_id"] is None

    with Outbox(":memory:") as queue:
        e0 = queue.observe_hook(frozen_identity, "run.started")

        # 1) Same unmapped project refines worktree_id (e.g. after git worktree support rollout).
        refined_wt = {
            **frozen_identity,
            "worktree_id": "checkout_flow_review",
            "project_name": "demo_web",
            "run_title": "样例结账监控",
        }
        e1 = queue.observe_hook(refined_wt, "run.observed")
        ev1 = e1["payload"]
        assert ev1["worktree_id"] is None  # Frozen ownership stays immutable for relay Reducer compatibility.
        assert ev1["project_name"] == "demo_web"
        assert ev1["run_title"] == "样例结账监控"

        # End-to-end check: Reducer accepts the refined event without rejecting frozen identity.
        reducer = Reducer(authority_id="auth-test")
        assert reducer.apply_event(e0).applied is True
        assert reducer.apply_event(e1).applied is True
        snap = reducer.build_snapshot(now_utc=e1["observed_at"])
        run_view, = snap["runs"]
        assert run_view["project_name"] == "demo_web"
        assert run_view["run_title"] == "样例结账监控"
        assert "project_name" not in snap["projects"][0]

        # 2) Previously unmapped project later gains an explicit mapping in mapping.json.
        refined_mapped = {
            **frozen_identity,
            "project_id": "project-demo-web",
            "worktree_id": "wt-main",
            "project_name": "demo_web",
            "run_title": "样例结账监控",
        }
        ev2 = queue.observe_hook(refined_mapped, "turn.started")["payload"]
        assert ev2["project_id"] == "project-unmapped"
        assert ev2["project_name"] == "demo_web"
        assert ev2["run_title"] == "样例结账监控"

    # 3) Same explicitly mapped project changing worktree_id keeps both project_name and matching task_title.
    mapped_confirmed = {
        **Redactor({"workspaces": {"/repo/a": {"project_id": "project-a", "worktree_id": "wt-1"}}}).independent(
            "antigravity", "conv-mapped-wt", "/repo/a"
        ),
        "task_id": "task-1",
        "task_id_confirmed": True,
    }
    with Outbox(":memory:") as queue:
        queue.observe_hook(mapped_confirmed, "run.started")
        ev3 = queue.observe_hook(
            {**mapped_confirmed, "worktree_id": "wt-2", "project_name": "项目A", "task_title": "任务一", "run_title": "会话A"},
            "run.observed",
        )["payload"]
        assert ev3["worktree_id"] == "wt-1"
        assert ev3["project_name"] == "项目A"
        assert ev3["task_title"] == "任务一"
        assert ev3["run_title"] == "会话A"

    # 4) Locked unmapped worktree gaining an explicit mapping for the same worktree keeps project_name.
    locked_unmapped = {**frozen_identity, "run_id": "run-locked-wt", "worktree_id": "wt-a"}
    with Outbox(":memory:") as queue:
        queue.observe_hook(locked_unmapped, "run.started")
        ev4 = queue.observe_hook(
            {**locked_unmapped, "project_id": "project-demo", "project_name": "demo_web", "run_title": "补映射"},
            "run.observed",
        )["payload"]
        assert ev4["project_name"] == "demo_web"
        assert ev4["run_title"] == "补映射"


def test_outbox_blocks_cross_project_and_cross_session_display_pollution():
    mapped_a = Redactor({"workspaces": {"/repo/a": {"project_id": "project-a", "worktree_id": "wt-a"}}}).independent(
        "antigravity", "conv-mapped", "/repo/a"
    )
    with Outbox(":memory:") as queue:
        queue.observe_hook(mapped_a, "run.started")

        # Different explicitly mapped project must not overwrite project_name, while same-session run_title survives.
        cross_project = {
            **mapped_a,
            "project_id": "project-b",
            "worktree_id": "wt-b",
            "project_name": "项目B",
            "run_title": "同一对话标题",
        }
        ev1 = queue.observe_hook(cross_project, "run.observed")["payload"]
        assert ev1["project_id"] == "project-a"
        assert "project_name" not in ev1
        assert ev1["run_title"] == "同一对话标题"

        # Mismatched core provenance (session_id / source / parent_run_id) drops all display fields.
        for bad_core in (
            {"session_id": "session-other"},
            {"source": "codex_cli"},
            {"parent_run_id": "run-parent"},
        ):
            ev_bad = queue.observe_hook(
                {**mapped_a, **bad_core, "project_name": "伪造项目", "run_title": "伪造标题"},
                "run.observed",
            )["payload"]
            assert "project_name" not in ev_bad
            assert "run_title" not in ev_bad

        # Mapped project receiving an unmapped directory drops project_name while keeping run_title.
        ev_unmapped = queue.observe_hook(
            {**mapped_a, "project_id": "project-unmapped", "worktree_id": None, "project_name": "tmp", "run_title": "仍同会话"},
            "run.observed",
        )["payload"]
        assert "project_name" not in ev_unmapped
        assert ev_unmapped["run_title"] == "仍同会话"

    # Confirmed task_title is dropped on task_id mismatch, cross-project same task_id, or unconfirmed incoming event.
    confirmed = {
        **mapped_a,
        "run_id": "run-confirmed-task",
        "task_id": "task-1",
        "task_id_confirmed": True,
    }
    with Outbox(":memory:") as queue:
        queue.observe_hook(confirmed, "run.started")
        for bad_task in (
            {"task_id": "task-2", "task_title": "串台任务"},
            {"project_id": "project-b", "task_id": "task-1", "task_title": "跨项目同号任务"},
            {"task_id_confirmed": False, "task_id": None, "task_title": "未确认任务"},
        ):
            ev_task = queue.observe_hook({**confirmed, **bad_task, "run_title": "原运行标题"}, "run.observed")["payload"]
            assert ev_task["task_id"] == "task-1"
            assert "task_title" not in ev_task
            assert ev_task["run_title"] == "原运行标题"

    # Once an unmapped run locks a specific worktree, neither an auxiliary non-worktree workspace
    # nor a different worktree may overwrite project_name, while run_title still survives.
    locked_wt = {
        **Redactor().independent("antigravity", "conv-multi-ws", None),
        "worktree_id": "checkout_flow_review",
    }
    with Outbox(":memory:") as queue:
        queue.observe_hook({**locked_wt, "project_name": "demo_web"}, "run.started")
        for other_wt, other_name in ((None, "demo_web_Design"), ("other_wt", "OtherRepo")):
            ev_aux = queue.observe_hook(
                {**locked_wt, "worktree_id": other_wt, "project_name": other_name, "run_title": "样例结账监控"},
                "run.observed",
            )["payload"]
            assert ev_aux["worktree_id"] == "checkout_flow_review"
            assert "project_name" not in ev_aux
            assert ev_aux["run_title"] == "样例结账监控"


@pytest.mark.parametrize("header", [b'{"alg":"HS256"}', b'{ "alg": "HS256" }'])
def test_codex_hook_omits_signed_empty_claims_jwt_from_outbox(header):
    def segment(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b"=")

    message = segment(header) + b"." + segment(b"{}")
    signature = segment(hmac.digest(b"x" * 32, message, "sha256"))
    token = (message + b"." + signature).decode("ascii")
    with Outbox(":memory:") as queue:
        record = dict(hook_event_name="UserPromptSubmit", session_id="s", title=token)
        codex_hook.observe(record, "codex_cli", Redactor(), queue)
        assert "run_title" not in queue.peek()["payload"]


@pytest.mark.parametrize(("title", "expected"), [
    ("排查/Users/alice/app", None), ("请检查/Volumes/Demo/Reports", None),
    ("查看 /etc/passwd", None), ("备份 ~/notes", None), (r"修复 C:\work\report", None),
    ("查看 \\\\fileserver\\share", None), ("/Users/example/Repo", None),
    ("请检查/财务报表（终稿，已审）.xlsx", "请检查/财务报表（终稿，已审）.xlsx"),
    ("核验读/写、浅/深色", "核验读/写、浅/深色"),
    ("核验读/写（浅/深色）", "核验读/写（浅/深色）"),
    ("核验读/写，浅/深色", "核验读/写，浅/深色"),
    ("核验 HTTP/WS 与 v0.8/v0.9", "核验 HTTP/WS 与 v0.8/v0.9"),
    ("核验 dev.agentmonitor.app", "核验 dev.agentmonitor.app"),
    ("HTTP/WS", "HTTP/WS"), ("v0.8/v0.9", "v0.8/v0.9"),
    ("读/写", "读/写"), ("浅/深色", "浅/深色"),
])
def test_embedded_paths_and_slash_phrases_in_codex_outbox(title, expected):
    with Outbox(":memory:") as queue:
        record = dict(hook_event_name="UserPromptSubmit", session_id="s", prompt="任务：" + title)
        codex_hook.observe(record, "codex_cli", Redactor(), queue)
        payload = queue.peek()["payload"]
        if expected is None:
            assert "run_title" not in payload
        else:
            assert payload["run_title"] == expected


@pytest.mark.parametrize(("fields", "expected"), [
    ({"prompt": "# 检查 glpat-abcdefgh"}, None),
    ({"title": "检查 sk_live_0123456789"}, None),
    ({"prompt": "任务：请检查/Volumes/Demo/Reports"}, None),
    ({"run_title": "排查/Users/alice/app"}, None),
    ({"prompt": "# 核对 /private/var/log"}, None),
    ({"prompt": r"Task: 修复C:\work\report"}, None),
    ({"prompt": "Title: 备份~/notes"}, None),
    ({"prompt": "帮我看一下登录为什么超时"}, None),
    ({"prompt": "先阅读正文\n# 后续标题"}, None),
    ({"prompt": "# 修复登录超时\n正文留在本机"}, "修复登录超时"),
    ({"prompt": "\n  任务：核验暗色对比度"}, "核验暗色对比度"),
    ({"prompt": "Task: 核对 HTTP/WS 与 v0.8/v0.9"}, "核对 HTTP/WS 与 v0.8/v0.9"),
    ({"title": "显式标题", "prompt": "普通正文"}, "显式标题"),
    ({"run_title": "实例标题", "prompt": "# 次选标题"}, "实例标题"),
])
def test_codex_hook_stdin_to_durable_outbox(tmp_path, fields, expected):
    db, mapping = tmp_path / "outbox.sqlite", tmp_path / "mapping.json"
    mapping.write_text("{}")
    record = dict(hook_event_name="UserPromptSubmit", session_id="s", **fields)
    hook = Path(__file__).resolve().parents[1] / "collector/hook_cli.py"
    env = {**os.environ, "AGENT_MONITOR_CODEX_DIR": "", "AGENT_MONITOR_ANTIGRAVITY_DIR": ""}
    result = subprocess.run([sys.executable, "-IB", str(hook), "codex_cli", str(db), str(mapping)],
                            input=json.dumps(record), capture_output=True, text=True, check=True, env=env)
    assert result.stdout.strip() == "{}"
    with Outbox(db) as queue:
        batch, more = queue.peek_batch(2)
        event, = batch
        assert not more and event["event_type"] == "turn.started"
        payload = event["payload"]
        if expected is None:
            assert "run_title" not in payload
        else:
            assert payload["run_title"] == expected


@pytest.mark.parametrize("key", ["runTitle", "conversationTitle", "taskTitle", "title"])
def test_antigravity_only_explicit_titles(key):
    base = {"conversationId": "ag", "hookEventName": "PreInvocation", "cwd": "/projects/监视器",
            "lastUserInput": "原始对话"}
    with Outbox(":memory:") as queue:
        first = antigravity_hook.observe(base, Redactor(), queue)["payload"]
        assert "run_title" not in first and first["project_name"] == "监视器"
        named = antigravity_hook.observe({**base, key: " 本轮\t核验 "}, Redactor(), queue)["payload"]
        assert named["run_title"] == "本轮 核验" and "task_title" not in named


@pytest.mark.parametrize(("explicit", "historical", "expected"), [
    ({"title": "验收\n标题", "task_title": "第一阶段"}, {"reason": "后备"}, "验收 标题"),
    ({}, {"reason": "历史用途"}, "历史用途"),
    ({}, {"title": "token=secret", "reason": "安全后备"}, "安全后备"),
    ({}, {"reason": "请检查/Volumes/Demo/Reports"}, None),
    ({}, {"reason": "核验 glpat-abcdefgh"}, None),
    ({}, {}, None),
])
def test_launcher_adapter_with_synthetic_and_legacy_receipts(tmp_path, explicit, historical, expected):
    path = tmp_path / "20261204T010101-0123456789/events.jsonl"
    path.parent.mkdir()
    path.write_text(json.dumps({"type": "thread.started", "thread_id": "t"}) + "\n")
    runs = tmp_path / ".agent-monitor/runs"
    runs.mkdir(parents=True)
    record = {
        "schema_version": 1, "project_id": "demo", "task_id": "t", "run_id": "r",
        "parent_run_id": "orchestrator-main", "worktree": str(tmp_path / "项目"),
        "dry_run": False, "started_at": "2026-06-01T08:00:00Z", "finished_at": "2026-06-01T08:00:10Z",
        "exit_code": 0, "status": "completed", "session_id": "t", "thread_id": "t",
        "events_path": str(path), "error_code": None,
        **historical, **explicit,
    }
    (runs / "r.json").write_text(json.dumps(record, ensure_ascii=False))
    start_row = {**record, "event_kind": "launcher.run_started", "observed_at": record["started_at"], "status": "running"}
    end_row = {**record, "event_kind": "launcher.run_finished", "observed_at": record["finished_at"]}
    (runs / "launcher-events.jsonl").write_text(
        json.dumps(start_row, ensure_ascii=False) + "\n" + json.dumps(end_row, ensure_ascii=False) + "\n"
    )
    imported = LauncherAdapter(Redactor(), runs, tmp_path).events("r")
    for event in imported:
        p = event["payload"]
        assert p["project_name"] == "项目" and p["task_id_confirmed"]
        assert p.get("run_title") == expected and ("run_title" in p) == bool(expected)
        assert p.get("task_title") == ("第一阶段" if explicit else None)
    event = imported[0]
    old = {**event, "payload": {k: v for k, v in event["payload"].items() if k not in DISPLAY_FIELDS}}
    with Outbox(":memory:") as q:
        assert q.enqueue(old) and q.peek_batch(1) == ([old], False)
        assert q.enqueue(event) and q.peek_batch(1) == ([old], False)
        with pytest.raises(ValueError):
            q.enqueue({**event, "seq": event["seq"] + 1})


def test_legacy_relay_422_fallback_preserves_fifo_and_retry(tmp_path):
    db = tmp_path / "queue"
    attempts = []
    statuses = iter([422, 503, 422, 200])

    def post(body):
        attempts.append(body)
        return next(statuses)

    with Outbox(db) as queue:
        identity = Redactor().independent("codex_cli", "session", None)
        head = queue.observe_hook({**identity, "run_title": "测试"}, "run.started")
        tail = queue.emit("collector.heartbeat", {"status": "alive"})
        sender = Sender(queue, post, clock=lambda: 0, batch_size=1)
        sender.next_heartbeat = float("inf")
        assert not sender.tick() and queue.peek() == head
    with Outbox(db) as queue:
        sender = Sender(queue, post, clock=lambda: 1)
        sender.next_heartbeat = float("inf")
        assert sender.tick() and queue.peek() == tail
    legacy = {**head, "payload": {k: v for k, v in head["payload"].items() if k not in DISPLAY_FIELDS}}
    assert attempts[::2] == [{"events": [head], "drain_more": True}] * 2
    assert attempts[1::2] == [{"events": [legacy], "drain_more": True}] * 2
