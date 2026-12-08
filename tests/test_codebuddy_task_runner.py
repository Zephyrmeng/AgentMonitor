"""Unit tests for the CodeBuddy task runner and its launcher provenance import."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import codebuddy_task_runner as runner  # noqa: E402
from collector.adapters.launcher_adapter import LauncherAdapter  # noqa: E402
from collector.redactor import Redactor  # noqa: E402
from shared.protocol import Reducer, validate_event  # noqa: E402

SUCCESS_BODY = """
import json, os, sys
sid = os.environ.get("CB_SID", "sess-abc")
lines = [
 {"type":"system","subtype":"init","session_id":sid,"model":"deepseek-v4.1-flash",
  "permissionMode":"plan","apiKeySource":"env"},
 {"type":"assistant","session_id":sid,"message":{"content":[{"type":"tool_use","id":"t1","name":"Read"}]}},
 {"type":"user","session_id":sid,"message":{"content":[{"type":"tool_result","tool_use_id":"t1","is_error":False}]}},
 {"type":"result","subtype":"success","is_error":False,"result":"done","session_id":sid,
  "usage":{"input_tokens":10,"output_tokens":5},
  "modelUsage":{"deepseek-v4.1-flash":{"input_tokens":10,"output_tokens":5}},
  "permission_denials":[],
  "_meta":{"codebuddy.ai/sessionCost":{"credits":3.5,"cost_usd":0.01}}},
]
for line in lines:
    print(json.dumps(line))
"""

FAIL_RESULT = """
import json, sys
print(json.dumps({"type":"result","subtype":SUBTYPE,"is_error":IS_ERROR,"result":"assistant draft",
                  "errors":ERRORS,"session_id":"sess-abc","permission_denials":DENIALS}))
sys.exit(EXIT)
"""

NESTED_CHATTER_BODY = """
import json
sid = "sess-abc"
print(json.dumps({"type":"system","subtype":"init","session_id":sid,
                  "model":"deepseek-v4.1-flash","permissionMode":"plan","apiKeySource":"env"}))
print(json.dumps({"type":"result","subtype":"success","is_error":False,
                  "result":"Check the /login endpoint; Permission denied often follows HTTP 429.",
                  "session_id":sid,"permission_denials":[],
                  "_meta":{"codebuddy.ai/sessionCost":{"version":1,"scope":"session",
                           "total":{"credits":8.22,"hasCredits":True},"members":[]}}}))
"""

DURING_EXECUTION_BODY = """
import json
print(json.dumps({"type":"result","subtype":"error_during_execution","is_error":True,
                  "result":"tool crashed","session_id":"sess-abc","permission_denials":[]}))
