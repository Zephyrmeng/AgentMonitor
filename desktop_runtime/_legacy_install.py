"""Legacy sender inspection and consistent SQLite snapshots."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import sqlite3
import stat
import subprocess
from time import monotonic

from collector.sender import validate_endpoint
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.locks import ProcessLock
from ._agent_hooks import config_dir, digest, json_bytes, windows_powershell

SERVICE = "com.agentmonitor.collector"
FILES = ("mapping.json", "relay-endpoint", "relay-write.secret", "relay-viewer-remote.secret")
OUTBOX = "outbox.sqlite"


class MigrationConflict(RuntimeError):
    pass


def regular_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise MigrationConflict(f"Unsafe legacy file: {path.name}. Check for links and restore the original file.")
    return True


def read_file(path, limit=1024 * 1024):
    if not regular_file(path):
        return None
    with path.open("rb") as stream:
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise MigrationConflict(f"Legacy file is too large: {path.name}.")
    return body


def private_file(path, limit):
    if not regular_file(path):
        return None
    if os.name == "nt":
        from platform_adapters._windows import read_private_file
        raw = read_private_file(path, limit)
        if len(raw) > limit:
            raise MigrationConflict("A legacy credential file exceeds its size limit.")
        return raw
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink != 1 or info.st_size > limit):
            raise MigrationConflict("Legacy credentials and endpoint must use private regular files.")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise MigrationConflict("A legacy credential file exceeds its size limit.")
    return raw


def delivery_lock(data_dir):
    return ProcessLock(Path(data_dir) / "delivery.lock")


def sqlite_snapshot(source, destination):
    regular_file(source)
    for suffix in ("-wal", "-shm", "-journal"):
        regular_file(source.with_name(source.name + suffix))
    # SQLite's online backup includes committed WAL records without consuming the original queue.
    atomic_write(destination, b"")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as old:
        with closing(sqlite3.connect(destination)) as new:
            deadline = monotonic() + 15

            def check_time(status, remaining, total):
                if monotonic() > deadline:
                    raise MigrationConflict("The legacy SQLite queue remained busy during backup.")

            old.backup(new, pages=128, progress=check_time, sleep=0.025)
            if new.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise MigrationConflict("The legacy outbox failed SQLite integrity verification.")
            new.execute("PRAGMA journal_mode=DELETE")


class LegacyLaunchAgent:
    def __init__(self, path, root, run=subprocess.run):
        self.path, self.root, self.run = path, root, run
        self.domain = f"gui/{os.getuid()}" if hasattr(os, "getuid") else ""
        self.target = f"{self.domain}/{SERVICE}"

    def _launchctl(self, *args):
        return self.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=5)

    def _inspect(self):
        result = self._launchctl("print", self.target)
        if result.returncode == 0:
            return result.stdout
        if f'Could not find service "{SERVICE}"' in result.stderr:
            return None
        raise MigrationConflict("Cannot verify the legacy LaunchAgent. Check it in the current login session.")

    def verify(self):
        raw = read_file(self.path)
        if raw is None:
            if self._inspect() is not None:
                raise MigrationConflict("The legacy LaunchAgent is loaded without a verifiable plist.")
            return None, None, False, None
        ownership = read_file(self.root / "install-backup" / "manifest.json")
        try:
            service = plistlib.loads(raw)
            args = service["ProgramArguments"]
            env = service["EnvironmentVariables"]
            directory = service["WorkingDirectory"]
            install_id = args[args.index("--install-id") + 1]
            manifest = json.loads(ownership)
            from .pairing_uri import uuid4_string
            if (service["Label"] != SERVICE or not isinstance(args, list)
                    or not all(isinstance(arg, str) and "\n" not in arg for arg in args)
                    or not Path(args[0]).is_absolute() or not Path(directory).is_absolute()
                    or not uuid4_string(install_id) or args.count("--install-id") != 1
                    or args[args.index("-m") + 1] != "collector.sender"
                    or Path(args[args.index("--db") + 1]) != self.root / OUTBOX
                    or env["AGENT_MONITOR_INSTALL_ID"] != install_id
                    or Path(env["AGENT_MONITOR_WRITE_BEARER_FILE"]) != self.root / "relay-write.secret"
                    or manifest["install_id"] != install_id or manifest["program_arguments"] != args
                    or manifest["plist_sha256"] != hashlib.sha256(raw).hexdigest()
                    or manifest["service_ownership"] != {"domain": self.domain, "working_directory": directory,
                                                         "program": args[0], "plist_path": str(self.path)}):
                raise ValueError
            endpoint = args[args.index("--endpoint") + 1]
            validate_endpoint(endpoint)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, plistlib.InvalidFileException):
            raise MigrationConflict("The legacy LaunchAgent does not match its managed installation manifest.") from None
        loaded = self.verify_loaded(service)
        return raw, endpoint, loaded, ownership

    def verify_loaded(self, service):
        loaded = self._inspect()
        if loaded is None:
            return False
        lines = loaded.splitlines()
        args = service["ProgramArguments"]
        expected = {"path": str(self.path), "program": args[0], "working directory": service["WorkingDirectory"]}
        if lines[:1] != [f"{self.target} = {{"] or lines[-1:] != ["}"]:
            raise MigrationConflict("Launchctl did not return the expected legacy job.")
        for field, value in expected.items():
            prefix = f"\t{field} = "
            if [line[len(prefix):] for line in lines if line.startswith(prefix)] != [value]:
                raise MigrationConflict("A different job owns the legacy LaunchAgent label. Review it in launchctl.")
        marker = "\targuments = {"
        if lines.count(marker) != 1:
            raise MigrationConflict("Cannot verify the legacy LaunchAgent arguments.")
        start = lines.index(marker) + 1
        if lines[start:start + len(args) + 1] != ["\t\t" + arg for arg in args] + ["\t}"]:
            raise MigrationConflict("A different job owns the legacy LaunchAgent label. Review it in launchctl.")
        return True

    def detach(self, expected, was_loaded, ownership):
        raw, _, loaded, manifest = self.verify()
        if raw != expected or loaded != was_loaded or manifest != ownership:
            raise MigrationConflict("The legacy LaunchAgent changed after planning. Inspect it and retry.")
        if loaded:
            stopped = self._launchctl("bootout", self.target)
            if stopped.returncode or self._inspect() is not None:
                raise MigrationConflict("The legacy LaunchAgent could not be unloaded.")
        if read_file(self.path) != expected:
            raise MigrationConflict("The legacy LaunchAgent plist changed during migration.")
        # The verified original is already in the backup. Removing its login registration prevents relaunch.
        self.path.unlink()

    def validate_restore(self, raw):
        existing = read_file(self.path)
        if existing is not None and existing != raw:
            raise MigrationConflict("The LaunchAgent plist changed. Resolve the conflict before rollback.")
        return existing, self.verify_loaded(plistlib.loads(raw))

    def restore(self, raw, was_loaded):
        existing, loaded = self.validate_restore(raw)
        if existing is None:
            atomic_write(self.path, raw)
        if was_loaded and not loaded:
            result = self._launchctl("bootstrap", self.domain, str(self.path))
            if result.returncode or not self.verify_loaded(plistlib.loads(raw)):
                raise MigrationConflict("The legacy job could not be restored. Retry rollback after checking launchctl.")

    def assert_detached(self):
        if regular_file(self.path) or self._inspect() is not None:
            raise MigrationConflict("The legacy LaunchAgent has reappeared. Stop it before starting this profile.")


def assert_no_manual_sender(root, platform, run=subprocess.run, env=None):
    if platform == "win32":
        command = [windows_powershell(env), "-NoProfile", "-NonInteractive", "-Command",
                   "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
                   "Get-CimInstance Win32_Process | ForEach-Object { $_.CommandLine }"]
    else:
        command = ["/bin/ps", "-axww", "-o", "command="]
    result = run(command, capture_output=True, text=True, timeout=5, encoding="utf-8", errors="replace")
    if result.returncode or result.stderr.strip():
        raise MigrationConflict("Cannot verify that the legacy sender has stopped.")
    legacy_db = str(root / OUTBOX).casefold()
    for line in result.stdout.splitlines():
        commandline = line.casefold()
        if (re.search(r"collector\.sender|agent-monitor-sender", commandline)
                and (legacy_db in commandline or re.search(r"""--db[= ]+["']?outbox\.sqlite\b""", commandline))):
            raise MigrationConflict("A legacy sender is still running. Stop it and retry migration.")


