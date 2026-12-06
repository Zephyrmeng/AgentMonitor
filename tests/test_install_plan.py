"""Exercise the deployment entry points with a private home and in-memory launchd."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import plistlib
import runpy
import stat
import subprocess
from threading import Event

import pytest

PLAN = Path(__file__).resolve().parents[1] / "collector/install_plan"
CONFIG = b'# private pre-existing settings\r\n[features]\r\nhooks = true\r\n'


class Launchctl:
    def __init__(self):
        self.calls = []
        self.output = None
        self.bootstrap_error = False

    def run(self, argv, **kwargs):
        assert argv[0] == "launchctl"
        self.calls.append(argv[1:])
        if argv[1] == "print":
            if self.output is None:
                label = argv[2].split("/")[-1]
                return subprocess.CompletedProcess(argv, 113, "", f'Could not find service "{label}" in domain')
            return subprocess.CompletedProcess(argv, 0, self.output, "")
        if argv[1] == "bootstrap":
            assert self.output is None and kwargs["check"]
            if self.bootstrap_error:
                raise subprocess.CalledProcessError(5, argv)
            path = Path(argv[3])
            job = plistlib.loads(path.read_bytes())
            args = job["ProgramArguments"]
            assert args[args.index("--install-id") + 1] == job["EnvironmentVariables"]["AGENT_MONITOR_INSTALL_ID"]
            self.output = "\n".join([
                f'{argv[2]}/{job["Label"]} = {{', f'\tpath = {path}', f'\tprogram = {args[0]}',
                '\targuments = {', *['\t\t' + arg for arg in args], '\t}',
                f'\tworking directory = {job["WorkingDirectory"]}', '}'])
        else:
            assert argv[1] == "bootout" and self.output and kwargs["check"]
            self.output = None
        return subprocess.CompletedProcess(argv, 0)

    def count(self, command):
        return sum(call[0] == command for call in self.calls)


class Deployment:
    def __init__(self, runtime, launch):
        self.runtime = runtime
        self.launch = launch
        self.paths = runtime["TARGETS"]
        self.config = runtime["CONFIG"]
        for path in [*self.paths.values(), self.config]:
            path.parent.mkdir(parents=True, exist_ok=True)
        runtime["STATE"].mkdir(parents=True)
        self.config.write_bytes(CONFIG)
        groups = [{"hooks": [{"type": "command", "command": cmd}]} for cmd in
                  ("sample-hook-a", "sample-hook-b", "Sample Hook C")]
        self.original = {
            "codex": json.dumps({"hooks": {"Stop": groups}}, indent=4).encode() + b"\r\n",
            "antigravity": b'{ "sample_hook_c": {"enabled": true} }\n',
        }
        for key, data in self.original.items():
            self.paths[key].write_bytes(data)

    def stage(self):
        self.runtime["stage"]()

    def install(self):
        self.runtime["deploy"](False)

    def rollback(self):
        self.runtime["deploy"](True)

    @property
    def manifest(self):
        return json.loads((self.runtime["BACKUP"] / "manifest.json").read_bytes())

    @property
    def steps(self):
        return [entry["step"] for entry in self.manifest["applied_steps"]]

    def bind_trust(self):
        self.runtime["record_trust"](self.manifest["codex_slots"][0], "sha256:" + "a" * 64)

    def add_trust(self):
        slot = self.manifest["codex_slots"][0]
        block = self.runtime["header"](slot) + b'\ntrusted_hash = "sha256:' + b"a" * 64 + b'"\n'
        self.config.write_bytes(CONFIG + block)
        return block


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "private home"))
    fake = Launchctl()
    monkeypatch.setattr(subprocess, "run", fake.run)
    runtime = runpy.run_path(str(PLAN / "deployment.py.template"))["stage"].__globals__
    return Deployment(runtime, fake)


def test_owned_bootout_and_byte_exact_rollback(site):
    site.stage()
    staged = site.manifest
    backup = site.runtime["BACKUP"]
    assert staged["schema_version"] == 1 and staged["install_id"]
    assert staged["checkout"] == str(PLAN.parents[1])
    assert site.steps == [] and staged["service_loaded"] is False
    assert staged["antigravity_group"] == "agent_monitor"
    assert f'{site.paths["codex"]}:stop:3:0' in staged["codex_slots"]
    for key, raw in site.original.items():
        assert staged["targets"][key]["before_sha256"] == hashlib.sha256(raw).hexdigest()
    for name in ("manifest.json", "deploy.lock"):
        assert stat.S_IMODE((backup / name).stat().st_mode) == 0o600

    site.install()
    assert site.steps == ["codex", "antigravity", "service", "bootstrap"]
    assert site.manifest["service_loaded"] and site.manifest["applied_steps"][-1]["service_ownership"]
    job = plistlib.loads(site.paths["service"].read_bytes())
    assert job["EnvironmentVariables"]["AGENT_MONITOR_INSTALL_ID"] == staged["install_id"]
    for key, path in site.paths.items():
        assert site.manifest["targets"][key]["expected_after_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    old = json.loads(site.original["codex"])["hooks"]["Stop"]
    assert json.loads(site.paths["codex"].read_bytes())["hooks"]["Stop"][:-1] == old
    groups = json.loads(site.paths["antigravity"].read_bytes())
    assert groups["sample_hook_c"] == {"enabled": True} and "PreToolUse" not in groups["agent_monitor"]

    site.add_trust()
    site.bind_trust()
    site.rollback()
    assert ["bootout", f'{site.runtime["DOMAIN"]}/{site.runtime["SERVICE"]}'] in site.launch.calls
    assert not site.paths["service"].exists() and site.config.read_bytes() == CONFIG
    assert all(site.paths[k].read_bytes() == v for k, v in site.original.items())
    assert site.steps == [] and site.manifest["status"] == "rolled_back" and not site.manifest["service_loaded"]
    site.rollback()
    assert site.launch.count("bootout") == 1
    assert stat.S_IMODE((backup / "manifest.json").stat().st_mode) == 0o600


@pytest.mark.parametrize("when", ["stage", "install"])
@pytest.mark.parametrize("collision", ["label", "plist"])
def test_refuse_occupied_service(site, when, collision):
    if when == "install":
        site.stage()
    if collision == "label":
        site.launch.output = "another job"
    else:
        site.paths["service"].write_bytes(b"third party")
    with pytest.raises(SystemExit, match="inspect manually"):
        getattr(site, when)()
    assert all(site.paths[k].read_bytes() == v for k, v in site.original.items())
    if collision == "plist":
        assert site.paths["service"].read_bytes() == b"third party"
    assert site.launch.count("bootstrap") == site.launch.count("bootout") == 0


@pytest.mark.parametrize("changed", ["plist", "program", "path", "working directory", "arguments", "unparseable"])
def test_foreign_service_never_removed(site, changed):
    site.stage()
    site.install()
    if changed == "plist":
        site.paths["service"].write_bytes(b"foreign plist")
    elif changed == "unparseable":
        site.launch.output = "{}"
    elif changed == "arguments":
        site.launch.output = site.launch.output.replace("\t\tcollector.sender", "\t\tforeign.sender")
    else:
        site.launch.output = site.launch.output.replace(f"\t{changed} = ", f"\t{changed} = /other")
    before = {k: p.read_bytes() for k, p in site.paths.items()}
    with pytest.raises(SystemExit, match="inspect manually"):
        site.rollback()
    assert site.launch.count("bootout") == 0 and site.steps[-1] == "bootstrap"
    assert {k: p.read_bytes() for k, p in site.paths.items()} == before


def test_partial_rollback_skips_unwritten_targets(site, monkeypatch):
    site.stage()
    writer = site.runtime["write_atomic"]

    def interrupt(path, data, **kw):
        if path == site.paths["antigravity"]:
            raise InterruptedError()
        writer(path, data, **kw)

    monkeypatch.setitem(site.runtime, "write_atomic", interrupt)
    with pytest.raises(InterruptedError):
        site.install()
    assert site.steps == ["codex"]
    block = site.add_trust()
    site.paths["antigravity"].write_bytes(b"externally updated")
    site.paths["service"].write_bytes(b"independently installed")
    site.launch.output = "foreign service"
    site.rollback()
    assert site.paths["codex"].read_bytes() == site.original["codex"]
    assert site.paths["antigravity"].read_bytes() == b"externally updated"
    assert site.paths["service"].read_bytes() == b"independently installed"
    assert site.config.read_bytes() == CONFIG + block and not site.steps
    assert site.launch.count("bootout") == 0


def test_failed_bootstrap_rolls_back_owned_files(site):
    site.stage()
    site.launch.bootstrap_error = True
    with pytest.raises(subprocess.CalledProcessError):
        site.install()
    assert site.steps == ["codex", "antigravity", "service"] and not site.manifest["service_loaded"]
    site.rollback()
    assert all(site.paths[k].read_bytes() == v for k, v in site.original.items())
    assert not site.paths["service"].exists() and site.launch.count("bootout") == 0


@pytest.mark.parametrize("step", ["codex", "service", "bootstrap"])
def test_crash_before_step_receipt(site, monkeypatch, step):
    site.stage()
    record = site.runtime["record_step"]

    def interrupt(m, key):
        if key == step:
            raise InterruptedError()
        record(m, key)

    with monkeypatch.context() as patch:
        patch.setitem(site.runtime, "record_step", interrupt)
        with pytest.raises(InterruptedError):
            site.install()
    assert site.manifest["pending"]["step"] == step and step not in site.steps
    site.rollback()
    assert all(site.paths[k].read_bytes() == v for k, v in site.original.items())
    assert not site.paths["service"].exists() and site.manifest["pending"] is None
    assert site.launch.count("bootout") == int(step == "bootstrap")


def test_stage_checks_semantic_trust_slot(site):
    slot = f'{site.paths["codex"]}:stop:3:0'
    site.config.write_bytes(CONFIG + f"[hooks.state.'{slot}']\n".encode())
    with pytest.raises(SystemExit, match="occupied"):
        site.stage()


def test_stage_to_install_new_trust_decision(site):
    site.stage()
    block = site.add_trust()
    with pytest.raises(SystemExit, match="External edit"):
        site.install()
    site.rollback()
    assert not site.steps and site.config.read_bytes() == CONFIG + block
    assert all(site.paths[k].read_bytes() == raw for k, raw in site.original.items())
    assert site.launch.count("bootstrap") == site.launch.count("bootout") == 0


@pytest.mark.parametrize("action", ["stage", "rollback"])
def test_launchctl_query_failure_is_not_absence(site, monkeypatch, action):
    if action == "rollback":
        site.stage()
        site.install()
    before = {k: p.read_bytes() for k, p in site.paths.items() if p.exists()}

    def denied(argv, **kwargs):
        assert argv[1] == "print"
        return subprocess.CompletedProcess(argv, 1, "", "Operation not permitted")

    monkeypatch.setattr(subprocess, "run", denied)
    with pytest.raises(SystemExit, match="Cannot determine"):
        getattr(site, action)()
    assert {k: p.read_bytes() for k, p in site.paths.items() if p.exists()} == before


@pytest.mark.parametrize("target", ["codex", "config", "antigravity", "service"])
def test_drift_after_temp_file_prepared(site, monkeypatch, target):
    site.stage()
    save = site.runtime["save"]
    path = site.config if target == "config" else site.paths[target]
    step = "codex" if target == "config" else target
    external = b"# written by another process"

    def edit(m):
        save(m)
        if (m["pending"] or {}).get("step") == step:
            path.write_bytes(external)

    monkeypatch.setitem(site.runtime, "save", edit)
    with pytest.raises(SystemExit, match="External edit"):
        site.install()
    assert path.read_bytes() == external
    assert site.steps == list(site.paths)[:list(site.paths).index(step)]
    assert site.launch.count("bootstrap") == 0
    site.rollback()
    assert path.read_bytes() == external


@pytest.mark.parametrize("change", ["codex", "antigravity", "trust format", "trust extra key"])
def test_rollback_drift_stops_before_bootout(site, change):
    site.stage()
    site.install()
    block = site.add_trust()
    site.bind_trust()
    if change in site.paths:
        p = site.paths[change]
        p.write_bytes(p.read_bytes() + b" ")
    elif change == "trust format":
        site.config.write_bytes(CONFIG + block.replace(b'"', b"'", 2))
    else:
        site.config.write_bytes(CONFIG + block + b"extra = true\n")
    before = [p.read_bytes() for p in [*site.paths.values(), site.config]]
    with pytest.raises(SystemExit, match="inspect manually"):
        site.rollback()
    assert [p.read_bytes() for p in [*site.paths.values(), site.config]] == before
    assert site.launch.count("bootout") == 0


def test_rollback_config_reread_at_replace(site, monkeypatch):
    site.stage()
    site.install()
    block = site.add_trust()
    site.bind_trust()
    new = CONFIG + block + b"[other]\nkeep = true\n"
    writer = site.runtime["write_atomic"]

    def edit(path, data, **kwargs):
        if path == site.config:
            site.config.write_bytes(new)
        writer(path, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setitem(site.runtime, "write_atomic", edit)
        with pytest.raises(SystemExit, match="External edit"):
            site.rollback()
    assert site.config.read_bytes() == new and site.steps == ["codex"]
    site.rollback()
    assert site.config.read_bytes() == new.replace(block, b"") and not site.steps
    assert site.launch.count("bootout") == 1


def test_rollback_rereads_hook_before_replace(site, monkeypatch):
    site.stage()
    site.install()
    writer = site.runtime["write_atomic"]

    def edit(path, data, **kwargs):
        if path == site.paths["antigravity"]:
            path.write_bytes(b"third-party edit after bootout")
        writer(path, data, **kwargs)

    monkeypatch.setitem(site.runtime, "write_atomic", edit)
    with pytest.raises(SystemExit, match="External edit"):
        site.rollback()
    assert site.launch.count("bootout") == 1 and site.steps == ["codex", "antigravity"]
    assert site.paths["antigravity"].read_bytes() == b"third-party edit after bootout"


@pytest.mark.parametrize("action", ["stage", "install", "rollback"])
def test_commands_share_exclusive_lock(site, monkeypatch, action):
    if action != "stage":
        site.stage()
    if action == "rollback":
        site.install()
    entered = Event()
    fcntl = site.runtime["fcntl"]
    flock = fcntl.flock

    def observe(fd, flags):
        assert flags == fcntl.LOCK_EX
        entered.set()
        return flock(fd, flags)

    with ThreadPoolExecutor(1) as pool:
        with site.runtime["locked"]():
            monkeypatch.setattr(fcntl, "flock", observe)
            future = pool.submit(getattr(site, action))
            assert entered.wait(3) and not future.done()
        future.result(timeout=3)


def test_plist_template_lint(tmp_path):
    trial = tmp_path / "plan.plist"
    trial.write_bytes((PLAN / "com.agentmonitor.collector.plist.template").read_bytes())
    subprocess.run(["plutil", "-lint", str(trial)], check=True)


@pytest.mark.parametrize("pending_bootstrap", [False, True], ids=["rollback", "pending-bootstrap"])
@pytest.mark.parametrize("change", ["missing", "different"])
def test_bootout_requires_running_install_id(site, monkeypatch, pending_bootstrap, change):
    site.stage()
    if pending_bootstrap:
        record = site.runtime["record_step"]

        def crash(m, step):
            if step == "bootstrap":
                raise InterruptedError()
            record(m, step)

        with monkeypatch.context() as patch:
            patch.setitem(site.runtime, "record_step", crash)
            with pytest.raises(InterruptedError):
                site.install()
        assert site.manifest["pending"] == {"step": "bootstrap"}
    else:
        site.install()
    install_id = site.manifest["install_id"]
    pair = f"\t\t--install-id\n\t\t{install_id}\n"
    assert site.launch.output.count(pair) == 1
    site.launch.output = site.launch.output.replace(pair, "" if change == "missing" else pair.replace(install_id, "foreign"))
    with pytest.raises(SystemExit, match="arguments"):
        site.rollback()
    assert site.launch.count("bootout") == 0
    assert site.paths["service"].exists() and site.launch.output


@pytest.mark.parametrize("binding", ["matching", "different", "unbound"])
def test_rollback_requires_exact_verified_trust_hash(site, capsys, binding):
    site.stage()
    site.install()
    slot = site.manifest["codex_slots"][0]
    assert site.manifest["verified_trust_hashes"] == {}
    block = site.add_trust()
    if binding != "unbound":
        site.bind_trust()
        assert site.manifest["verified_trust_hashes"] == {slot: "sha256:" + "a" * 64}
    if binding == "different":
        block = block.replace(b"a" * 64, b"b" * 64)
        site.config.write_bytes(CONFIG + block)
    before = site.config.stat()
    site.rollback()
    assert site.steps == []
    if binding == "matching":
        assert site.config.read_bytes() == CONFIG
    else:
        assert site.config.read_bytes() == CONFIG + block
        assert (before.st_ino, before.st_mtime_ns) == (site.config.stat().st_ino, site.config.stat().st_mtime_ns)
        assert site.manifest["manual_trust_review"] == [slot]
        output = capsys.readouterr().out
        assert slot in output and "/hooks" in output


def test_record_trust_rejects_wrong_expected_command_digest(site):
    site.stage()
    site.install()
    site.add_trust()
    slot = site.manifest["codex_slots"][0]
    with pytest.raises(SystemExit, match="mismatch"):
        site.runtime["record_trust"](slot, "sha256:" + "b" * 64)
    assert site.manifest["verified_trust_hashes"] == {}


def test_plist_exclusive_create_preserves_racing_file(site, monkeypatch):
    site.stage()
    path = site.paths["service"]
    original_open = os.open

    def race(target, flags, mode=0o777, **kwargs):
        if target == path:
            path.write_bytes(b"third party")
            assert flags == os.O_WRONLY | os.O_CREAT | os.O_EXCL and mode == 0o600
        return original_open(target, flags, mode, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", race)
        with pytest.raises(FileExistsError):
            site.install()
    assert site.steps == ["codex", "antigravity"] and site.manifest["pending"] is None
    site.rollback()
    assert path.read_bytes() == b"third party"
    assert site.launch.count("bootstrap") == site.launch.count("bootout") == 0


def test_unbound_slot_preserves_entire_config_including_matching_section(site):
    site.stage()
    site.install()
    site.add_trust()
    site.bind_trust()
    matched, unbound = site.manifest["codex_slots"][:2]
    original = (site.config.read_bytes() + site.runtime["header"](unbound)
                + b'\ntrusted_hash = "sha256:' + b'b' * 64 + b'"\n')
    site.config.write_bytes(original)
    site.rollback()
    assert site.config.read_bytes() == original
    assert site.manifest["manual_trust_review"] == [matched, unbound]