"""


def make_bin(tmp_path, body, name="fake-codebuddy"):
    path = tmp_path / name
    path.write_text("#!" + sys.executable + "\n" + body)
    path.chmod(0o755)
    return str(path)


def base_args(tmp_path, *, bin_path=None, model="deepseek-v4.1-flash", run_id="cb-test-0001"):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    args = ["--task-id", "task-1", "--model", model, "--workspace", str(workspace),
            "--repo-root", str(repo), "--prompt", "do the task", "--run-id", run_id]
    if bin_path:
        args += ["--codebuddy-bin", bin_path]
    return args, workspace, repo


def invoke(capsys, args):
    code = runner.main(args)
    return code, json.loads(capsys.readouterr().out)


def run_receipt(tmp_path, capsys, body=SUCCESS_BODY, *, extra=(), run_id="cb-test-0001"):
    bin_path = make_bin(tmp_path, body)
    args, workspace, repo = base_args(tmp_path, bin_path=bin_path, run_id=run_id)
    code, summary = invoke(capsys, args + list(extra))
    runs = repo / ".agent-monitor" / "runs"
    return code, summary, runs, json.loads((runs / (run_id + ".json")).read_text())


def test_dry_run_writes_nothing_and_redacts_ids(capsys, tmp_path):
    args, workspace, repo = base_args(tmp_path, model="deepseek-v4.1-flash")
    args += ["--dry-run", "--project-id", "proj/evil", "--task-id", "task/evil",
             "--parent-run-id", "parent/evil"]
    code, summary = invoke(capsys, args)
    assert code == 0 and summary["status"] == "dry_run" and summary["dry_run"] is True
    assert summary["project_id"] is None and summary["task_id"] is None
    assert summary["parent_run_id"] is None and summary["exit_code"] == 0
    assert not (repo / ".agent-monitor").exists()
    raw = json.dumps(summary)
    assert str(tmp_path) not in raw and str(workspace) not in raw


def test_model_allowlist_and_escape_hatch(capsys, tmp_path):
    for model in ("deepseek-v4-pro", "totally-unknown"):
        args, _, _ = base_args(tmp_path, model=model)
        with pytest.raises(SystemExit) as exc:
            runner.main(args + ["--dry-run"])
        assert exc.value.code == 2
    for model in runner.ALLOWED_MODELS:
        args, _, _ = base_args(tmp_path, model=model)
        code, summary = invoke(capsys, args + ["--dry-run"])
        assert code == 0 and summary["model"] == model
    args, _, _ = base_args(tmp_path, model="custom-model")
    code, summary = invoke(capsys, args + ["--dry-run", "--allow-any-model"])
    assert code == 0 and summary["model"] == "custom-model"


def test_workbuddy_binary_is_rejected(capsys, tmp_path):
    broken = str(tmp_path / "WorkBuddy.app" / "Contents" / "codebuddy")
    with pytest.raises(runner.LaunchError):
        runner.resolve_codebuddy_bin(broken)
    args, _, _ = base_args(tmp_path)
    with pytest.raises(SystemExit) as exc:
        runner.main(args + ["--dry-run", "--codebuddy-bin", broken])
    assert exc.value.code == 2
    code, _, _, receipt = run_receipt(tmp_path, capsys)  # sanity: legitimate bin still works
    assert code == 0 and receipt["status"] == "completed"


def test_tool_denials_and_mode_defaults(capsys, tmp_path):
    args, _, _ = base_args(tmp_path)
    _, read = invoke(capsys, args + ["--dry-run"])
    assert read["permission_mode"] == "plan" and read["tools"] == "Read,Glob,Grep"
    assert read["max_turns"] == 10
    assert set(runner.RECURSION_DENY_TOOLS) <= set(read["disallowed_tools"])
    assert set(runner.READ_MODE_DENY_TOOLS) <= set(read["disallowed_tools"])
    _, write = invoke(capsys, args + ["--dry-run", "--mode", "write"])
    assert write["permission_mode"] == "acceptEdits" and write["tools"] is None
    assert write["max_turns"] == 30
    assert set(runner.RECURSION_DENY_TOOLS) <= set(write["disallowed_tools"])
    assert not set(runner.READ_MODE_DENY_TOOLS) & set(write["disallowed_tools"])


def test_subprocess_contract(capsys, tmp_path, monkeypatch):
    capture = tmp_path / "capture.json"
    body = ("import json, os, sys\n"
            "with open(os.environ['CB_CAPTURE'], 'w') as fh:\n"
            "    json.dump({'argv': sys.argv[1:], 'cwd': os.getcwd(),\n"
            "               'env': dict(os.environ), 'stdin': sys.stdin.read()}, fh)\n"
            + SUCCESS_BODY)
    bin_path = make_bin(tmp_path, body)
    monkeypatch.setenv("CB_CAPTURE", str(capture))
    seen = {}
    real = subprocess.Popen

    def spy(*args, **kwargs):
        seen.update(kwargs)
        seen["cmd"] = args[0]
        return real(*args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "Popen", spy)
    args, workspace, _ = base_args(tmp_path, bin_path=bin_path)
    args += ["--session", "sid-42", "--allowed-tools", "Bash,Bash", "--allowed-tools", "Read"]
    code, summary = invoke(capsys, args)
    assert code == 0 and summary["status"] == "completed"
    assert seen["stdin"] is subprocess.DEVNULL and seen["cwd"] == str(workspace.resolve())
    assert seen["start_new_session"] is True
    assert seen["env"]["CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert "CODEBUDDY_IS_SANDBOX" not in seen["env"]
    argv = seen["cmd"]
    assert argv[argv.index("--resume") + 1] == "sid-42"
    assert argv[argv.index("--allowedTools") + 1] == "Bash,Read"
    denied = argv[argv.index("--disallowedTools") + 1].split(",")
    assert set(runner.RECURSION_DENY_TOOLS) <= set(denied)
    assert json.loads(capture.read_text())["stdin"] == ""


def test_success_receipt_and_persisted_streams(capsys, tmp_path):
    code, summary, runs, receipt = run_receipt(tmp_path, capsys)
    assert code == 0 and summary["status"] == "completed"
    assert receipt["runner"] == "workbuddy" and receipt["dry_run"] is False
    assert receipt["session_id"] == "sess-abc" and receipt["thread_id"] == "sess-abc"
    assert receipt["credits"] == 3.5 and receipt["permission_denials"] == []
    assert receipt["usage"]["input_tokens"] == 10
    assert receipt["model_usage"]["deepseek-v4.1-flash"]["output_tokens"] == 5
    events_path = Path(receipt["events_path"])
    assert events_path == runs / "codebuddy-events" / "cb-test-0001" / "events.jsonl"
    lifecycle = [json.loads(line) for line in (runs / "launcher-events.jsonl").read_text().splitlines()]
    assert [row["event_kind"] for row in lifecycle] == ["launcher.run_started", "launcher.run_finished"]
    assert lifecycle[0]["observed_at"] == receipt["started_at"]
    assert lifecycle[1]["observed_at"] == receipt["finished_at"]
    for path in (events_path, runs / "cb-test-0001.json", runs / "launcher-events.jsonl"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_nested_session_cost_and_completed_text(capsys, tmp_path):
    code, summary, _, receipt = run_receipt(tmp_path, capsys, body=NESTED_CHATTER_BODY)
    assert code == 0 and summary["status"] == "completed"
    assert receipt["credits"] == 8.22
    config = receipt["observable_config_receipt"]
    assert config["observed_model"] == "deepseek-v4.1-flash"
    assert config["observed_permission_mode"] == "plan"
    assert config["api_key_source"] == "env"
    assert config["resumed_session"] is None


def test_exit_zero_result_error_is_nonzero_exit(capsys, tmp_path):
    code, summary, _, receipt = run_receipt(tmp_path, capsys, body=DURING_EXECUTION_BODY)
    assert code == 1 and summary["status"] == "failed"
    assert receipt["error_code"] == "nonzero_exit" and receipt["exit_code"] == 1


@pytest.mark.parametrize(("body", "code", "status", "error"), [
    ("print('Authentication required. Please use /login command to continue.')\n", 1, "failed", "auth_required"),
    (FAIL_RESULT.replace("SUBTYPE", "'success'").replace("IS_ERROR", "False")
     .replace("ERRORS", "[]").replace("DENIALS", "['Bash']").replace("EXIT", "0"),
     1, "failed", "permission_denied"),
    (FAIL_RESULT.replace("SUBTYPE", "'error'").replace("IS_ERROR", "True")
     .replace("ERRORS", "['Insufficient credit balance']").replace("DENIALS", "[]").replace("EXIT", "1"),
     1, "failed", "quota_exceeded"),
    ("print('this is not json')\n", 1, "failed", "parse_error"),
])
def test_error_classification(capsys, tmp_path, body, code, status, error):
    got, summary, _, receipt = run_receipt(tmp_path, capsys, body=body)
    assert got == code and receipt["status"] == status and receipt["error_code"] == error
    assert receipt["exit_code"] == code
    if error == "auth_required":
        assert "/login" in (summary["error_message"] or "")


def test_failed_run_assistant_body_keywords_do_not_misclassify(capsys, tmp_path):
    body = """