def _is_legacy_hook_cmd(command, legacy_db):
    if not isinstance(command, str):
        return False
    folded = command.casefold()
    return "collector.hook_cli" in folded and (legacy_db in folded or "agentmonitor-p0" in folded)


def _strip_legacy_entries(agent, doc, legacy_db):
    changed = False
    if agent == "antigravity":
        if not isinstance(doc, dict):
            return False
        for group_name in list(doc):
            if group_name == "agent_monitor_desktop":
                continue
            group = doc.get(group_name)
            if not isinstance(group, dict):
                continue
            for ev, entries in list(group.items()):
                if not isinstance(entries, list):
                    continue
                kept = []
                for item in entries:
                    if isinstance(item, dict) and _is_legacy_hook_cmd(item.get("command"), legacy_db):
                        changed = True
                        continue
                    if isinstance(item, dict) and isinstance(item.get("hooks"), list):
                        sub = [h for h in item["hooks"]
                               if not (isinstance(h, dict) and _is_legacy_hook_cmd(h.get("command"), legacy_db))]
                        if len(sub) != len(item["hooks"]):
                            changed = True
                            if sub:
                                kept.append({**item, "hooks": sub})
                            continue
                    kept.append(item)
                group[ev] = kept
            if changed and all((k == "enabled" or v == []) for k, v in group.items()):
                doc.pop(group_name, None)
        return changed
    hooks = doc.get("hooks") if isinstance(doc, dict) else None
    if not isinstance(hooks, dict):
        return False
    for ev, groups in list(hooks.items()):
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for grp in groups:
            if not isinstance(grp, dict) or not isinstance(grp.get("hooks"), list):
                kept_groups.append(grp)
                continue
            sub = [h for h in grp["hooks"]
                   if not (isinstance(h, dict) and _is_legacy_hook_cmd(h.get("command"), legacy_db))]
            if len(sub) != len(grp["hooks"]):
                changed = True
                if sub:
                    kept_groups.append({**grp, "hooks": sub})
            else:
                kept_groups.append(grp)
        hooks[ev] = kept_groups
    return changed


