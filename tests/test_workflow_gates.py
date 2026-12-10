import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
REQUIRED_JOBS = (
    "hygiene",
    "python-relay-linux",
    "python-collector-macos",
    "android",
    "windows-desktop",
    "macos-desktop-package",
)
RELAY_VERSIONS = ("3.10", "3.12")
RELEASE_BUILDS = ("build-android", "build-macos", "build-windows")


@pytest.fixture(scope="module")
def workflows():
    # BaseLoader keeps the Actions trigger key "on" as a string.
    return {
        name: yaml.load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        for name in ("ci", "release")
    }


def test_ci_triggers_required_dependencies_and_relay_matrix(workflows):
    ci = workflows["ci"]
    assert ci["on"] == {"push": {"branches": ["main", "feat/**"]}, "pull_request": "", "workflow_call": ""}
    assert ci["concurrency"] == {"group": "ci-${{ github.ref }}", "cancel-in-progress": "true"}
    assert "concurrency" not in workflows["release"]

    jobs = ci["jobs"]
    required = jobs["required"]
    assert required["needs"] == list(REQUIRED_JOBS)
    assert required["if"] == "${{ always() }}"
    assert "continue-on-error" not in required
    assert "continue-on-error" not in required["steps"][0]
    relay = jobs["python-relay-linux"]
    assert relay["strategy"] == {
        "fail-fast": "false",
        "matrix": {"python-version": list(RELAY_VERSIONS)},
    }
    for job in REQUIRED_JOBS:
        assert "continue-on-error" not in jobs[job]
        assert all("continue-on-error" not in step for step in jobs[job]["steps"])


def test_release_graph_permissions_and_secrets(workflows):
    release = workflows["release"]
    assert release["on"] == {"push": {"tags": ["v*"]}}
    assert release["permissions"] == workflows["ci"]["permissions"] == {"contents": "read"}

    jobs = release["jobs"]
    assert jobs["verify"] == {
        "name": "Verify Full CI Gate",
        "uses": "./.github/workflows/ci.yml",
        "permissions": {"contents": "read"},
    }
    assert {job for job in jobs if job.startswith("build-")} == set(RELEASE_BUILDS)
    for job in RELEASE_BUILDS:
        assert jobs[job]["needs"] == "verify"
    assert jobs["publish-release"]["needs"] == ["verify", *RELEASE_BUILDS]
    for job in (*RELEASE_BUILDS, "publish-release"):
        assert "if" not in jobs[job]
        assert "continue-on-error" not in jobs[job]

    for workflow in workflows.values():
        for job_id, job in workflow["jobs"].items():
            permissions = job.get("permissions", workflow["permissions"])
            expected = "write" if job_id == "publish-release" else "read"
            assert permissions == {"contents": expected}


def test_ci_and_release_artifacts_are_disjoint(workflows):
    uploads = {
        name: sorted(
            step["with"]["name"]
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])
            if step.get("uses", "").startswith("actions/upload-artifact@")
        )
        for name, workflow in workflows.items()
    }
    assert uploads["ci"] == ["agentmonitor-android-debug", "agentmonitor-macos-arm64", "agentmonitor-windows-x64"]
    assert uploads["release"] == ["release-android", "release-macos", "release-windows"]
    assert set(uploads["ci"]).isdisjoint(uploads["release"])


@pytest.fixture
def run_required(workflows):
    step = workflows["ci"]["jobs"]["required"]["steps"][0]
    assert step["shell"] == "python"
    assert step["env"]["NEEDS_JSON"] == "${{ toJSON(needs) }}"

    def run(needs):
        return subprocess.run(
            [sys.executable, "-c", step["run"]],
            env={**os.environ, "NEEDS_JSON": json.dumps(needs)},
            capture_output=True,
            text=True,
        )

    return run


@pytest.fixture
def successful_needs():
    return {job_id: {"result": "success"} for job_id in REQUIRED_JOBS}


@pytest.mark.parametrize("job", REQUIRED_JOBS)
@pytest.mark.parametrize("status", ["success", "failure", "skipped", "cancelled"])
def test_required_job_result(run_required, successful_needs, job, status):
    successful_needs[job]["result"] = status

    result = run_required(successful_needs)
    if status == "success":
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert f"'{job}': '{status}'" in result.stderr


@pytest.mark.parametrize("jobs", [(), REQUIRED_JOBS[:-1]], ids=["empty", "incomplete"])
def test_required_rejects_missing_jobs(run_required, jobs):
    result = run_required({job: {"result": "success"} for job in jobs})
    assert result.returncode != 0
    assert "Expected results for" in result.stderr


@pytest.mark.parametrize(
    ("versions", "error"),
    [
        pytest.param(("9.8.7",), None, id="single-correct-version"),
        pytest.param((), "found 0", id="missing-installer"),
        pytest.param(("9.8.7", "9.8.6"), "found 2", id="multiple-versions"),
        pytest.param(("9.8.6",), "Expected installer file AgentMonitor-9.8.7", id="wrong-version"),
    ],
)
@pytest.mark.parametrize(("workflow", "job"), [("ci", "windows-desktop"), ("release", "build-windows")])
def test_windows_installer_selection(workflows, tmp_path, versions, error, workflow, job):
    step = next(
        step
        for step in workflows[workflow]["jobs"][job]["steps"]
        if step.get("name") == "Smoke test isolated onedir and installer upgrade without Python on PATH"
    )
    assert step["shell"] == "python"
    packaging = tmp_path / "packaging"
    packaging.mkdir()
    (packaging / "build_common.py").write_text('VERSION = "9.8.7"\n', encoding="utf-8")
    (packaging / "smoke_package.py").write_text(
        "import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8"
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    for version in versions:
        (dist / f"AgentMonitor-{version}-windows-x64-setup.exe").touch()

    result = subprocess.run(
        [sys.executable, "-c", step["run"]], cwd=tmp_path, capture_output=True, text=True
    )
    if error:
        assert result.returncode != 0
        assert error in result.stderr
        assert result.stdout == ""
    else:
        assert result.returncode == 0, result.stderr
        onedir = ["windows", str(Path("dist/AgentMonitor"))]
        installer = str(Path("dist/AgentMonitor-9.8.7-windows-x64-setup.exe"))
        assert [json.loads(line) for line in result.stdout.splitlines()] == [
            onedir,
            [*onedir, "--installer", installer],
        ]


def test_release_has_no_first_match_installer_lookup():
    assert "select-object -first 1" not in (WORKFLOWS / "release.yml").read_text(encoding="utf-8").lower()
