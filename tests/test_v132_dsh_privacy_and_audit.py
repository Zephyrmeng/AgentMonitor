"""Regression coverage for DSH credential isolation, plugin display fields and durable audit."""
import base64
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from collector import usage_online_creds as creds
from collector.usage_online_probes import probe_kimi_online_quota, probe_zcode_online_quota
from desktop_runtime._quota_settings import QuotaSettings, configure_sender_telemetry
from collector.usage_dsh_probe import discover_deepseek_credentials, probe_deepseek_online_quota
from desktop_runtime.control_audit import ControlAuditLog


@pytest.mark.parametrize("yaml, expected", [
    ("providers:\n  unknown:\n    api_key: fixture-untrusted", None),
    ("unknown:\n  deepseek:\n    api_key: fixture-untrusted", None),
    ("deepseek:\n  unknown:\n    token: fixture-untrusted", None),
    ("'unknown':\n  deepseek_api_key: fixture-untrusted", None),
    ("api_key: fixture-root\nother:\n  endpoint: https://custom.example", {"custom_base_url": True}),
    ("deepseek:\n  token: fixture-root\n  base_url: http://api.deepseek.com", {"custom_base_url": True}),
])
def test_dsh_untrusted_yaml_makes_no_http_request(tmp_path, yaml, expected):
    file = tmp_path / ".credentials.yaml"
    file.write_text(yaml)
    file.chmod(0o600)
    assert discover_deepseek_credentials(dsh_dir=tmp_path, env={}) == expected
    assert probe_deepseek_online_quota(dsh_dir=tmp_path, env={}, http_get=pytest.fail) is None


def test_dsh_official_provider_owns_its_own_token(tmp_path):
    file = tmp_path / ".credentials.yaml"
    file.write_text("providers:\n  other:\n    token: fixture-untrusted\n  deepseek:\n"
                    "    api_key: 'fixture-official' # account\n    base_url: https://api.deepseek.com/v1\n")
    file.chmod(0o600)
    assert discover_deepseek_credentials(dsh_dir=tmp_path, env={}) == {
        "url": "https://api.deepseek.com/user/balance", "token": "fixture-official", "custom_base_url": False,
    }