def retire_legacy_hooks(home, env, legacy_dir, bundle):
    """Backup and remove legacy collector.hook_cli entries targeting the legacy outbox."""
    legacy_db = str(legacy_dir / OUTBOX).casefold()
    targets = {
        "claude": config_dir(home, env.get("CLAUDE_CONFIG_DIR"), ".claude", env) / "settings.json",
        "codex": config_dir(home, env.get("CODEX_HOME"), ".codex", env) / "hooks.json",
        "antigravity": (home / ".gemini" / "config").resolve() / "hooks.json",
    }
    retired = []
    for agent, path in targets.items():
        raw = read_file(path)
        if raw is None:
            continue
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not _strip_legacy_entries(agent, doc, legacy_db):
            continue
        backup_name = f"legacy-hook-{agent}.json"
        atomic_write(bundle / backup_name, raw)
        updated = json_bytes(doc)
        atomic_write(path, updated)
        retired.append({
            "agent": agent, "path": str(path), "backup": backup_name,
            "before_digest": digest(raw), "after_digest": digest(updated),
        })
    return retired


def validate_legacy_hook_restore(bundle, retired):
    for entry in retired or ():
        path = Path(entry["path"])
        backup = read_file(bundle / entry["backup"])
        if backup is None or digest(backup) != entry["before_digest"]:
            raise MigrationConflict("Legacy hook backup is missing or damaged.")
        current = read_file(path)
        if current is not None and digest(current) not in (entry["after_digest"], entry["before_digest"]):
            raise MigrationConflict(
                f"Legacy hook config ({path.name}) changed after migration. Disable desktop hooks or reconcile before rollback."
            )


def restore_legacy_hooks(bundle, retired):
    validate_legacy_hook_restore(bundle, retired)
    for entry in retired or ():
        path = Path(entry["path"])
        backup = read_file(bundle / entry["backup"])
        if digest(read_file(path)) != entry["before_digest"]:
            atomic_write(path, backup)


def pending_queue_count(path):
    if not regular_file(path):
        return 0
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "queue" not in tables:
            return 0
        return int(db.execute("SELECT count(*) FROM queue").fetchone()[0])
