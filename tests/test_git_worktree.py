"""Tests for pure read-only Git linked worktree attribution in collector.redactor."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.adapters import antigravity_hook, codex_hook
from collector.adapters.launcher_adapter import LauncherAdapter
from collector.outbox import Outbox
from collector.redactor import ID, Redactor, resolve_git_worktree, safe_project_name
from shared.protocol import Reducer, validate_event


def _make_linked_worktree(tmp_path, *, repo_name="demo_web", wt_name="checkout_flow_review",
                          bare=False, relative=False):
    if bare:
        common = tmp_path / f"{repo_name}.git"
        main_repo = common
    else:
        main_repo = tmp_path / repo_name
        common = main_repo / ".git"
    common.mkdir(parents=True, exist_ok=True)
    (common / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    wt_root = tmp_path / "worktrees" / wt_name
    wt_root.mkdir(parents=True, exist_ok=True)
    gitdir = common / "worktrees" / wt_name
    gitdir.mkdir(parents=True, exist_ok=True)

    dot_git = wt_root / ".git"
    if relative:
        rel_gitdir = os.path.relpath(gitdir, wt_root)
        rel_back = os.path.relpath(dot_git, gitdir)
        dot_git.write_text(f"gitdir: {rel_gitdir}\n", encoding="utf-8")
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        (gitdir / "gitdir").write_text(f"{rel_back}\n", encoding="utf-8")
    else:
        dot_git.write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        (gitdir / "gitdir").write_text(f"{dot_git}\n", encoding="utf-8")
    return main_repo, wt_root, gitdir, common


@pytest.mark.parametrize("relative", [False, True])
def test_linked_worktree_unmapped_merges_to_main_project_name(tmp_path, relative):
    main_repo, wt_root, _, _ = _make_linked_worktree(tmp_path, relative=relative)
    nested = wt_root / "src" / "components"
    nested.mkdir(parents=True)

    redactor = Redactor()
    for cwd in (str(wt_root), str(wt_root) + "/", str(nested)):
        info = resolve_git_worktree(cwd)
        assert info is not None
        assert info.main_repo == str(main_repo.resolve())
        assert info.worktree_root == str(wt_root.resolve())
        assert info.worktree_id == "checkout_flow_review"
        assert info.default_project_name == "demo_web"
        assert redactor.workspace(cwd) == ("project-unmapped", "checkout_flow_review")
        assert redactor.project_name(cwd) == "demo_web"


def test_linked_worktree_inherits_mapped_main_repo_project_without_overwriting_wt_id(tmp_path):
    main_repo, wt_root, _, _ = _make_linked_worktree(tmp_path, repo_name="AgentMonitor", wt_name="fix_glass")
    redactor = Redactor({
        "workspaces": {
            str(main_repo): {
                "project_id": "project-agent-monitor",
                "worktree_id": "wt-main",
                "project_name": "代理监控",
            }
        }
    })
    assert redactor.workspace(str(wt_root)) == ("project-agent-monitor", "fix_glass")
    assert redactor.project_name(str(wt_root)) == "代理监控"

    alias_only = Redactor({
        "workspaces": {str(main_repo): {"project_id": "project-agent-monitor", "worktree_id": "wt-main"}},
        "aliases": {"project_names": {"project-agent-monitor": "别名项目"}},
    })
    assert alias_only.workspace(str(wt_root)) == ("project-agent-monitor", "fix_glass")
    assert alias_only.project_name(str(wt_root)) == "别名项目"


def test_partial_worktree_mapping_merges_consistently_for_root_and_subdir(tmp_path):
    main_repo, wt_root, _, _ = _make_linked_worktree(tmp_path, repo_name="demo_web", wt_name="wt_special")
    sub = wt_root / "app"
    sub.mkdir()

    # Full override on wt_root
    full = Redactor({
        "workspaces": {
            str(main_repo): {"project_id": "project-vip", "project_name": "主项目"},
            str(wt_root): {"project_id": "project-override", "worktree_id": "wt-custom", "project_name": "定制名"},
        }
    })
    for cwd in (str(wt_root), str(sub)):
        assert full.workspace(cwd) == ("project-override", "wt-custom")
        assert full.project_name(cwd) == "定制名"

    # Partial wt_root mapping (only worktree_id) still inherits main_repo project_id & project_name
    wt_only = Redactor({
        "workspaces": {
            str(main_repo): {"project_id": "project-vip", "project_name": "VIP 官网"},
            str(wt_root): {"worktree_id": "wt-custom"},
        }
    })
    for cwd in (str(wt_root), str(sub)):
        assert wt_only.workspace(cwd) == ("project-vip", "wt-custom")
        assert wt_only.project_name(cwd) == "VIP 官网"

    # Partial wt_root mapping (only project_id) still keeps detected worktree_id
    pid_only = Redactor({
        "workspaces": {
            str(main_repo): {"project_id": "project-vip", "project_name": "VIP 官网"},
            str(wt_root): {"project_id": "project-override"},
        }
    })
    for cwd in (str(wt_root), str(sub)):
        assert pid_only.workspace(cwd) == ("project-override", "wt_special")
        assert pid_only.project_name(cwd) == "VIP 官网"


def test_bare_repo_linked_worktree_and_invalid_bare_names_never_leak_parent(tmp_path):
    _, wt_root, _, _ = _make_linked_worktree(tmp_path, repo_name="demo_web", wt_name="feature-1", bare=True)
    redactor = Redactor()
    assert redactor.workspace(str(wt_root)) == ("project-unmapped", "feature-1")
    assert redactor.project_name(str(wt_root)) == "demo_web"

    # "..git" (stem=".") and "...git" (stem="..") must never fold to parent directory name.
    secret_parent = tmp_path / "PrivateClient"
    for bad_stem in (".", "..", "~secret"):
        _, bad_wt, _, _ = _make_linked_worktree(secret_parent / f"case_{len(bad_stem)}",
                                                repo_name=bad_stem, wt_name="wt1", bare=True)
        info = resolve_git_worktree(str(bad_wt))
        assert info is not None
        assert info.default_project_name is None
        assert redactor.project_name(str(bad_wt)) is None

    # Non-.git common_dir is rejected
    odd_common = tmp_path / "plain_bare"
    odd_common.mkdir()
    (odd_common / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    odd_gitdir = odd_common / "worktrees" / "wt_odd"
    odd_gitdir.mkdir(parents=True)
    odd_wt = tmp_path / "wt_odd_dir"
    odd_wt.mkdir()
    (odd_wt / ".git").write_text(f"gitdir: {odd_gitdir}\n", encoding="utf-8")
    (odd_gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    (odd_gitdir / "gitdir").write_text(f"{odd_wt / '.git'}\n", encoding="utf-8")
    assert resolve_git_worktree(str(odd_wt)) is None


@pytest.mark.parametrize("wt_name", [
    "中文工作树",
    "has space",
    ".hidden-wt",
    "a" * 100,
    "sk-12345678901234567890",
])
def test_non_id_or_sensitive_worktree_name_falls_back_to_hashed_alias(tmp_path, wt_name):
    _, wt_root, _, _ = _make_linked_worktree(tmp_path, repo_name="demo_web", wt_name=wt_name)
    redactor = Redactor()
    project_id, worktree_id = redactor.workspace(str(wt_root))
    assert project_id == "project-unmapped"
    assert worktree_id is not None and worktree_id.startswith("wt-") and ID.fullmatch(worktree_id)
    assert wt_name not in worktree_id
    assert redactor.project_name(str(wt_root)) == "demo_web"


def test_sensitive_explicit_or_main_repo_project_name_refuses_fallback(tmp_path):
    _, wt_sensitive_main, _, _ = _make_linked_worktree(
        tmp_path / "m", repo_name="sk-12345678901234567890", wt_name="clean_worktree",
    )
    assert Redactor().project_name(str(wt_sensitive_main)) is None

    main_repo, wt_root, _, _ = _make_linked_worktree(tmp_path / "e", repo_name="demo_web", wt_name="wt1")
    sub = wt_root / "src"
    sub.mkdir()
    secret = "sk-12345678901234567890"
    assert safe_project_name("/tmp/Repo", {"project_name": secret}) is None
    for cfg in (
        {"workspaces": {str(sub): {"project_name": secret}, str(main_repo): {"project_name": "安全名"}}},
        {"workspaces": {str(wt_root): {"project_name": secret}, str(main_repo): {"project_name": "安全名"}}},
        {"workspaces": {str(main_repo): {"project_name": secret}}},
        {"workspaces": {str(main_repo): {"project_id": "p1"}}, "aliases": {"project_names": {"p1": secret}}},
    ):
        assert Redactor(cfg).project_name(str(sub)) is None


def test_unmapped_sentinel_never_queries_alias_or_shadows_main_project_id(tmp_path):
    main_repo, wt_root, _, _ = _make_linked_worktree(tmp_path, repo_name="demo_web", wt_name="wt1")
    cfg = {
        "aliases": {"project_names": {"project-unmapped": "错误兜底名", "project-vip": "真实别名"}},
    }
    redactor = Redactor(cfg)
    assert redactor.project_name(str(wt_root), project_id="project-unmapped") == "demo_web"
    with Outbox(":memory:") as q:
        ag = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "c1", "cwd": str(wt_root)}, redactor, q
        )["payload"]
        cx = codex_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "s1", "cwd": str(wt_root)}, "codex_cli", redactor, q
        )["payload"]
        assert ag["project_name"] == "demo_web" and cx["project_name"] == "demo_web"

    mapped_main = Redactor({
        "workspaces": {str(main_repo): {"project_id": "project-vip"}},
        "aliases": {"project_names": {"project-unmapped": "错误兜底名", "project-vip": "真实别名"}},
    })
    assert mapped_main.project_name(str(wt_root), project_id="project-unmapped") == "真实别名"


def test_malformed_config_and_nul_keys_are_tolerated(tmp_path):
    _, wt_root, _, _ = _make_linked_worktree(tmp_path, repo_name="demo_web", wt_name="wt1")
    for cfg in (
        None,
        [],
        {"workspaces": None, "aliases": None, "codex_sessions": None},
        {"workspaces": [], "aliases": {"project_names": None}},
        {"workspaces": {str(wt_root): None, f"{wt_root}\x00bad": {"project_id": "p"}}},
        {"workspaces": {str(wt_root): {"project_id": None}}},
    ):
        r = Redactor(cfg)
        assert r.workspace(str(wt_root)) == ("project-unmapped", "wt1")
        assert r.project_name(str(wt_root)) == "demo_web"
    assert Redactor({"workspaces": {"/a\x00b": {"project_id": "p"}}}).workspace("/a\x00b") == ("project-unmapped", None)


def test_case_insensitive_apfs_paths_and_parent_symlink_support(tmp_path):
    real_base = tmp_path / "RealBase"
    real_base.mkdir()
    main_repo, wt_root, _, _ = _make_linked_worktree(real_base, repo_name="demo_web", wt_name="ReviewWT")

    # Parent symlink above worktree_root (like macOS /tmp -> /private/tmp) must still work
    sym_base = tmp_path / "SymBase"
    sym_base.symlink_to(real_base)
    via_sym = sym_base / "worktrees" / "ReviewWT"
    info = resolve_git_worktree(str(via_sym))
    assert info is not None and info.default_project_name == "demo_web" and info.worktree_id == "ReviewWT"

    # Case-variant path matching on case-insensitive FS (macOS APFS)
    alt_wt = str(wt_root).replace("ReviewWT", "reviewwt").replace("RealBase", "realbase")
    alt_main = str(main_repo).replace("demo_web", "demo_web").replace("RealBase", "realbase")
    if os.path.exists(alt_wt) and os.path.samefile(alt_wt, wt_root):
        info_alt = resolve_git_worktree(alt_wt)
        assert info_alt is not None and info_alt.default_project_name == "demo_web"
        r = Redactor({"workspaces": {alt_main: {"project_id": "project-vip", "project_name": "VIP 映射"}}})
        assert r.workspace(alt_wt) == ("project-vip", "ReviewWT")
        assert r.project_name(alt_wt) == "VIP 映射"


def test_rejects_regular_repo_submodules_forged_hardlink_and_boundaries(tmp_path, monkeypatch):
    # Regular repo
    repo = tmp_path / "NormalRepo"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "src"
    sub.mkdir()
    assert resolve_git_worktree(str(repo)) is None and resolve_git_worktree(str(sub)) is None

    # Git submodule inside regular repo & nested inside linked worktree
    mod_gitdir = repo / ".git" / "modules" / "submod"
    mod_gitdir.mkdir(parents=True)
    (mod_gitdir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    submod = repo / "submod"
    submod.mkdir()
    (submod / ".git").write_text(f"gitdir: {mod_gitdir}\n", encoding="utf-8")
    assert resolve_git_worktree(str(submod)) is None

    _, real_wt, gitdir, common = _make_linked_worktree(tmp_path, repo_name="demo_web", wt_name="real_wt")
    nested_submod = real_wt / "vendor" / "submod"
    nested_submod.mkdir(parents=True)
    (nested_submod / ".git").write_text(f"gitdir: {mod_gitdir}\n", encoding="utf-8")
    assert resolve_git_worktree(str(nested_submod)) is None

    # Forged .git file, hardlink hijack, and inside .git/worktrees/<wt>
    forged = tmp_path / "forged_dir"
    forged.mkdir()
    (forged / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    assert resolve_git_worktree(str(forged)) is None

    hardlinked = tmp_path / "hardlinked_dir"
    hardlinked.mkdir()
    os.link(real_wt / ".git", hardlinked / ".git")
    assert resolve_git_worktree(str(hardlinked)) is None
    assert resolve_git_worktree(str(gitdir)) is None

    # Search depth > 32 stops cleanly
    deep = real_wt
    for i in range(34):
        deep = deep / f"d{i}"
    deep.mkdir(parents=True)
    assert resolve_git_worktree(str(deep)) is None

    # $HOME truncation stops even when path case differs
    _, home_wt, _, _ = _make_linked_worktree(tmp_path / "HCase", repo_name="demo_web", wt_name="HomeWT")
    (home_wt / "sub").mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home_wt))
    assert resolve_git_worktree(str(home_wt)) is None
    assert resolve_git_worktree(str(home_wt / "sub")) is None
    alt_home = str(home_wt).replace("HomeWT", "homewt").replace("HCase", "hcase")
    if os.path.exists(alt_home) and os.path.samefile(alt_home, home_wt):
        assert resolve_git_worktree(alt_home) is None
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("no home"))))
    assert resolve_git_worktree(str(real_wt)) is not None

    # Empty HEAD rejected
    (common / "HEAD").write_text("   \n", encoding="utf-8")
    assert resolve_git_worktree(str(real_wt)) is None


def test_rejects_symlinks_fifo_oversized_nul_and_permission_error(tmp_path):
    _, real_wt, _, _ = _make_linked_worktree(tmp_path, repo_name="demo_web", wt_name="real_wt")
    (real_wt / "src").mkdir()

    # Symlink worktree dir & intermediate symlink subdir inside worktree
    link_wt = tmp_path / "link_wt"
    link_wt.symlink_to(real_wt)
    assert resolve_git_worktree(str(link_wt)) is None
    assert resolve_git_worktree(str(link_wt / "src")) is None

    sym_sub = real_wt / "sym_sub"
    sym_sub.symlink_to(real_wt / "src")
    (real_wt / "src" / "deep").mkdir()
    assert resolve_git_worktree(str(sym_sub)) is None
    assert resolve_git_worktree(str(sym_sub / "deep")) is None

    # Symlink .git, gitdir, commondir, back-pointer, worktrees dir, HEAD
    sym_dot_dir = tmp_path / "sym_dot_dir"
    sym_dot_dir.mkdir()
    (sym_dot_dir / ".git").symlink_to(real_wt / ".git")
    assert resolve_git_worktree(str(sym_dot_dir)) is None

    for idx, target_kind in enumerate(("commondir", "gitdir", "HEAD", "gitdir_dir", "worktrees_dir")):
        _, wt_i, g_i, c_i = _make_linked_worktree(tmp_path / f"sym_{idx}", repo_name="demo_web", wt_name=f"wt{idx}")
        if target_kind in ("commondir", "gitdir"):
            real_f = g_i / f"{target_kind}.real"
            (g_i / target_kind).rename(real_f)
            (g_i / target_kind).symlink_to(real_f)
        elif target_kind == "HEAD":
            real_f = c_i / "HEAD.real"
            (c_i / "HEAD").rename(real_f)
            (c_i / "HEAD").symlink_to(real_f)
        elif target_kind == "gitdir_dir":
            real_g = c_i / "worktrees" / f"wt{idx}_real"
            g_i.rename(real_g)
            g_i.symlink_to(real_g)
        else:
            real_w = c_i / "worktrees_real"
            (c_i / "worktrees").rename(real_w)
            (c_i / "worktrees").symlink_to(real_w)
        assert resolve_git_worktree(str(wt_i)) is None

    # FIFO, oversized, NUL byte, invalid UTF-8
    fifo_dir = tmp_path / "fifo_dir"
    fifo_dir.mkdir()
    os.mkfifo(fifo_dir / ".git")
    assert resolve_git_worktree(str(fifo_dir)) is None

    for name, raw in (("big", b"gitdir: " + b"a" * 5000 + b"\n"),
                      ("nul", b"gitdir: /tmp/x\x00y\n"),
                      ("bin", b"gitdir: \xff\xfe\n")):
        d = tmp_path / f"bad_{name}"
        d.mkdir()
        (d / ".git").write_bytes(raw)
        assert resolve_git_worktree(str(d)) is None

    # PermissionError on nested subdir must not climb past unreadable subdir into outer worktree
    if os.geteuid() != 0:
        locked = real_wt / "locked_sub"
        locked.mkdir()
        try:
            locked.chmod(0o000)
            assert resolve_git_worktree(str(locked)) is None
        finally:
            locked.chmod(0o700)

    for bad in (None, "", "relative/path", "//server/share", "https://example.org/a",
                r"C:\Users\example\repo", str(real_wt) + "/../real_wt", f"{real_wt}\x00x"):
        assert resolve_git_worktree(bad) is None


def test_launcher_adapter_and_real_git_worktree_add_smoke(tmp_path):
    git_bin = shutil.which("git")
    assert git_bin is not None
    main_repo = tmp_path / "demo_web"
    main_repo.mkdir()
    git_env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.invalid",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run([git_bin, "init", "-q", "-b", "main"], cwd=main_repo, env=git_env, check=True)
    (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "README.md"], cwd=main_repo, env=git_env, check=True)
    subprocess.run([git_bin, "commit", "-q", "-m", "init"], cwd=main_repo, env=git_env, check=True)

    wt_root = tmp_path / "antigravity_wt" / "checkout_flow_review"
    subprocess.run([git_bin, "worktree", "add", "-q", "-b", "review", str(wt_root)],
                   cwd=main_repo, env=git_env, check=True)

    info = resolve_git_worktree(str(wt_root))
    assert info is not None
    assert info.default_project_name == "demo_web"
    assert info.worktree_id == "checkout_flow_review"

    # LauncherAdapter uses main_repo project_name + detected worktree_id
    oil_runs = tmp_path / "oil_runs"
    ev_path = oil_runs / "20261205T100000-0123456789" / "events.jsonl"
    ev_path.parent.mkdir(parents=True)
    ev_path.write_text(json.dumps({"type": "thread.started", "thread_id": "t1"}) + "\n", encoding="utf-8")
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    now = "2026-12-05T10:00:00Z"
    base = dict(run_id="r1", project_id="raw-id", task_id="task1", parent_run_id="parent1",
                worktree=str(wt_root), dry_run=False, title="联调复核", task_title="任务一", reason=None)
    final = dict(base, started_at=now, finished_at=now, thread_id="t1", session_id="t1",
                 events_path=str(ev_path), exit_code=0, status="completed")
    (runs_dir / "r1.json").write_text(json.dumps(final), encoding="utf-8")
    (runs_dir / "launcher-events.jsonl").write_text(
        json.dumps({**base, "event_kind": "launcher.run_started", "observed_at": now}) + "\n"
        + json.dumps({**final, "event_kind": "launcher.run_finished", "observed_at": now}) + "\n",
        encoding="utf-8",
    )
    redactor = Redactor({
        "workspaces": {str(main_repo): {"project_id": "project-vip"}},
        "aliases": {"project_names": {"project-vip": "VIP 别名"}},
    })
    imported = LauncherAdapter(redactor, runs_dir, oil_runs).events("r1")
    assert imported
    assert imported[0]["payload"]["worktree_id"] == "checkout_flow_review"
    assert imported[0]["payload"]["project_name"] == "VIP 别名"


def test_hook_cli_end_to_end_merges_main_and_worktree_without_leaking_paths(tmp_path):
    main_repo, wt_root, _, _ = _make_linked_worktree(
        tmp_path, repo_name="demo_web", wt_name="checkout_flow_review",
    )
    db = tmp_path / "outbox.sqlite"
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    hook = ROOT / "collector/hook_cli.py"
    env = {**os.environ, "AGENT_MONITOR_CODEX_DIR": "", "AGENT_MONITOR_ANTIGRAVITY_DIR": ""}

    records = [
        ("antigravity", {
            "hookEventName": "PreInvocation", "conversationId": "conv-main",
            "cwd": str(main_repo), "title": "主仓任务",
        }),
        ("antigravity", {
            "hookEventName": "PreInvocation", "conversationId": "conv-wt",
            "cwd": str(wt_root), "title": "样例结账监控",
        }),
        ("codex_cli", {
            "hook_event_name": "SessionStart", "session_id": "codex-wt",
            "cwd": str(wt_root), "title": "Codex 复核",
        }),
    ]
    for source, rec in records:
        proc = subprocess.run(
            [sys.executable, "-IB", str(hook), source, str(db), str(mapping)],
            input=json.dumps(rec), capture_output=True, text=True, check=True, env=env,
        )
        assert proc.stdout.strip() == "{}"

    reducer = Reducer()
    with Outbox(db) as queue:
        events, more = queue.peek_batch(10)
        assert not more and len(events) == 3
        for event in events:
            validate_event(event)
            assert str(tmp_path) not in json.dumps(event)
            reducer.apply_event(event)

    snap = reducer.build_snapshot("2026-12-05T10:00:00Z")
    runs_by_title = {r["run_title"]: r for r in snap["runs"]}
    assert runs_by_title["主仓任务"]["project_name"] == "demo_web"
    assert runs_by_title["主仓任务"]["worktree_id"] is None
    assert runs_by_title["样例结账监控"]["project_name"] == "demo_web"
    assert runs_by_title["样例结账监控"]["worktree_id"] == "checkout_flow_review"
    assert runs_by_title["Codex 复核"]["project_name"] == "demo_web"
    assert runs_by_title["Codex 复核"]["worktree_id"] == "checkout_flow_review"
