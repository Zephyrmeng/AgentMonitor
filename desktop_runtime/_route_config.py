"""Private 0600 `route.json` manager, proxy-free loopback HTTP client, and private backups."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import stat
import urllib.error
import urllib.request

from platform_adapters.atomic_fs import atomic_write

ROUTE_FILENAME = "route.json"
DEFAULT_CAPABILITIES = ("observe_v1", "hooks_raw_v1", "doctor_v1", "control_v2")
_MAX_ROUTE_BYTES = 16384
_MAX_PRIVATE_BACKUPS_PER_AGENT = 10
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def route_config_path(data_dir: Path | str) -> Path:
    return Path(data_dir).resolve() / ROUTE_FILENAME


def write_route_config(
    data_dir: Path | str,
    *,
    ipc_port: int,
    ipc_bearer: str,
    state_path: Path | str,
    version: str,
    launch_id: str = "",
    pid: int | None = None,
    control_enabled: bool = False,
    protocol_capabilities: tuple[str, ...] = DEFAULT_CAPABILITIES,
) -> Path:
    """Atomically write private 0600 `route.json` decoupling hook commands from ephemeral ports."""
    root = Path(data_dir).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = root / ROUTE_FILENAME
    payload = {
        "schema_version": 1,
        "ipc_port": int(ipc_port),
        "ipc_bearer": str(ipc_bearer),
        "state_path": str(Path(state_path).resolve()),
        "data_dir": str(root),
        "pid": os.getpid() if pid is None else int(pid),
        "launch_id": str(launch_id),
        "control_enabled": bool(control_enabled),
        "version": str(version),
        "protocol_capabilities": list(protocol_capabilities),
    }
    raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    atomic_write(target, raw)
    if os.name == "posix":
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    return target


def clear_route_ipc_credentials(data_dir: Path | str, *, state_path: Path | str, version: str) -> None:
    """Zero out ephemeral port/bearer on shutdown while preserving route.json path metadata."""
    target = route_config_path(data_dir)
    if not target.exists():
        return
    try:
        write_route_config(
            data_dir,
            ipc_port=0,
            ipc_bearer="",
            state_path=state_path,
            version=version,
            launch_id="",
            pid=0,
            control_enabled=False,
        )
    except OSError:
        pass


def read_route_config(route_path: Path | str) -> dict | None:
    """Safely read a private regular non-symlink `route.json` on a single O_NOFOLLOW fd."""
    path = Path(route_path)
    posix_uid = os.name == "posix" and hasattr(os, "getuid")
    try:
        lst = os.lstat(path)
        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= _MAX_ROUTE_BYTES):
            return None
        if posix_uid and (st.st_uid != os.getuid() or (st.st_mode & 0o077) != 0):
            return None
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_ROUTE_BYTES + 1)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > _MAX_ROUTE_BYTES:
        return None
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def loopback_http_request(
    port: int,
    method: str,
    path: str,
    bearer: str,
    body: bytes | None = None,
    *,
    timeout: float = 0.8,
) -> tuple[int, bytes]:
    """Execute a 127.0.0.1 HTTP request strictly bypassing all system/env HTTP proxies."""
    if type(port) is not int or not (1 <= port <= 65535) or not bearer:
        return 0, b""
    url = f"http://127.0.0.1:{port}{path}"
    headers = {
        "Host": f"127.0.0.1:{port}",
        "Authorization": f"Bearer {bearer}",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(256 * 1024)
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read(64 * 1024)
        except Exception:
            err_body = b""
        return int(exc.code), err_body
    except Exception:
        return 0, b""


def mirror_private_backup(data_dir: Path | str, agent: str, target_path: Path, raw_bytes: bytes | None) -> Path | None:
    """Archive a 0600 backup inside AgentMonitor's private `$DATA_DIR/backups/<agent>/` folder."""
    if raw_bytes is None:
        return None
    safe_agent = re.sub(r"[^A-Za-z0-9_.-]", "_", agent or "unknown")[:40]
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", target_path.name or "config")[:64]
    backup_dir = Path(data_dir).resolve() / "backups" / safe_agent
    try:
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        dest = backup_dir / f"{safe_name}.{stamp}.bak"
        atomic_write(dest, raw_bytes)
        if os.name == "posix":
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass
        existing = sorted(backup_dir.glob(f"{safe_name}.*.bak"))
        for stale in existing[:-_MAX_PRIVATE_BACKUPS_PER_AGENT]:
            stale.unlink(missing_ok=True)
        return dest
    except OSError:
        return None


def build_route_hook_command(
    helper_args: list[str],
    route_file: Path,
    source: str,
    platform: str,
    *,
    windows_powershell_fn,
    env: dict[str, str] | None = None,
) -> str:
    """Build a fail-open `--route <route.json>` hook command across POSIX and Windows 3 shells."""
    full_args = [*helper_args, "--source", source, "--route", str(route_file)]
    if platform != "win32":
        q_route = shlex.quote(str(route_file))
        return f"[ -f {q_route} ] && {shlex.join(full_args)} 2>/dev/null || printf '{{}}\\n'"

    def ps_quote(val: str) -> str:
        return "'" + re.sub(r"['‘’‚‛]", lambda m: m[0] * 2, val) + "'"

    ps = windows_powershell_fn(env)
    script = (
        "$ProgressPreference='SilentlyContinue'; $ErrorActionPreference='Stop'; "
        f"if (-not (Test-Path -LiteralPath {ps_quote(str(route_file))})) {{ Write-Output '{{}}'; exit 0 }}; "
        "try { [Console]::InputEncoding=[Text.UTF8Encoding]::new($false); "
        "$OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$b=New-Object 'char[]' 1048577; $n=[Console]::In.ReadBlock($b,0,$b.Length); "
        "if ($n -eq $b.Length) { Write-Output '{}'; exit 0 }; "
        f"[string]::new($b,0,$n) | & {' '.join(map(ps_quote, full_args))} 2>$null; "
        "if ($LASTEXITCODE -ne 0) { Write-Output '{}' } } catch { Write-Output '{}' }"
    )
    import base64
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f'"{ps}" -NoProfile -NonInteractive -InputFormat Text -OutputFormat Text -EncodedCommand {encoded}'
