#!/usr/bin/env python3
"""Generic hygiene & anti-leakage gate for public repository exports, pre-push, and CI.

Never store real private domains, device serials, or personal repo names in this public script.
For local maintainer pre-push checks, pass an external untracked file via --blocklist-file.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_WRAPPER_SHA256 = "621008afc4f5d59357fcf06ffa644dd5aade5e091bdc363742710445f73cdaf8"
EXPECTED_MANIFEST_PERMISSIONS = {
    "android.permission.INTERNET",
    "android.permission.ACCESS_NETWORK_STATE",
    "android.permission.POST_NOTIFICATIONS",
    "android.permission.POST_PROMOTED_NOTIFICATIONS",
    "android.permission.FOREGROUND_SERVICE",
    "android.permission.FOREGROUND_SERVICE_DATA_SYNC",
    "android.permission.CAMERA",
}
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"

FORBIDDEN_DIR_PREFIXES = (
    "docs/reviews/",
    "docs/references/",
    "evidence/",
    "prototypes/",
    "fixtures/real_samples/",
    "deploy/relay/secrets/",
    ".agent-monitor/",
    ".worktrees/",
)
FORBIDDEN_SUFFIXES = (
    ".secret", ".jks", ".keystore", ".p12", ".sqlite", ".sqlite-shm", ".sqlite-wal", ".sqlite.lock", ".db",
)
FORBIDDEN_BASENAMES = (".env", "keystore.properties", "local.properties", ".DS_Store")

# Generic leak patterns (tests/ intentionally uses synthetic test vectors for redaction assertions).
USER_HOME_RE = re.compile(r"(?:/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|file:///)")
SECRET_RE = re.compile(
    r"(?:-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----|"
    r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b|"
    r"\bAKIA[0-9A-Z]{16}\b|"
    r"\bam[cv](?:_|1-)[A-Za-z0-9_-]{24,}\b)",
    re.I,
)
SAFE_PNG_CHUNKS = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"sBIT", b"sRGB", b"gAMA", b"pHYs", b"tRNS", b"cHRM"}
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)")
MAX_KT_LINES = 500


def _iter_files(root: Path) -> list[Path]:
    if (root / ".git").exists():
        out = subprocess.check_output(["git", "ls-files"], cwd=root, text=True)
        return [root / line for line in out.splitlines() if line and (root / line).is_file()]
    files: list[Path] = []
    skip_dirs = {".git", ".venv", ".tools", ".pytest_cache", "__pycache__", ".gradle", "build", ".idea"}
    for path in sorted(root.rglob("*")):
        if any(part in skip_dirs for part in path.relative_to(root).parts):
            continue
        if path.is_file():
            files.append(path)
    return files


def _is_text(data: bytes) -> bool:
    return b"\x00" not in data[:8192]


def check_repo(
    root: Path, *, blocklist_file: Path | None = None, git_range: str | None = None,
    allowed_emails: set[str] | None = None,
) -> list[str]:
    errors: list[str] = []
    extra_terms: list[str] = []
    if blocklist_file is not None:
        extra_terms = [
            line.strip()
            for line in blocklist_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    files = _iter_files(root)
    rel_set = {p.relative_to(root).as_posix() for p in files}

    for path in files:
        rel = path.relative_to(root).as_posix()
        if rel.startswith(FORBIDDEN_DIR_PREFIXES):
            errors.append(f"FORBIDDEN_PATH {rel}")
        if path.name in FORBIDDEN_BASENAMES or any(rel.endswith(suf) for suf in FORBIDDEN_SUFFIXES):
            errors.append(f"FORBIDDEN_FILE {rel}")

        raw = path.read_bytes()
        if rel.endswith(".png"):
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                errors.append(f"INVALID_PNG_HEADER {rel}")
            else:
                pos = 8
                saw_iend = False
                while pos + 12 <= len(raw):
                    length = int.from_bytes(raw[pos:pos + 4], "big")
                    chunk_type = raw[pos + 4:pos + 8]
                    if chunk_type not in SAFE_PNG_CHUNKS:
                        errors.append(f"UNSAFE_PNG_CHUNK {rel}:{chunk_type.decode('ascii', 'replace')}")
                    pos += 12 + length
                    if pos > len(raw):
                        errors.append(f"TRUNCATED_PNG_CHUNK {rel}")
                        break
                    if chunk_type == b"IEND":
                        saw_iend = True
                        if length != 0 or pos != len(raw):
                            errors.append(f"TRAILING_PNG_BYTES {rel}")
                        break
                if not saw_iend:
                    errors.append(f"MISSING_PNG_IEND {rel}")
            continue
        if not _is_text(raw):
            continue
        text = raw.decode("utf-8", errors="replace")

        if rel.endswith(".kt"):
            lines = text.splitlines()
            if len(lines) > MAX_KT_LINES:
                errors.append(f"KT_TOO_LONG {rel}: {len(lines)} > {MAX_KT_LINES}")
            if "rememberInfiniteTransition" in text:
                errors.append(f"INFINITE_TRANSITION {rel}")

        in_tests = rel.startswith("tests/") or "/src/test/" in rel or rel == "scripts/check_public_export.py"
        for lineno, line in enumerate(text.splitlines(), 1):
            if not in_tests and USER_HOME_RE.search(line):
                errors.append(f"HOME_OR_FILE_URI {rel}:{lineno}")
            if not in_tests and SECRET_RE.search(line):
                errors.append(f"SECRET_PATTERN {rel}:{lineno}")
            for term in extra_terms:
                if term in line:
                    errors.append(f"BLOCKLIST_MATCH {rel}:{lineno}")

        if rel.endswith(".md"):
            for lineno, line in enumerate(text.splitlines(), 1):
                for target in MD_LINK_RE.findall(line):
                    if target.startswith(("http://", "https://", "mailto:", "sidecar://")):
                        continue
                    resolved = (path.parent / target).resolve()
                    try:
                        resolved_rel = resolved.relative_to(root.resolve()).as_posix()
                    except ValueError:
                        errors.append(f"BROKEN_MD_LINK_OUTSIDE_ROOT {rel}:{lineno} -> {target}")
                        continue
                    if not resolved.exists() and resolved_rel not in rel_set:
                        errors.append(f"BROKEN_MD_LINK {rel}:{lineno} -> {target}")

    # Verify Gradle wrapper JAR integrity
    wrapper = root / "android/gradle/wrapper/gradle-wrapper.jar"
    if not wrapper.is_file():
        errors.append("MISSING_GRADLE_WRAPPER")
    else:
        digest = hashlib.sha256(wrapper.read_bytes()).hexdigest()
        if digest != EXPECTED_WRAPPER_SHA256:
            errors.append(f"GRADLE_WRAPPER_SHA256_MISMATCH {digest}")

    # Verify exact 7 Android Manifest permissions (on-demand CAMERA for offline QR; zero ACCESS_LOCAL_NETWORK)
    manifest = root / "android/app/src/main/AndroidManifest.xml"
    if not manifest.is_file():
        errors.append("MISSING_ANDROID_MANIFEST")
    else:
        tree = ElementTree.parse(manifest)
        perms = {
            el.attrib.get(f"{ANDROID_NS}name")
            for tag in ("uses-permission", "uses-permission-sdk-23")
            for el in tree.getroot().findall(tag)
        }
        if "android.permission.ACCESS_LOCAL_NETWORK" in perms:
            errors.append("MANIFEST_FORBIDDEN_ACCESS_LOCAL_NETWORK")
        if perms != EXPECTED_MANIFEST_PERMISSIONS:
            errors.append(f"MANIFEST_PERMISSIONS_DRIFT {sorted(perms)}")

    # Optional git range inspection (for pre-push hooks)
    if git_range and (root / ".git").exists():
        log_fmt = subprocess.check_output(
            ["git", "log", "--format=%H\t%ae\t%ce", git_range], cwd=root, text=True
        )
        for row in log_fmt.splitlines():
            sha, ae, ce = row.split("\t", 2)
            if allowed_emails and (ae not in allowed_emails or ce not in allowed_emails):
                errors.append(f"DISALLOWED_GIT_EMAIL {sha[:10]} author={ae} committer={ce}")
        if extra_terms:
            patch = subprocess.check_output(["git", "log", "-p", git_range], cwd=root, text=True, errors="replace")
            for term in extra_terms:
                if term in patch:
                    errors.append(f"BLOCKLIST_MATCH_IN_GIT_RANGE {git_range}")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--blocklist-file", type=Path, default=None, help="Optional private local blocklist file")
    parser.add_argument("--git-range", default=None, help="Optional git revision range to inspect")
    parser.add_argument("--allowed-email", action="append", default=[], help="Allowed git author/committer email")
    args = parser.parse_args(argv)
    errors = check_repo(
        args.root.resolve(),
        blocklist_file=args.blocklist_file,
        git_range=args.git_range,
        allowed_emails=set(args.allowed_email) or None,
    )
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    print("PASS: public export hygiene, links, wrapper SHA-256, and Android manifest gates OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