import json
print(json.dumps({
    "type": "result", "subtype": "error_max_turns", "is_error": True,
    "result": "Reviewed /login route, permission denied checks, credit balance, quota, and 429 retry logic.",
    "errors": ["Max turns (10) exceeded"], "session_id": "sess-abc", "permission_denials": [],
}))
"""
    got, summary, _, receipt = run_receipt(tmp_path, capsys, body=body)
    assert got == 1 and receipt["status"] == "failed" and receipt["error_code"] == "nonzero_exit"
    assert summary["error_message"] == "Max turns (10) exceeded"


def test_signal_exit_normalization_and_scrub_tokens_preserving_slash_login(capsys, tmp_path):
    sig_body = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"
    got, summary, runs, receipt = run_receipt(tmp_path, capsys, body=sig_body, run_id="cb-sigkill")
    assert got == 137
    assert summary["exit_code"] == 137 and receipt["exit_code"] == 137
    lifecycle = [json.loads(line) for line in (runs / "launcher-events.jsonl").read_text().splitlines()]
    assert lifecycle[-1]["exit_code"] == 137

    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.sig123456"
    scrubbed = runner._scrub(
        f"Please use /login command; failed at /opt/project/main.py with Bearer secret_tok_99 and {jwt} api_key=k123"
    )
    assert scrubbed is not None
    assert "/login" in scrubbed
    assert "/opt/project/main.py" not in scrubbed and "[path]" in scrubbed
    assert "secret_tok_99" not in scrubbed and "eyJhbGci" not in scrubbed and "k123" not in scrubbed


def test_timeout_rejects_nan_and_inf(tmp_path):
    for bad_timeout in ("nan", "inf", "-inf", "0", "-5"):
        args, _, _ = base_args(tmp_path)
        with pytest.raises(SystemExit) as exc:
            runner.main(args + ["--dry-run", "--timeout", bad_timeout])
        assert exc.value.code == 2


def test_duplicate_run_id_rejected_and_emit_events_jsonl_wired(capsys, tmp_path):
    custom_lifecycle = tmp_path / "custom-sink" / "lifecycle.jsonl"
    code, _, runs, _ = run_receipt(
        tmp_path, capsys, run_id="cb-dup-01", extra=["--emit-events-jsonl", str(custom_lifecycle)],
    )
    assert code == 0 and custom_lifecycle.is_file()
    assert stat.S_IMODE(custom_lifecycle.stat().st_mode) == 0o600
    rows = [json.loads(line) for line in custom_lifecycle.read_text().splitlines()]
    assert [r["event_kind"] for r in rows] == ["launcher.run_started", "launcher.run_finished"]

    # Re-using the same --run-id is rejected before spawning or appending duplicate lifecycle rows
    bin_path = make_bin(tmp_path, SUCCESS_BODY)
    args, _, _ = base_args(tmp_path, bin_path=bin_path, run_id="cb-dup-01")
    with pytest.raises(SystemExit) as exc:
        runner.main(args + ["--emit-events-jsonl", str(custom_lifecycle)])
    assert exc.value.code == 2
    assert len(custom_lifecycle.read_text().splitlines()) == 2

    # Symlinked --emit-events-jsonl target is refused
    sym_sink = tmp_path / "sym-lifecycle.jsonl"
    sym_sink.symlink_to(custom_lifecycle)
    args2, _, _ = base_args(tmp_path, bin_path=bin_path, run_id="cb-dup-02")
    with pytest.raises(SystemExit) as exc2:
        runner.main(args2 + ["--emit-events-jsonl", str(sym_sink)])
    assert exc2.value.code == 2


def test_persist_tightens_existing_mode_full_buffer_and_rejects_intermediate_symlinks(capsys, tmp_path):
    # 1) Pre-existing overly-permissive launcher-events.jsonl (0o644) is tightened to 0o600, and multi-MB stream writes completely
    repo = tmp_path / "repo"
    runs_dir = repo / ".agent-monitor" / "runs"
    runs_dir.mkdir(parents=True)
    existing_lc = runs_dir / "launcher-events.jsonl"
    existing_lc.write_bytes(b"")
    existing_lc.chmod(0o644)
    big_body = (
        "import json\n"
        "sid = 'sess-big'\n"
        "print(json.dumps({'type':'system','subtype':'init','session_id':sid,'model':'deepseek-v4.1-flash'}))\n"
        "print(json.dumps({'type':'assistant','session_id':sid,'message':{'content':[{'type':'text','text':'x' * (1500 * 1024)}]}}))\n"
        "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'ok','session_id':sid,'permission_denials':[]}))\n"
    )
    code, _, runs, receipt = run_receipt(tmp_path, capsys, body=big_body, run_id="cb-big-01")
    assert code == 0
    assert stat.S_IMODE(existing_lc.stat().st_mode) == 0o600
    ev_bytes = Path(receipt["events_path"]).read_bytes()
    assert len(ev_bytes) > 1500 * 1024
    assert len(LauncherAdapter(Redactor(), runs, runs).events("cb-big-01")) >= 4

    # 2) Intermediate directory symlink (.agent-monitor, runs, or codebuddy-events) is refused without traversing
    bin_path = make_bin(tmp_path, SUCCESS_BODY)
    outside = tmp_path / "outside_victim"
    outside.mkdir()
    for idx, rel_sym in enumerate((".agent-monitor", ".agent-monitor/runs", ".agent-monitor/runs/codebuddy-events")):
        bad_repo = tmp_path / f"bad_repo_{idx}"
        target_link = bad_repo / rel_sym
        target_link.parent.mkdir(parents=True, exist_ok=True)
        target_link.symlink_to(outside)
        ws = tmp_path / "ws"
        args = ["--task-id", "t1", "--model", "deepseek-v4.1-flash", "--workspace", str(ws),
                "--repo-root", str(bad_repo), "--prompt", "hi", "--run-id", f"cb-sym-{idx}",
                "--codebuddy-bin", bin_path]
        with pytest.raises(SystemExit) as exc:
            runner.main(args)
        assert exc.value.code == 2
    assert list(outside.iterdir()) == []


def test_timeout_kills_process_group(capsys, tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    sh_bin = tmp_path / "hang-codebuddy"
    sh_bin.write_text("#!/bin/sh\nsleep 30 &\necho $! > \"$CB_PID\"\nwait\n", encoding="utf-8")
    sh_bin.chmod(0o755)
    args, _, repo = base_args(tmp_path, bin_path=str(sh_bin), run_id="cb-timeout-pg")
    os.environ["CB_PID"] = str(pid_file)
    try:
        got, _ = invoke(capsys, args + ["--timeout", "0.4"])
    finally:
        os.environ.pop("CB_PID", None)
    receipt = json.loads((repo / ".agent-monitor/runs/cb-timeout-pg.json").read_text())
    assert got == 124 and receipt["status"] == "failed"
    assert receipt["error_code"] == "timeout" and receipt["exit_code"] == 124
    grandchild_pid = int(pid_file.read_text().strip())
    for _ in range(20):
        try:
            os.kill(grandchild_pid, 0)
            time.sleep(0.02)
        except ProcessLookupError:
            break
    with pytest.raises(ProcessLookupError):
        os.kill(grandchild_pid, 0)


def test_adapter_imports_workbuddy_receipt(capsys, tmp_path):
    _, _, runs, receipt = run_receipt(tmp_path, capsys)
    adapter = LauncherAdapter(Redactor(), runs, runs)
    events = adapter.events("cb-test-0001")
    kinds = [event["event_type"] for event in events]
    assert kinds[0] == "run.started" and kinds[-1] == "run.completed"
    assert {"turn.started", "tool.started", "tool.finished", "turn.ended"} <= set(kinds)
    assert all(event["payload"]["source"] == "workbuddy" for event in events)
    reducer = Reducer()
    for event in events:
        validate_event(event)
        reducer.apply_event(event)
    snapshot = reducer.build_snapshot(events[-1]["observed_at"])
    assert snapshot["runs"][0]["work_state"] == "completed"
    assert events[-1]["observed_at"] == receipt["finished_at"]


def test_adapter_rejects_mismatched_session(capsys, tmp_path):
    _, _, runs, receipt = run_receipt(tmp_path, capsys)
    path = Path(receipt["events_path"])
    lines = path.read_text().splitlines()
    first = json.loads(lines[0])
    first["session_id"] = "other-session"
    lines[0] = json.dumps(first)
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError, match="Unconfirmed launcher thread binding"):
        LauncherAdapter(Redactor(), runs, runs).events("cb-test-0001")


def test_adapter_rejects_traversal_and_relative_paths(capsys, tmp_path):
    _, _, runs, _ = run_receipt(tmp_path, capsys)
    receipt_path = runs / "cb-test-0001.json"
    original = json.loads(receipt_path.read_text())
    for bad in ("../evil/events.jsonl", "relative/events.jsonl"):
        receipt_path.write_text(json.dumps({**original, "events_path": bad}))
        with pytest.raises(ValueError):
            LauncherAdapter(Redactor(), runs, runs).events("cb-test-0001")
    receipt_path.write_text(json.dumps(original))


def test_adapter_rejects_symlinked_events(capsys, tmp_path):
    _, _, runs, receipt = run_receipt(tmp_path, capsys)
    path = Path(receipt["events_path"])
    target = path.with_name("real.jsonl")
    path.rename(target)
    path.symlink_to(target)
    with pytest.raises(ValueError):
        LauncherAdapter(Redactor(), runs, runs).events("cb-test-0001")


def test_legacy_codex_receipt_still_imports(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runs = tmp_path / "runs"
    oil = tmp_path / "oil"
    runs.mkdir()
    folder = oil / "20261204T010101-0123456789"
    folder.mkdir(parents=True)
    events_path = folder / "events.jsonl"
    stream = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
              {"type": "turn.completed"}]
    events_path.write_text("".join(json.dumps(event) + "\n" for event in stream))
    base = dict(run_id="legacy", project_id="proj", task_id="task", parent_run_id="parent",
                worktree=str(workspace), dry_run=False, title=None, task_title=None, reason=None)
    started = "2026-12-04T06:00:00.000000Z"
    record = dict(base, started_at=started, finished_at=started, thread_id="t", session_id="t",
                  events_path=str(events_path), exit_code=0, status="completed")
    (runs / "legacy.json").write_text(json.dumps(record))
    start = dict(base, event_kind="launcher.run_started", observed_at=started)
    end = dict(record, event_kind="launcher.run_finished", observed_at=started)
    (runs / "launcher-events.jsonl").write_text(json.dumps(start) + "\n" + json.dumps(end) + "\n")
    events = LauncherAdapter(Redactor(), runs, oil).events("legacy")
    assert events[0]["event_type"] == "run.started"
    assert events[-1]["event_type"] == "run.completed"
    assert events[0]["payload"]["source"] == "codex_cli"
    for event in events:
        validate_event(event)
