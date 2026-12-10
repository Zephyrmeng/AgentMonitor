"""Verify the DSH observer ships and works outside an editable checkout."""

from importlib.metadata import version
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from zipfile import ZipFile

import pytest
from packaging.version import Version


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "collector/dsh_plugin/index.mjs"
PACKAGES = ("shared", "relay", "collector", "platform_adapters", "desktop_runtime", "desktop_ui")
BUILD_FILES = ("pyproject.toml", "README.md", "LICENSE")


def _stage_package_sources(root, destination):
    root = root.resolve()
    if (root / ".git").exists():
        tracked = subprocess.check_output(["git", "ls-files", "-z", "--", *BUILD_FILES, *PACKAGES], cwd=root)
        paths = (root / os.fsdecode(name) for name in tracked.split(b"\0") if name)
    else:
        # Source exports have no Git index. Include Python sources and declared package data.
        patterns = [*BUILD_FILES, *(f"{pkg}/**/*.py" for pkg in PACKAGES), "shared/protocol/schema.json",
                    "collector/dsh_plugin/*.mjs", *(f"collector/install_plan/*.{ext}" for ext in ("json", "md", "template"))]
        paths = (path for pattern in patterns for path in root.glob(pattern))
    for path in paths:
        relative = path.relative_to(root)
        if any(part.startswith((".", "__pycache__")) or part == "secrets" or ".sqlite" in part or part.endswith(".bak")
               for part in relative.parts):
            continue
        if path.is_file() and path.resolve() == path:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


@pytest.mark.parametrize("with_git", [True, False])
def test_stage_excludes_private_files(tmp_path, with_git):
    root, stage = tmp_path / "repo", tmp_path / "stage"
    sources = ["pyproject.toml", "collector/module.py", PLUGIN]
    private = [".env", "deploy/relay/secrets/token", "collector/.env.local", "collector/probe.sqlite",
               "collector/secrets/private.py", "collector/__pycache__/module.pyc", "collector/module.py.bak"]
    if with_git:
        private.append("collector/untracked.py")
    for name in sources + private:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"canary")
    if with_git:
        _run(["git", "init", "--quiet"], cwd=root)
        _run(["git", "add", "--", *sources], cwd=root)
    _stage_package_sources(root, stage)
    assert {path.relative_to(stage).as_posix() for path in stage.rglob("*") if path.is_file()} == set(sources)


def _run(args, *, cwd, env=None):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def _build_tools(tmp_path):
    backend_version = Version(version("setuptools")) if find_spec("setuptools") else Version("0")
    # Setuptools shipped its own bdist_wheel starting with 70.1.
    has_backend = backend_version >= Version("68.0") and (
        backend_version >= Version("70.1") or find_spec("wheel") is not None
    )
    if has_backend and find_spec("pip") is not None:
        return sys.executable, [sys.executable, "-m", "pip", "--isolated"]

    venv = tmp_path / "build-venv"
    _run([sys.executable, "-m", "venv", str(venv)], cwd=tmp_path)
    python = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
    pip = [python, "-m", "pip", "--isolated"]
    if has_backend:
        # A pip-less test venv can still supply its own build backend.
        return sys.executable, [*pip, "--python", sys.executable]
    _run([*pip, "install", "--no-cache-dir", "setuptools>=68.0"], cwd=tmp_path)
    return python, pip


def _build_wheel(pip, source, output, *, cwd):
    _run([*pip, "wheel", "--no-deps", "--no-build-isolation",
          "--no-index", "--no-cache-dir", "--wheel-dir", str(output), str(source)], cwd=cwd)
    wheel, = output.glob("*.whl")
    return wheel


def _verify_installed_observer(site, sandbox):
    home = sandbox / "fake_home"
    profile = home / ".dsh/profiles/web"
    profile.mkdir(parents=True)
    (profile / "cordis.yml").write_text("plugins: {}\n", encoding="utf-8")
    (profile / "package.json").write_text(
        '{"name":"@deepseek-ai/dsh-profile-web","version":"0.2.3","dsh":{"profile":"web"}}',
        encoding="utf-8",
    )
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": str(site)}
    _run([sys.executable, "-I", "-S", "-B", "-c", r"""
import os
from pathlib import Path
import sys

# Isolated mode ignores PYTHONPATH. Explicitly allow only the extracted wheel.
site = Path(os.environ["PYTHONPATH"]).resolve()
sys.path.insert(0, str(site))
import collector
from collector import outbox
from desktop_runtime import _agent_dsh_discovery as discovery
from desktop_runtime.agent_manager import AgentManager

# collector has no __init__.py, so verify its namespace and a real module.
assert [Path(path).resolve() for path in collector.__path__] == [site / "collector"]
assert Path(outbox.__file__).resolve().is_relative_to(site)
assert Path(discovery.__file__).resolve().is_relative_to(site)
assert Path.home().resolve() == (Path.cwd() / "fake_home").resolve()

data = Path.cwd() / "data"
staged_dir = discovery.stage_dsh_observer_plugin(data)
staged = staged_dir / "index.mjs"
original = (site / "collector/dsh_plugin/index.mjs").read_bytes()
assert staged.read_bytes() == original

manager = AgentManager(data, sys.executable, data / "runtime-state.json", env={"PATH": ""})
enabled = manager.enable("dsh")
assert (enabled["status"], enabled["dsh_mode"]) == ("connected_idle", "dsh_observer"), enabled
patch = Path.home() / ".dsh/profiles/web/cordis.patch.yml"
assert discovery.DSH_OBSERVER_ID in patch.read_text(encoding="utf-8")
assert manager.check("dsh")["status"] == "connected_idle"

staged.unlink()
drift = manager.check("dsh")
assert drift["status"] == "error" and drift["can_repair"] is True, drift
repaired = manager.repair("dsh")
assert (repaired["status"], repaired["dsh_mode"]) == ("connected_idle", "dsh_observer"), repaired
assert staged.read_bytes() == original
assert manager.check("dsh")["status"] == "connected_idle"
"""], cwd=sandbox, env=env)


def test_dsh_observer_in_direct_wheel_and_sdist(tmp_path):
    tmp_path = tmp_path.resolve()
    assert not tmp_path.is_relative_to(ROOT)
    source = tmp_path / "source"
    _stage_package_sources(ROOT, source)
    expected = (ROOT / PLUGIN).read_bytes()
    assert expected
    python, pip = _build_tools(tmp_path)
    direct = _build_wheel(pip, ".", tmp_path / "direct", cwd=source)
    dist = tmp_path / "sdist"
    dist.mkdir()
    _run([python, "-c", "from setuptools.build_meta import build_sdist; import sys; build_sdist(sys.argv[1])",
          str(dist)], cwd=source)
    sdist, = dist.glob("*.tar.gz")
    with tarfile.open(sdist, "r:gz") as archive:
        member, = (name for name in archive.getnames() if name.partition("/")[2] == PLUGIN)
        with archive.extractfile(member) as plugin:
            assert plugin.read() == expected
    rebuilt = _build_wheel(pip, sdist, tmp_path / "rebuilt", cwd=tmp_path)

    for wheel in (direct, rebuilt):
        sandbox = tmp_path / wheel.parent.name / "sandbox"
        site = sandbox / "site"
        with ZipFile(wheel) as archive:
            assert archive.read(PLUGIN) == expected
            archive.extractall(site)
        _verify_installed_observer(site, sandbox)
