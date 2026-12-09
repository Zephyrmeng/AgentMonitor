"""Isolated tests for local read-only Antigravity/Codex title & source enrichment."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collector.adapters import antigravity_hook, codex_hook
from collector.local_titles import (
    AntigravityLocalMetadata,
    CodexLocalMetadata,
    WorkBuddyLocalMetadata,
    classify_codex_source,
    is_kimi_session_lock_alive,
    lookup_antigravity_metadata,
    lookup_antigravity_title,
    lookup_claude_title,
    lookup_codex_metadata,
    lookup_kimi_title,
    lookup_qoder_title,
    lookup_qwen_code_title,
    lookup_workbuddy_metadata,
    lookup_zcode_title,
    parse_pbtxt_title,
    read_kimi_session_lock,
)
from collector.outbox import Outbox
from collector.redactor import Redactor

ROOT = Path(__file__).resolve().parents[1]


def _make_ag_summary_db(path, rows):
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE conversation_summaries ("
        "conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', "
        "preview TEXT NOT NULL DEFAULT '', agent_name TEXT NOT NULL DEFAULT '')"
    )
    con.executemany("INSERT INTO conversation_summaries VALUES(?,?,?,?)", rows)
    con.commit()
    con.close()


def _make_codex_state_db(path, rows):
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE threads ("
        "id TEXT PRIMARY KEY, source TEXT, originator TEXT, "
        "name TEXT, title TEXT, first_user_message TEXT)"
    )
    con.executemany("INSERT INTO threads VALUES(?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def _make_codex_catalog_db(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE local_thread_catalog ("
        "thread_id TEXT PRIMARY KEY, source_kind TEXT, thread_source TEXT, "
        "display_title TEXT, pending_observed_title TEXT)"
    )
    con.executemany("INSERT INTO local_thread_catalog VALUES(?,?,?,?,?)", rows)
    con.commit()
    con.close()


def test_parse_pbtxt_title_handles_utf8_comments_nesting_surrogates_and_redaction():
    assert parse_pbtxt_title('title:"主对话"  last_user_view_time:{seconds:123}') == "主对话"
    assert parse_pbtxt_title('title:"修复 \\"浅色玻璃\\" 透度"  other:1') == '修复 "浅色玻璃" 透度'
    # Ignores # comments and nested message blocks before top-level title
    pb = '# title:"注释假标题"\nnested { title: "嵌套假标题" }\ntitle: "顶层真标题"\n'
    assert parse_pbtxt_title(pb) == "顶层真标题"
    assert parse_pbtxt_title('nested { title: "仅嵌套" }') is None
    # Unpaired surrogate does not raise UnicodeEncodeError
    assert parse_pbtxt_title('title:"前缀\ud800后缀"') == "前缀后缀"
    assert parse_pbtxt_title('title:"Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"') is None
    assert parse_pbtxt_title('title:"/Users/alice/secret/repo"') is None
    assert parse_pbtxt_title("last_user_view_time:{seconds:123}") is None


def test_lookup_antigravity_title_privacy_symlinks_traversal_and_corruption(tmp_path):
    ag_dir = tmp_path / "antigravity"
    ann_dir = ag_dir / "annotations"
    ann_dir.mkdir(parents=True)
    (ann_dir / "conv-1.pbtxt").write_text('title:"主对话"  last_user_view_time:{seconds:1}\n', encoding="utf-8")
    (ann_dir / "conv-2.pbtxt").write_text("last_user_view_time:{seconds:2}\n", encoding="utf-8")
    (ann_dir / "conv-secret-ann.pbtxt").write_text(
        'title:"ghp_1234567890abcdef1234567890abcdef1234"\n', encoding="utf-8",
    )
    _make_ag_summary_db(ag_dir / "conversation_summaries.db", [
        ("conv-1", "旧摘要", "旧预览", ""),
        ("conv-2", "接口联调与权限核对", "自由文本预览", ""),
        ("conv-3", "", "不应外传的自由文本预览", ""),
        ("conv-4", "", "不应外传的自由文本预览", "research"),
        ("conv-5", "ghp_1234567890abcdef1234567890abcdef1234", "不应回退预览", "research"),
        ("conv-secret-ann", "安全摘要", "安全预览", ""),
    ])

    assert lookup_antigravity_title("conv-1", antigravity_dir=ag_dir) == "主对话"
    assert lookup_antigravity_title("conv-2", antigravity_dir=ag_dir) == "接口联调与权限核对"
    # Free-text preview must NEVER be exported as title
    assert lookup_antigravity_title("conv-3", antigravity_dir=ag_dir) is None
    assert lookup_antigravity_title("conv-4", antigravity_dir=ag_dir) == "research"
    # Explicit sensitive title must NOT fall back to other columns
    assert lookup_antigravity_title("conv-5", antigravity_dir=ag_dir) is None
    assert lookup_antigravity_title("conv-secret-ann", antigravity_dir=ag_dir) is None
    # Path traversal and dot IDs rejected
    for bad_id in (".", "..", "../etc/passwd", ".hidden", "a/b"):
        assert lookup_antigravity_title(bad_id, antigravity_dir=ag_dir) is None

    # Symlinked annotation or DB rejected
    outside = tmp_path / "outside.pbtxt"
    outside.write_text('title:"外部文件"\n', encoding="utf-8")
    (ann_dir / "conv-sym.pbtxt").symlink_to(outside)
    assert lookup_antigravity_title("conv-sym", antigravity_dir=ag_dir) is None

    sym_ag = tmp_path / "sym_ag"
    sym_ag.mkdir()
    (sym_ag / "conversation_summaries.db").symlink_to(ag_dir / "conversation_summaries.db")
    assert lookup_antigravity_title("conv-2", antigravity_dir=sym_ag) is None

    # Corrupted DB fails open cleanly
    bad_dir = tmp_path / "bad_ag"
    bad_dir.mkdir()
    (bad_dir / "conversation_summaries.db").write_bytes(b"not a sqlite file")
    assert lookup_antigravity_title("conv-1", antigravity_dir=bad_dir) is None


def test_antigravity_hook_enriches_existing_session_with_local_title(tmp_path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps({
        "workspaces": {str(tmp_path): {"project_id": "project-agent-monitor", "worktree_id": "wt-main"}},
    }), encoding="utf-8")
    redactor = Redactor.load(mapping)
    with Outbox(tmp_path / "outbox.sqlite") as outbox:
        ev1 = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "conv-live", "cwd": str(tmp_path)},
            redactor, outbox,
        )
        assert "run_title" not in ev1["payload"]

        ev2 = antigravity_hook.observe(
            {"hookEventName": "PostToolUse", "conversationId": "conv-live", "cwd": str(tmp_path)},
            redactor, outbox, title_lookup=lambda cid: "主对话" if cid == "conv-live" else None,
        )
        assert ev2["payload"]["run_title"] == "主对话"
        assert ev2["payload"]["run_id"] == ev1["payload"]["run_id"]

        ev3 = antigravity_hook.observe(
            {"hookEventName": "PostToolUse", "conversationId": "conv-live", "cwd": str(tmp_path), "title": "显式标题"},
            redactor, outbox, title_lookup=lambda _cid: "主对话",
        )
        assert ev3["payload"]["run_title"] == "显式标题"


def test_classify_codex_source_distinguishes_cli_desktop_and_ignores_guardian():
    assert classify_codex_source("vscode", "Codex Desktop", has_tui_marker=True) == "codex_cli"
    assert classify_codex_source("exec", "codex_exec") == "codex_cli"
    assert classify_codex_source("cli", "codex_cli_rs") == "codex_cli"
    assert classify_codex_source("vscode", "Codex Desktop") == "codex_desktop"
    assert classify_codex_source("vscode", "codex_bar_account") == "codex_desktop"
    assert classify_codex_source('{"subagent":{"other":"guardian"}}', "Codex Desktop") is None
    assert classify_codex_source('{"subagent":{"other":"guardian"}}', "Codex Desktop", has_tui_marker=True) is None
    assert classify_codex_source('{"subagent":{"thread_spawn":{"parent_thread_id":"p1"}}}', "codex_exec") == "codex_cli"
    assert classify_codex_source(None, None, source_kind="vscode", thread_source="user") == "codex_desktop"
    assert classify_codex_source(None, None, source_kind="chatgpt") is None


def test_lookup_codex_metadata_marker_guardian_symlinks_and_locked_db(tmp_path):
    codex_dir = tmp_path / "codex"
    tui_dir = codex_dir / "tui-thread-reference-capabilities"
    tui_dir.mkdir(parents=True)
    (tui_dir / "sess-cli-daemon").write_bytes(b"")

    _make_codex_state_db(codex_dir / "state_5.sqlite", [
        ("sess-desktop", "vscode", "codex_bar_account", "排查浅色玻璃透度", "普通首句不含标题前缀", "普通首句"),
        ("sess-exec", "exec", "codex_exec", None, "# 检查 git status 状态\n更多正文", "普通首句"),
        ("sess-guardian", '{"subagent":{"other":"guardian"}}', "Codex Desktop", "内部守护", "", ""),
    ])
    _make_codex_catalog_db(codex_dir / "sqlite" / "codex.db", [
        ("sess-cli-daemon", "vscode", "user", "检查当前仓库状态", "不应外传的未确认标题"),
        ("sess-guardian", "vscode", "user", "绝不能复活guardian", None),
        ("sess-catalog-only", "vscode", "user", "", "不应外传的未确认标题"),
    ])

    assert lookup_codex_metadata("sess-cli-daemon", codex_dir=codex_dir) == CodexLocalMetadata(
        source="codex_cli", curated_title=None, catalog_title="检查当前仓库状态", fallback_title=None,
    )
    assert lookup_codex_metadata("sess-desktop", codex_dir=codex_dir) == CodexLocalMetadata(
        source="codex_desktop", curated_title="排查浅色玻璃透度", catalog_title=None, fallback_title=None,
    )
    assert lookup_codex_metadata("sess-exec", codex_dir=codex_dir) == CodexLocalMetadata(
        source="codex_cli", curated_title=None, catalog_title=None, fallback_title="检查 git status 状态",
    )
    # Guardian must be explicitly ignored and NOT resurrected by codex.db
    assert lookup_codex_metadata("sess-guardian", codex_dir=codex_dir) == CodexLocalMetadata(ignored=True)
    # pending_observed_title must not be exported
    assert lookup_codex_metadata("sess-catalog-only", codex_dir=codex_dir) == CodexLocalMetadata(
        source="codex_desktop", curated_title=None, catalog_title=None, fallback_title=None,
    )
    # "." and traversal IDs must never match tui-thread-reference-capabilities directory
    for bad_id in (".", "..", "../escape", ".hidden"):
        assert lookup_codex_metadata(bad_id, codex_dir=codex_dir) == CodexLocalMetadata()

    # Symlinked state DB or sqlite directory rejected
    sym_codex = tmp_path / "sym_codex"
    sym_codex.mkdir()
    (sym_codex / "state_5.sqlite").symlink_to(codex_dir / "state_5.sqlite")
    (sym_codex / "sqlite").symlink_to(codex_dir / "sqlite")
    assert lookup_codex_metadata("sess-desktop", codex_dir=sym_codex) == CodexLocalMetadata()

    # Exclusive lock on SQLite fails open well within Hook budget
    with closing(sqlite3.connect(codex_dir / "state_5.sqlite")) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        t0 = time.monotonic()
        res = lookup_codex_metadata("sess-desktop", codex_dir=codex_dir)
        elapsed = time.monotonic() - t0
        assert elapsed < 0.6
        assert isinstance(res, CodexLocalMetadata)


def test_codex_hook_auto_detect_guardian_short_circuit_and_title_priority(tmp_path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps({
        "workspaces": {str(tmp_path): {"project_id": "project-agent-monitor", "worktree_id": "wt-main"}},
        "codex_sessions": {"sess-mapped": "codex_desktop"},
    }), encoding="utf-8")
    redactor = Redactor.load(mapping)
    lookups = []

    def fake_lookup(sid):
        lookups.append(sid)
        if sid == "sess-auto-cli":
            return CodexLocalMetadata(source="codex_cli", curated_title="真实 CLI 对话名", fallback_title="旧首句")
        if sid == "sess-mapped":
            return CodexLocalMetadata(source="codex_cli", curated_title="手工映射优先")
        if sid == "sess-prompt-vs-catalog":
            return CodexLocalMetadata(source="codex_cli", catalog_title="目录缓存标题", fallback_title="历史首句")
        if sid == "sess-guardian":
            return CodexLocalMetadata(ignored=True)
        return CodexLocalMetadata()

    with Outbox(tmp_path / "outbox.sqlite") as outbox:
        # Uncollected event must NOT trigger local_meta I/O
        assert codex_hook.observe(
            {"hook_event_name": "PreCompact", "session_id": "sess-auto-cli"},
            "codex", redactor, outbox, metadata_lookup=fake_lookup,
        ) is None
        assert lookups == []

        # Guardian ignored even if stdin carries source="vscode" / originator="Codex Desktop"
        assert codex_hook.observe(
            {
                "hook_event_name": "SessionStart",
                "session_id": "sess-guardian",
                "source": "vscode",
                "originator": "Codex Desktop",
                "cwd": str(tmp_path),
            },
            "codex", redactor, outbox, metadata_lookup=fake_lookup,
        ) is None

        ev = codex_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "sess-auto-cli", "cwd": str(tmp_path)},
            "codex", redactor, outbox, metadata_lookup=fake_lookup,
        )
        assert ev["payload"]["source"] == "codex_cli"
        assert ev["payload"]["run_title"] == "真实 CLI 对话名"

        sub = codex_hook.observe(
            {"hook_event_name": "SubagentStart", "session_id": "sess-auto-cli", "agent_id": "ag-1", "cwd": str(tmp_path)},
            "codex", redactor, outbox, metadata_lookup=fake_lookup,
        )
        assert sub["payload"]["parent_run_id"] == ev["payload"]["run_id"]
        assert "run_title" not in sub["payload"]

        mapped = codex_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "sess-mapped", "cwd": str(tmp_path)},
            "codex", redactor, outbox, metadata_lookup=fake_lookup,
        )
        assert mapped["payload"]["source"] == "codex_desktop"
        assert mapped["payload"]["run_title"] == "手工映射优先"

        # Explicit UserPromptSubmit title beats codex.db catalog_title when threads.name is absent
        prompt_ev = codex_hook.observe(
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "sess-prompt-vs-catalog",
                "cwd": str(tmp_path),
                "prompt": "任务：检查当前仓库状态\n不要修改文件",
            },
            "codex", redactor, outbox, metadata_lookup=fake_lookup,
        )
        assert prompt_ev["payload"]["run_title"] == "检查当前仓库状态"


def test_hook_cli_subprocess_isolated_enrichment_and_empty_env(tmp_path):
    db, cfg = tmp_path / "outbox.sqlite", tmp_path / "mapping.json"
    cfg.write_text(json.dumps({
        "workspaces": {str(tmp_path): {"project_id": "project-agent-monitor", "worktree_id": "wt-main"}},
    }), encoding="utf-8")

    ag_dir = tmp_path / "ag"
    (ag_dir / "annotations").mkdir(parents=True)
    (ag_dir / "annotations" / "cid-subproc.pbtxt").write_text('title:"子进程主对话"\n', encoding="utf-8")

    codex_dir = tmp_path / "codex"
    (codex_dir / "tui-thread-reference-capabilities").mkdir(parents=True)
    (codex_dir / "tui-thread-reference-capabilities" / "sid-subproc").write_bytes(b"")
    _make_codex_state_db(codex_dir / "state_5.sqlite", [
        ("sid-subproc", "vscode", "Codex Desktop", "子进程 Codex 对话", "", ""),
    ])

    env = {
        **os.environ,
        "AGENT_MONITOR_ANTIGRAVITY_DIR": str(ag_dir),
        "AGENT_MONITOR_CODEX_DIR": str(codex_dir),
        "AGENT_MONITOR_CODEX_SOURCE": "",  # Empty env must NOT bypass local auto-detection
    }
    hook = str(ROOT / "collector/hook_cli.py")
    p1 = subprocess.run(
        [sys.executable, "-IB", hook, "antigravity", str(db), str(cfg)],
        input=json.dumps({"hookEventName": "PostToolUse", "conversationId": "cid-subproc", "cwd": str(tmp_path)}),
        capture_output=True, text=True, timeout=2, env=env, check=True,
    )
    assert p1.stdout.strip() == "{}"
    p2 = subprocess.run(
        [sys.executable, "-IB", hook, "codex", str(db), str(cfg)],
        input=json.dumps({"hook_event_name": "SessionStart", "session_id": "sid-subproc", "cwd": str(tmp_path)}),
        capture_output=True, text=True, timeout=2, env=env, check=True,
    )
    assert p2.stdout.strip() == "{}"

    with Outbox(db) as outbox:
        batch, _ = outbox.peek_batch(10)
        assert len(batch) == 2
        assert batch[0]["payload"]["source"] == "antigravity"
        assert batch[0]["payload"]["run_title"] == "子进程主对话"
        assert batch[1]["payload"]["source"] == "codex_cli"
        assert batch[1]["payload"]["run_title"] == "子进程 Codex 对话"


def test_antigravity_three_surfaces_and_codex_home_env(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    cli_dir = fake_home / ".gemini/antigravity-cli"
    (cli_dir / "brain/conv-cli").mkdir(parents=True)
    con = sqlite3.connect(cli_dir / "conversation_summaries.db")
    con.execute(
        "CREATE TABLE conversation_summaries ("
        "conversation_id TEXT PRIMARY KEY, title TEXT, agent_name TEXT, "
        "parent_conversation_id TEXT, nesting_depth INTEGER, status TEXT, killed INTEGER)"
    )
    con.execute(
        "INSERT INTO conversation_summaries VALUES ('conv-cli', 'CLI 会话标题', 'worker', 'parent-1', 1, 'CASCADE_RUN_STATUS_RUNNING', 0)"
    )
    con.commit()
    con.close()

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.delenv("AGENT_MONITOR_ANTIGRAVITY_DIR", raising=False)
    meta = lookup_antigravity_metadata("conv-cli", artifact_dir=cli_dir / "brain/conv-cli")
    assert meta == AntigravityLocalMetadata(
        title="CLI 会话标题", agent_name="worker", parent_conversation_id="parent-1",
        nesting_depth=1, status="CASCADE_RUN_STATUS_RUNNING", killed=False,
    )
    assert lookup_antigravity_title("conv-cli") == "CLI 会话标题"

    # Codex respects $CODEX_HOME and ignores internal/review subagents.
    codex_home = tmp_path / "custom-codex"
    codex_home.mkdir()
    _make_codex_state_db(codex_home / "state_5.sqlite", [
        ("s-home", "cli", "codex_cli_rs", "自定义 CODEX_HOME 标题", "", ""),
        ("s-review", '{"subagent":"review"}', "codex_cli_rs", "内部审查", "", ""),
    ])
    monkeypatch.delenv("AGENT_MONITOR_CODEX_DIR", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    assert lookup_codex_metadata("s-home").curated_title == "自定义 CODEX_HOME 标题"
    assert lookup_codex_metadata("s-review").ignored is True


def test_claude_workbuddy_kimi_zcode_qwen_readonly_titles_and_kimi_lock(tmp_path):
    # 1) Claude Code: custom-title > ai-title > summary + sessions-index.json + symlink reject.
    cc_dir = tmp_path / "claude"
    cc_proj = cc_dir / "projects/-Users-demo"
    cc_proj.mkdir(parents=True)
    tx1 = cc_proj / "cc-1.jsonl"
    tx1.write_text(
        json.dumps({"type": "summary", "summary": "摘要"}) + "\n"
        + json.dumps({"type": "ai-title", "aiTitle": "AI 标题"}) + "\n"
        + json.dumps({"type": "custom-title", "customTitle": "手动重命名"}) + "\n",
        encoding="utf-8",
    )
    assert lookup_claude_title("cc-1", transcript_path=tx1, claude_dir=cc_dir) == "手动重命名"
    (cc_proj / "sessions-index.json").write_text(
        json.dumps({"version": 1, "entries": [{"sessionId": "cc-idx", "summary": "索引摘要"}]}), encoding="utf-8",
    )
    assert lookup_claude_title("cc-idx", claude_dir=cc_dir) == "索引摘要"
    outside = tmp_path / "leak.jsonl"
    outside.write_text(json.dumps({"type": "custom-title", "customTitle": "越界"}) + "\n", encoding="utf-8")
    sym_tx = cc_proj / "cc-sym.jsonl"
    sym_tx.symlink_to(outside)
    assert lookup_claude_title("cc-sym", transcript_path=sym_tx, claude_dir=cc_dir) is None

    # 2) WorkBuddy: workbuddy.db custom_title/title/cwd + JSONL ai-title fallback.
    wb_dir = tmp_path / "wb"
    (wb_dir / "projects/demo").mkdir(parents=True)
    con = sqlite3.connect(wb_dir / "workbuddy.db")
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, cwd TEXT, custom_title TEXT, title TEXT, status TEXT, transport TEXT, deleted_at INTEGER)")
    con.execute("INSERT INTO sessions VALUES ('wb-1', '/tmp/proj', '自定义 WB', '自动 WB', 'active', 'local', NULL)")
    con.execute("INSERT INTO sessions VALUES ('wb-2', '/tmp/proj2', NULL, NULL, 'active', 'local', NULL)")
    con.commit()
    con.close()
    (wb_dir / "projects/demo/wb-2.jsonl").write_text(json.dumps({"type": "ai-title", "aiTitle": "WB JSONL 标题"}) + "\n", encoding="utf-8")
    assert lookup_workbuddy_metadata("wb-1", workbuddy_dir=wb_dir) == WorkBuddyLocalMetadata(
        title="自定义 WB", cwd="/tmp/proj", status="active", transport="local",
    )
    assert lookup_workbuddy_metadata("wb-2", workbuddy_dir=wb_dir).title == "WB JSONL 标题"

    # 3) Kimi Code: state.json + wire.jsonl + active lock helper.
    km_dir = tmp_path / "kimi"
    sdir = km_dir / "sessions/wd_demo/session_1"
    (sdir / "agents/main").mkdir(parents=True)
    (sdir / "state.json").write_text(json.dumps({"id": "session_1", "title": "Kimi 状态标题"}), encoding="utf-8")
    (km_dir / "session_index.jsonl").write_text(json.dumps({"sessionId": "session_1", "sessionDir": str(sdir)}) + "\n", encoding="utf-8")
    assert lookup_kimi_title("session_1", kimi_dir=km_dir) == "Kimi 状态标题"

    sdir2 = km_dir / "sessions/wd_demo/session_2"
    wire2 = sdir2 / "agents/main/wire.jsonl"
    wire2.parent.mkdir(parents=True)
    wire2.write_text(json.dumps({"session_title": "Kimi Wire 标题"}) + "\n", encoding="utf-8")
    assert lookup_kimi_title("session_2", transcript_path=wire2, kimi_dir=km_dir) == "Kimi Wire 标题"

    locks_dir = km_dir / "locks/sessions"
    locks_dir.mkdir(parents=True)
    (locks_dir / "session_1.lock").write_text(json.dumps({"pid": os.getpid(), "hostname": "test-host"}), encoding="utf-8")
    assert read_kimi_session_lock("session_1", kimi_dir=km_dir)["pid"] == os.getpid()
    assert is_kimi_session_lock_alive("session_1", kimi_dir=km_dir, hostname="test-host") is True
    assert is_kimi_session_lock_alive("session_missing", kimi_dir=km_dir, hostname="test-host") is False
    (locks_dir / "session_dead.lock").write_text(json.dumps({"pid": 99999999, "hostname": "test-host"}), encoding="utf-8")
    assert is_kimi_session_lock_alive("session_dead", kimi_dir=km_dir, hostname="test-host") is False
    (locks_dir / "session_remote.lock").write_text(json.dumps({"pid": 99999999, "hostname": "other-host"}), encoding="utf-8")
    assert is_kimi_session_lock_alive("session_remote", kimi_dir=km_dir, hostname="test-host") is True

    # 4) ZCode: db.sqlite session table (custom / generated / skip default & deleted).
    zc_dir = tmp_path / "zcode"
    (zc_dir / "db").mkdir(parents=True)
    con = sqlite3.connect(zc_dir / "db/db.sqlite")
    con.execute("CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT, title_source TEXT, time_deleted INTEGER)")
    con.executemany("INSERT INTO session VALUES (?,?,?,?)", [
        ("z-1", "ZCode 生成标题", "generated", None),
        ("z-def", "New Session", "default", None),
        ("z-del", "已删除会话", "custom", 123456),
    ])
    con.commit()
    con.close()
    assert lookup_zcode_title("z-1", zcode_dir=zc_dir) == "ZCode 生成标题"
    assert lookup_zcode_title("z-def", zcode_dir=zc_dir) is None
    assert lookup_zcode_title("z-del", zcode_dir=zc_dir) is None

    # 5) Qwen Code: <sessionId>.title.json sidecar via transcript_path and scan.
    qw_dir = tmp_path / "qwen"
    chats = qw_dir / "projects/-Users-demo/chats"
    chats.mkdir(parents=True)
    (chats / "qw-1.jsonl").write_text("{}\n", encoding="utf-8")
    (chats / "qw-1.title.json").write_text(
        json.dumps({"version": 1, "displayName": "Qwen 会话标题", "source": "manual"}), encoding="utf-8",
    )
    assert lookup_qwen_code_title("qw-1", transcript_path=chats / "qw-1.jsonl", qwen_dir=qw_dir) == "Qwen 会话标题"
    assert lookup_qwen_code_title("qw-1", qwen_dir=qw_dir) == "Qwen 会话标题"

    # 6) Qoder & Qoder CN: JSONL custom-title, sidecar, sessions-index, and symlink rejection.
    qd_dir = tmp_path / "qoder"
    qd_proj = qd_dir / "projects/demo-app"
    qd_proj.mkdir(parents=True)
    qd_tx = qd_proj / "qd-1.jsonl"
    qd_tx.write_text(json.dumps({"type": "custom-title", "customTitle": "Qoder 主标题"}) + "\n", encoding="utf-8")
    (qd_proj / "qd-2.title.json").write_text(
        json.dumps({"version": 1, "displayName": "Qoder Sidecar 标题", "source": "auto"}), encoding="utf-8",
    )
    (qd_proj / "sessions-index.json").write_text(
        json.dumps({"entries": [{"sessionId": "qd-3", "summary": "Qoder 索引摘要"}]}), encoding="utf-8",
    )
    assert lookup_qoder_title("qd-1", transcript_path=qd_tx, qoder_dir=qd_dir) == "Qoder 主标题"
    assert lookup_qoder_title("qd-1", qoder_dir=qd_dir) == "Qoder 主标题"
    assert lookup_qoder_title("qd-2", qoder_dir=qd_dir) == "Qoder Sidecar 标题"
    assert lookup_qoder_title("qd-3", qoder_dir=qd_dir) == "Qoder 索引摘要"

    outside = tmp_path / "outside.jsonl"
    outside.write_text(json.dumps({"type": "custom-title", "customTitle": "禁止越界读取"}) + "\n", encoding="utf-8")
    sym = qd_proj / "qd-sym.jsonl"
    sym.symlink_to(outside)
    assert lookup_qoder_title("qd-sym", transcript_path=sym, qoder_dir=qd_dir) is None


def test_lookup_qoder_title_auto_detects_cn_directory(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    cn_proj = fake_home / ".qoder-cn/projects/cn-repo"
    cn_proj.mkdir(parents=True)
    cn_tx = cn_proj / "qd-cn-1.jsonl"
    cn_tx.write_text(json.dumps({"type": "ai-title", "aiTitle": "Qoder CN 国内版标题"}) + "\n", encoding="utf-8")
    for key in ("AGENT_MONITOR_QODER_DIR", "QODER_CONFIG_DIR", "QODERCN_CONFIG_DIR", "QODER_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    assert lookup_qoder_title("qd-cn-1", transcript_path=cn_tx) == "Qoder CN 国内版标题"
    assert lookup_qoder_title("qd-cn-1") == "Qoder CN 国内版标题"


def test_kimi_lock_uses_platform_process_probe(tmp_path, monkeypatch):
    lock = tmp_path / "locks" / "sessions" / "kimi-session.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text('{"pid": 1234, "hostname": "local"}', encoding="utf-8")
    calls = []

    def probe(pid):
        calls.append(pid)
        return True

    def unexpected_kill(*_args):
        raise AssertionError("Kimi lock lookup sent a process signal")

    monkeypatch.setattr("platform_adapters.process.is_pid_alive", probe)
    monkeypatch.setattr("os.kill", unexpected_kill)
    assert is_kimi_session_lock_alive("kimi-session", kimi_dir=tmp_path, hostname="local") is True
    assert calls == [1234]