def test_pending_audit_uses_only_structured_titles(tmp_path):
    log = ControlAuditLog(tmp_path)
    fields = dict(command_id="cmd-1", action_id="act-1", phone_id="phone-1", kind="reply",
                  scope="control", run_id="run-1", source="deepseek_harness")
    question = "Which private customer owns this internal project?"
    code = "const sensitiveFixtureValue = 17"
    title = "Review project changes " * 12
    for label in (question, title, title + "amc_fixture-secret", code):
        audit_id = log.append_pending(**fields, title=label, summary=question, detail=code)
        persisted = json.loads(log.path.read_text(encoding="utf-8").splitlines()[-1])
        assert persisted == {**fields, "phase": "pending", "audit_id": audit_id,
                             "recorded_at": persisted["recorded_at"], "title": persisted["title"]}
        assert persisted["title"] == "Question response"
    raw = log.path.read_text(encoding="utf-8")
    assert question not in raw and code not in raw and "amc_fixture" not in raw


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_dsh_plugin_screens_question_fields_before_truncation(tmp_path):
    from test_v12_dsh_m1 import _GateServer, _run_driver, _write_route

    tokens = ["amc_fixture-secret", "amv_fixture-secret", "eyJmaXh0dXJl.e30.c2ln",
              "hf_abcdefghijkl", "pypi-fixtureSecret123", "github_pat_fixtureSecret123",
              "Authorization: Basic Zml4dHVyZQ==", "Basic Zm9vOmJhcg==", "https://fixture:password@example.test"]
    header = base64.urlsafe_b64encode(b' {"alg":"fixture"}').rstrip(b"=").decode()
    tokens.extend([f"{header}.e30.c2ln", "Basic\ufeffZm9vOmJhcg==", "github_\x85pat_fixtureSecret123"])
    from desktop_runtime.control_gate import ApprovalGate
    from shared.protocol.control import utc_now_iso
    import time
    gate = ApprovalGate(tmp_path / "desktop", enabled=True)
    for i, token in enumerate(tokens):
        action = dict(action_id=f"action-{i}", run_id="run", source="deepseek_harness", action_kind="question",
                      title=token, summary=token, detail=token, options=[token, "Basic settings"],
                      created_at=utc_now_iso(), expires_at=utc_now_iso(time.time() + 60))
        assert gate.admit_and_register(action, has_online_client=True)["admitted"]
    for item in gate.project_state_for_device("control")["pending_actions"]:
        assert item["title"] == "Pending action" and item["options"] == ["Basic settings"]
        assert "detail" not in item and "summary" not in item
    for field in ("action_id", "run_id", "request_id"):
        with pytest.raises(ValueError, match="identifier"):
            gate.admit_and_register({**action, field: "github_pat_fixtureSecret123"}, has_online_client=True)
    question = "Private question text used as a fallback"
    scenario = """
const { ctx, listeners } = makeCtx();
mod.apply(ctx, { routePath });
const ask = listeners.get("user-questions/request")[0];
await ask({ sessionId: "s-test", callId: "q-1", title: "X".repeat(119) + secrets[0],
            question: secrets[1], options: [...secrets, "Basic settings"] }, trackedNext({}));
await ask({ sessionId: "s-test", callId: "q-2", question: privateQuestion }, trackedNext({}));
await flush();
out({unhandled});
"""
    def respond(path, doc, index):
        if path.endswith("/wait"):
            return 200, {"outcome": "decided", "kind": "reply", "answer_text": "ok"}
        return 200, {"admitted": True}

    server = _GateServer(respond)
    try:
        route = _write_route(tmp_path / "route.json", server.port, control_enabled=True)
        constants = f"const secrets = {json.dumps(tokens)}, privateQuestion = {json.dumps(question)};\n"
        result = _run_driver(tmp_path, constants + scenario, route, tmp_path / "missing")
        actions = [b["action"] for b in server.bodies("/ipc/v2/hook-gate/admit")]
    finally:
        server.close()
    assert result["unhandled"] == []
    assert len(actions) == 2 and all(action["title"] == "Question" for action in actions)
    assert actions[0]["options"] == ["Basic settings"] and "summary" not in actions[0]
    assert actions[1]["summary"] == question


@pytest.mark.parametrize("fallback", [False, True], ids=["tomllib", "section-parser"])
@pytest.mark.parametrize("provider,url", [
    ("acme", None), ("kimi", "https://gateway.example/v1"), ("moonshot", "http://api.moonshot.cn"),
    ("kimi-code", "https://api.kimi.ai.example/v1"), ("kimi", "https://api.kimi.com@gateway.example"),
    ("kimi", "https://gateway.example/api.kimi.ai"), ("kimi", ""), ("kimi", "https://["),
])
def test_kimi_rejected_provider_never_sends_its_key(tmp_path, monkeypatch, provider, url, fallback):
    if fallback:
        monkeypatch.setattr(creds, "tomllib", None)
    monkeypatch.setenv("QUOTA_FIXTURE_KEY", "fixture-private-key")
    config = '[providers."managed:kimi-code"]\nbase_url = "https://api.kimi.ai"\n'
    config += f'[providers.{provider}]\napi_key_env = "QUOTA_FIXTURE_KEY"\n'
    if url is not None:
        config += f'base_url = "{url}"\n'
    (tmp_path / "config.toml").write_text(config, encoding="utf-8")
    assert probe_kimi_online_quota(kimi_dir=tmp_path, http_get=pytest.fail) is None


@pytest.mark.parametrize("fallback", [False, True])
def test_kimi_provider_alias_and_region_stay_with_credential(tmp_path, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(creds, "tomllib", None)
    for key in ("AGENT_MONITOR_KIMI_DIR", "KIMI_CODE_HOME", "KIMI_CODE_API_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    first, second = tmp_path / ".kimi-code", tmp_path / ".kimi"
    first.mkdir()
    second.mkdir()
    (second / "region").write_text("international")
    (second / "config.toml").write_text('[providers.kimi]\nbase_url = "https://api.kimi.ai"\n')
    config = first / "config.toml"
    calls = []

    def capture(url, headers, *, timeout):
        calls.append((url, headers["Authorization"]))
        return 401, None

    for provider, base, expected in (
        ("kimi", "", "https://api.kimi.com/coding/v1/usages"),
        ("regional", 'base_url = "https://API.MOONSHOT.AI/v1"\n', "https://api.moonshot.ai/v1/users/me/balance"),
    ):
        config.write_text(f'[providers.{provider}]\n{base}api_key_env = "QUOTA_FIXTURE_KEY"\n'
                          '[models."test-model"]\ncapabilities = ["thinking", "image_in"]\n')
        monkeypatch.setenv("QUOTA_FIXTURE_KEY", "fixture-approved")
        assert creds.discover_kimi_credentials(env={}) is None
        probe_kimi_online_quota(http_get=capture)
        assert calls.pop() == (expected, "Bearer fixture-approved")


@pytest.mark.parametrize("setting", [
    {"base_url": "https://api.z.ai", "endpoint": "https://corporate.example"},
    {"baseUrl": "https://api.z.ai.example"}, {"apiBase": "http://open.bigmodel.cn"},
    {"provider": "glm", "model_provider": "internal"}, {"provider": "acme", "base_url": "https://api.z.ai"},
    {"profiles": [{"endpoint": "https://intranet.example"}]},
])
def test_zcode_any_custom_route_vetoes_separate_auth_file(tmp_path, monkeypatch, setting):
    for name in ("AGENT_MONITOR_ZCODE_DIR", "ZCODE_STORAGE_DIR", "ZAI_API_KEY", "ZHIPU_API_KEY", "BIGMODEL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".zcode"
    (root / "cli").mkdir(parents=True)
    (root / "cli/auth.json").write_text(json.dumps({"token": "fixture-company-key"}))
    (root / "config.json").write_text(json.dumps(setting))
    assert creds.discover_zcode_credentials() == {"is_byok": True}
    assert probe_zcode_online_quota(http_get=pytest.fail) is None


@pytest.mark.parametrize("override", ["DEEPSEEK_BASE_URL", "DEEPSEEK_API_BASE"])
def test_dsh_desktop_auto_dir_honors_env_and_hot_reload(tmp_path, monkeypatch, override):
    home = tmp_path / "home"
    dsh = home / ".dsh"
    dsh.mkdir(parents=True)
    file = dsh / ".credentials.yaml"
    file.write_text("deepseek:\n  api_key: fixture-file-key\n")
    file.chmod(0o600)
    calls = []

    def capture(url, headers, *, timeout):
        calls.append((url, headers["Authorization"]))
        return 200, {"balance_infos": [{"currency": "USD", "total_balance": "42"}]}

    for key in ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_BASE", "DSH_HOME", "AGENT_MONITOR_DSH_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(override, "https://company.example")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-env-key")
    sender = SimpleNamespace(telemetry=None)
    quota = QuotaSettings(online_quota_enabled=True, online_quota_sources=("deepseek_harness",))
    loop = configure_sender_telemetry(sender, tmp_path / "state", quota, home_dir=home)
    coord = loop.online_quota
    coord.http_get, coord.background = capture, False
    assert coord.dsh_dir == dsh and coord.poll_overlays(0) == {} and calls == []

    monkeypatch.delenv(override)
    file.unlink()
    assert coord.poll_overlays(10000)["deepseek_harness"]["credits_remaining"] == 42
    assert calls == [("https://api.deepseek.com/user/balance", "Bearer fixture-env-key")]
    assert configure_sender_telemetry(sender, tmp_path / "state", quota, home_dir=home, env={}) is loop
    assert coord.poll_overlays(20000) == {} and len(calls) == 1

    new_home = tmp_path / "new-dsh"
    new_home.mkdir()
    (new_home / "settings.yaml").write_text("base_url: https://corporate.example")
    new_loop = configure_sender_telemetry(sender, tmp_path / "state", quota, home_dir=home,
                                          env={"DSH_HOME": str(new_home), "DEEPSEEK_API_KEY": "fixture-new-key"})
    new_loop.online_quota.http_get, new_loop.online_quota.background = capture, False
    assert new_loop.online_quota.dsh_dir == new_home
    new_loop.online_quota.poll_overlays(30000)
    assert len(calls) == 1


@pytest.mark.parametrize("var", ["KIMI_CODE_API_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY"])
def test_kimi_custom_provider_cannot_reuse_default_env_slot(tmp_path, monkeypatch, var):
    for key in ("KIMI_CODE_API_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY", "AGENT_MONITOR_KIMI_DIR", "KIMI_CODE_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv(var, "fixture-company-key")
    folder = tmp_path / ".kimi-code"
    folder.mkdir()
    (folder / "config.toml").write_text(
        f'[providers.kimi]\nbase_url = "https://private.example"\napi_key_env = "{var}"\n')
    assert probe_kimi_online_quota(http_get=pytest.fail) is None


def test_zcode_unreadable_or_conflicting_routes_block_auth(tmp_path):
    (tmp_path / "auth.json").write_text(json.dumps({"token": "fixture-zcode", "baseUrl": "https://api.z.ai"}))
    config = tmp_path / "config.json"
    config.symlink_to(tmp_path / "missing")
    assert probe_zcode_online_quota(zcode_dir=tmp_path, http_get=pytest.fail) is None
    config.unlink()
    config.write_text(json.dumps({"endpoint": "https://open.bigmodel.cn"}))
    assert probe_zcode_online_quota(zcode_dir=tmp_path, http_get=pytest.fail) is None


def test_dsh_symlink_home_cannot_authorize_env_key(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()
    (actual / "settings.yaml").write_text("endpoint: https://internal.example")
    link = tmp_path / "link"
    link.symlink_to(actual, target_is_directory=True)
    assert probe_deepseek_online_quota(dsh_dir=link, env={"DEEPSEEK_API_KEY": "fixture-corp"},
                                       http_get=pytest.fail) is None


@pytest.mark.parametrize("fallback", [False, True])
def test_kimi_rejects_third_party_value_across_sources(tmp_path, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(creds, "tomllib", None)
    env = {"CUSTOM_QUOTA_KEY": "fixture-env-value"}
    (tmp_path / "config.toml").write_text(
        '[providers.other]\napi_key_env = "CUSTOM_QUOTA_KEY"\napi_key = "fixture-file-value"\n'
        '[providers.kimi]\napi_key = "fixture-env-value"\n')
    folder = tmp_path / "credentials"
    folder.mkdir()
    (folder / "kimi-code.json").write_text(json.dumps({"access_token": "fixture-file-value"}))
    for key in ("KIMI_CODE_API_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY"):
        for forbidden in ("fixture-env-value", "fixture-file-value"):
            assert creds.discover_kimi_credentials(
                tmp_path, env={**env, key: forbidden}, override_api_key=forbidden) is None
    (folder / "oauth.json").write_text(json.dumps({"access_token": "fixture-independent"}))
    assert creds.discover_kimi_credentials(tmp_path, env=env)["token"] == "fixture-independent"


@pytest.mark.parametrize("source", ["provider", "override", "oauth"])
def test_fallback_kimi_with_installer_hook_tables(tmp_path, monkeypatch, source):
    from desktop_runtime._agent_hooks_toml import format_kimi_hook_block

    hooks = format_kimi_hook_block({"event": "Stop", "command": 'helper --file "a b"', "timeout": 2})
    file_key = 'api_key = "fixture-provider"\n' if source == "provider" else ""
    (tmp_path / "config.toml").write_text(hooks + '[providers.kimi]\n' + file_key + hooks)
    (tmp_path / "credentials").mkdir()
    (tmp_path / "credentials/oauth.json").write_text('{"access_token":"fixture-oauth"}')
    monkeypatch.setattr(creds, "tomllib", None)
    key = "fixture-override" if source == "override" else None
    assert creds.discover_kimi_credentials(tmp_path, env={}, override_api_key=key)["token"] == f"fixture-{source}"


def test_fallback_kimi_skips_multiline_hook_strings(tmp_path, monkeypatch):
    (tmp_path / "config.toml").write_text(
        '[[hooks]]\nevent = "Stop"\ndetails."com\\u006dand" = """\nline1 \\""" still multiline\nline2\n"""\n'
        'details."" = "ok"\n[providers.kimi]\napi_key = "fixture-multiline-ok"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(creds, "tomllib", None)
    assert creds.discover_kimi_credentials(tmp_path, env={})["token"] == "fixture-multiline-ok"
    # Inline root providers table must fail closed so custom provider env keys are never sent to official endpoints.
    (tmp_path / "config.toml").write_text(
        'providers = { kimi = { base_url = "https://example.invalid/v1", api_key_env = "KIMI_API_KEY" } }\n',
        encoding="utf-8",
    )
    assert creds.discover_kimi_credentials(tmp_path, env={"KIMI_API_KEY": "fixture-inline-third-party"}) is None


@pytest.mark.parametrize("dsh_home_expr", [None, "$LINK_ROOT/dsh-link", "%LINK_ROOT%/dsh-link"])
def test_desktop_configure_sender_telemetry_preserves_dsh_symlink_rejection(tmp_path, dsh_home_expr):
    from types import SimpleNamespace
    from desktop_runtime._quota_settings import QuotaSettings, configure_sender_telemetry

    actual = tmp_path / "actual-dsh"
    actual.mkdir()
    (actual / ".credentials.yaml").write_text("api_key: fixture-file-key\n", encoding="utf-8")
    (actual / ".credentials.yaml").chmod(0o600)
    link = (tmp_path / "home" / ".dsh") if dsh_home_expr is None else (tmp_path / "dsh-link")
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(actual, target_is_directory=True)
    env = {"DEEPSEEK_API_KEY": "fixture-env-key", "LINK_ROOT": str(tmp_path)}
    if dsh_home_expr is not None:
        env["DSH_HOME"] = dsh_home_expr
    sender = SimpleNamespace(telemetry=None, _telemetry_lock=None)
    loop = configure_sender_telemetry(
        sender,
        data_dir=tmp_path / "data",
        quota=QuotaSettings(online_quota_enabled=True, online_quota_sources=("deepseek_harness",)),
        home_dir=tmp_path / "home",
        env=env,
    )
    assert loop.dsh_dir.is_symlink()
    assert probe_deepseek_online_quota(
        dsh_dir=loop.dsh_dir, env=loop.online_quota.dsh_env, http_get=pytest.fail,
    ) is None


@pytest.mark.parametrize("suffix", [".json", ".zip"])
def test_diagnostics_redactor_failure_never_writes_an_export(tmp_path, monkeypatch, suffix):
    from desktop_runtime import _diag_redactor
    from desktop_runtime.diagnostics import export_sanitized_bundle

    def broken(*args, **kwargs):
        raise ValueError("synthetic secret that must stay private")

    monkeypatch.setattr(_diag_redactor, "redact_diagnostic_structure", broken)
    destination = tmp_path / ("diagnostics" + suffix)
    with pytest.raises(RuntimeError, match="Diagnostic redaction failed") as error:
        export_sanitized_bundle(tmp_path, destination, {})
    assert "synthetic secret" not in str(error.value)
    assert not destination.exists()
