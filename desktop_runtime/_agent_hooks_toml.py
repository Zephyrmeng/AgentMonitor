"""Lossless, tomllib-verified editor for Kimi Code ~/.kimi-code/config.toml [[hooks]] entries."""
from __future__ import annotations

from dataclasses import dataclass
import json
import shlex
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

KIMI_EVENTS = (
    "SessionStart",
    "TurnStarted",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "PermissionRequest",
    "PermissionResult",
    "Stop",
    "StopFailure",
    "Interrupt",
    "SessionEnd",
)
KIMI_ALLOWED_KEYS = frozenset({"event", "command", "timeout", "matcher"})
_MAX_TOML_BYTES = 1024 * 1024


class TomlHookError(ValueError):
    """Raised when config.toml cannot be parsed or safely edited without loss."""


def _require_tomllib():
    if tomllib is None:
        raise TomlHookError("TOML parsing requires Python 3.11+ (tomllib) or 'tomli' on Python 3.10.")
    return tomllib


@dataclass
class _Section:
    kind: str  # "root" | "hooks" | "other"
    text: str
    entry: dict | None = None
    hook_index: int | None = None


def _scan_multiline_state(line: str, state: str | None) -> str | None:
    i, n = 0, len(line)
    while i < n:
        if state == '"""':
            if line[i] == "\\":
                i += 2
                continue
            if line.startswith('"""', i):
                state = None
                i += 3
                continue
            i += 1
        elif state == "'''":
            if line.startswith("'''", i):
                state = None
                i += 3
                continue
            i += 1
        else:
            ch = line[i]
            if ch == "#":
                break
            if line.startswith('"""', i):
                state = '"""'
                i += 3
            elif line.startswith("'''", i):
                state = "'''"
                i += 3
            elif ch == '"':
                i += 1
                while i < n:
                    if line[i] == "\\":
                        i += 2
                    elif line[i] == '"':
                        i += 1
                        break
                    else:
                        i += 1
            elif ch == "'":
                i += 1
                while i < n and line[i] != "'":
                    i += 1
                i += 1
            else:
                i += 1
    return state


def _classify_header_line(line: str) -> str | None:
    stripped = line.strip()
    if not stripped.startswith("["):
        return None
    toml = _require_tomllib()
    try:
        parsed = toml.loads(stripped + "\n")
    except toml.TOMLDecodeError:
        return None
    if stripped.startswith("[[") and list(parsed.keys()) == ["hooks"] and isinstance(parsed["hooks"], list):
        if len(parsed["hooks"]) == 1 and parsed["hooks"][0] == {}:
            return "hooks"
    return "other"


def _split_sections(text: str) -> list[_Section]:
    lines = text.splitlines(keepends=True)
    sections: list[_Section] = []
    cur_kind = "root"
    buf: list[str] = []
    ml_state: str | None = None

    for line in lines:
        header_kind = _classify_header_line(line) if ml_state is None else None
        if header_kind is not None:
            if buf:
                sections.append(_Section(cur_kind, "".join(buf)))
                buf = []
            cur_kind = header_kind
        buf.append(line)
        ml_state = _scan_multiline_state(line, ml_state)
    if buf:
        sections.append(_Section(cur_kind, "".join(buf)))

    hook_idx = 0
    toml = _require_tomllib()
    for sec in sections:
        if sec.kind == "hooks":
            try:
                parsed = toml.loads(sec.text)
            except toml.TOMLDecodeError as exc:
                raise TomlHookError("Could not parse a [[hooks]] block in Kimi config.toml.") from exc
            entries = parsed.get("hooks")
            if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
                raise TomlHookError("Unexpected [[hooks]] block structure in Kimi config.toml.")
            sec.entry = entries[0]
            sec.hook_index = hook_idx
            hook_idx += 1
    return sections


def parse_kimi_toml(raw: bytes | None) -> tuple[str, dict, list[_Section]]:
    """Validate and split Kimi Code config.toml into lossless sections."""
    if raw is None:
        return "", {}, []
    if len(raw) > _MAX_TOML_BYTES:
        raise TomlHookError("Kimi config.toml exceeds the supported size.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TomlHookError("Kimi config.toml is not valid UTF-8.") from exc
    toml = _require_tomllib()
    try:
        doc = toml.loads(text) if text.strip() else {}
    except toml.TOMLDecodeError as exc:
        raise TomlHookError("Invalid TOML syntax in Kimi config.toml.") from exc
    hooks = doc.get("hooks", [])
    if not isinstance(hooks, list) or any(not isinstance(item, dict) for item in hooks):
        raise TomlHookError("Existing 'hooks' field in Kimi config.toml must be an array of tables.")
    sections = _split_sections(text)
    hook_sections = [sec for sec in sections if sec.kind == "hooks"]
    if len(hook_sections) != len(hooks) or any(sec.entry != hooks[i] for i, sec in enumerate(hook_sections)):
        raise TomlHookError("Inline hooks array in Kimi config.toml cannot be edited safely; use [[hooks]] tables.")
    return text, doc, sections


def format_kimi_hook_entry(event: str, command: str, *, timeout: int = 2) -> dict:
    """Return the strict 3-key Kimi hook dict (omitting matcher for wildcard matching)."""
    if not isinstance(event, str) or not event.strip():
        raise TomlHookError("Kimi hook event must be a non-empty string.")
    if not isinstance(command, str) or not command.strip():
        raise TomlHookError("Kimi hook command must be a non-empty string.")
    if type(timeout) is not int or not (1 <= timeout <= 600):
        raise TomlHookError("Kimi hook timeout must be an integer between 1 and 600.")
    return {"event": event, "command": command, "timeout": timeout}


def format_kimi_hook_block(entry: dict) -> str:
    """Serialize one strict Kimi [[hooks]] TOML table block (never writes matcher='*')."""
    keys = set(entry.keys())
    if not keys <= KIMI_ALLOWED_KEYS or "event" not in entry or "command" not in entry:
        raise TomlHookError("Kimi [[hooks]] entry violates strict 4-key schema.")
    if entry.get("matcher") == "*":
        raise TomlHookError("Kimi [[hooks]] must omit matcher for wildcard matching (matcher='*' is invalid regex).")
    lines = [
        "[[hooks]]",
        f"event = {json.dumps(entry['event'], ensure_ascii=False)}",
        f"command = {json.dumps(entry['command'], ensure_ascii=False)}",
    ]
    if "timeout" in entry:
        lines.append(f"timeout = {int(entry['timeout'])}")
    if "matcher" in entry and entry["matcher"]:
        lines.append(f"matcher = {json.dumps(entry['matcher'], ensure_ascii=False)}")
    block = "\n".join(lines) + "\n"
    verified = _require_tomllib().loads(block)
    if verified != {"hooks": [entry]}:
        raise TomlHookError("Serialized Kimi [[hooks]] block failed round-trip verification.")
    return block


def is_kimi_managed_entry(
    entry: object, *, marker: str = "collector/hook_cli.py", source: str = "kimi_code", command: str | None = None,
) -> bool:
    """Identify whether a Kimi [[hooks]] entry belongs to Agent Monitor."""
    if not isinstance(entry, dict):
        return False
    raw = entry.get("command")
    if not isinstance(raw, str) or not raw:
        return False
    if command is not None and raw == command:
        return True
    try:
        tokens = [t for t in shlex.split(raw.split("||", 1)[0]) if not t.startswith(("2>", "1>", ">"))]
    except ValueError:
        return False
    for idx in range(len(tokens) - 1):
        norm = tokens[idx].replace("\\", "/")
        if (norm == marker or norm.endswith("/" + marker)) and tokens[idx + 1] in (source, "kimi"):
            return True
        if idx >= 1 and tokens[idx - 1] == "-m" and tokens[idx] == "collector.hook_cli" and tokens[idx + 1] in (source, "kimi"):
            return True
    return False


def _assemble_sections(sections: list[_Section], appended: list[dict]) -> str:
    body = "".join(sec.text for sec in sections)
    if appended:
        blocks = [format_kimi_hook_block(entry) for entry in appended]
        if body:
            if not body.endswith("\n"):
                body += "\n"
            if not body.endswith("\n\n"):
                body += "\n"
        body += "\n".join(blocks)
    return body


def _verify_rewrite(old_doc: dict, new_text: str, expected_hooks: list[dict]) -> bytes:
    toml = _require_tomllib()
    try:
        new_doc = toml.loads(new_text) if new_text.strip() else {}
    except toml.TOMLDecodeError as exc:
        raise TomlHookError("Generated Kimi config.toml failed TOML validation.") from exc
    old_other = {k: v for k, v in old_doc.items() if k != "hooks"}
    new_other = {k: v for k, v in new_doc.items() if k != "hooks"}
    if new_other != old_other:
        raise TomlHookError("Kimi config.toml rewrite unexpectedly altered non-hooks configuration.")
    actual_hooks = new_doc.get("hooks", [])
    if actual_hooks != expected_hooks:
        raise TomlHookError("Kimi config.toml rewrite hooks mismatch after validation.")
    return new_text.encode("utf-8")


def _strip_leading_blank_after_delete(sections: list[_Section], kept_flags: list[bool]) -> list[_Section]:
    kept: list[_Section] = []
    for idx, sec in enumerate(sections):
        if kept_flags[idx]:
            kept.append(sec)
        elif kept and kept[-1].text.endswith("\n\n"):
            # Trim one separator blank line added when the deleted block was appended.
            if idx == len(sections) - 1 or not kept_flags[idx]:
                kept[-1] = _Section(kept[-1].kind, kept[-1].text[:-1], kept[-1].entry, kept[-1].hook_index)
    return kept


def rewrite_kimi_toml(
    raw: bytes | None,
    *,
    replace_by_index: dict[int, dict] | None = None,
    delete_indices: set[int] | None = None,
    append_entries: list[dict] | None = None,
) -> tuple[bytes, list[dict]]:
    """Apply lossless replacements, deletions, and appends to Kimi config.toml."""
    _, old_doc, sections = parse_kimi_toml(raw)
    replace_map = replace_by_index or {}
    deletes = delete_indices or set()
    appends = list(append_entries or [])

    kept_flags: list[bool] = []
    updated_sections: list[_Section] = []
    expected_hooks: list[dict] = []

    for sec in sections:
        if sec.kind == "hooks":
            idx = sec.hook_index
            if idx in deletes:
                kept_flags.append(False)
                updated_sections.append(sec)
                continue
            if idx in replace_map:
                new_entry = replace_map[idx]
                trailing = "\n" if sec.text.endswith("\n\n") else ""
                new_block = format_kimi_hook_block(new_entry) + trailing
                updated_sections.append(_Section("hooks", new_block, new_entry, idx))
                kept_flags.append(True)
                expected_hooks.append(new_entry)
                continue
            expected_hooks.append(sec.entry)
        kept_flags.append(True)
        updated_sections.append(sec)

    final_sections = _strip_leading_blank_after_delete(updated_sections, kept_flags)
    expected_hooks.extend(appends)
    new_text = _assemble_sections(final_sections, appends)
    new_bytes = _verify_rewrite(old_doc, new_text, expected_hooks)
    return new_bytes, expected_hooks


def plan_kimi_install_toml(
    raw: bytes | None, command: str, *, events: tuple[str, ...] = KIMI_EVENTS,
    marker: str = "collector/hook_cli.py", source: str = "kimi_code", timeout: int = 2,
) -> tuple[bytes, tuple[str, ...]]:
    """Idempotently install/upgrade Agent Monitor [[hooks]] into Kimi config.toml."""
    _, old_doc, _ = parse_kimi_toml(raw)
    existing = old_doc.get("hooks", [])
    replace_map: dict[int, dict] = {}
    deletes: set[int] = set()
    appends: list[dict] = []
    touched: list[str] = []

    for event in events:
        desired = format_kimi_hook_entry(event, command, timeout=timeout)
        positions = [
            idx for idx, entry in enumerate(existing)
            if entry.get("event") == event
            and is_kimi_managed_entry(entry, marker=marker, source=source, command=command)
        ]
        if not positions:
            appends.append(desired)
            touched.append(event)
            continue
        if len(positions) == 1 and existing[positions[0]] == desired:
            continue
        replace_map[positions[0]] = desired
        for dup in positions[1:]:
            deletes.add(dup)
        touched.append(event)

    if not touched:
        return (raw if raw is not None else b""), ()
    new_bytes, _ = rewrite_kimi_toml(
        raw, replace_by_index=replace_map, delete_indices=deletes, append_entries=appends,
    )
    return new_bytes, tuple(touched)


def plan_kimi_uninstall_toml(
    raw: bytes | None, *, command: str | None = None,
    marker: str = "collector/hook_cli.py", source: str = "kimi_code",
) -> tuple[bytes, tuple[str, ...]]:
    """Idempotently remove only Agent Monitor [[hooks]] from Kimi config.toml."""
    if raw is None:
        return b"", ()
    _, old_doc, _ = parse_kimi_toml(raw)
    existing = old_doc.get("hooks", [])
    deletes: set[int] = set()
    touched: list[str] = []
    for idx, entry in enumerate(existing):
        if is_kimi_managed_entry(entry, marker=marker, source=source, command=command):
            deletes.add(idx)
            ev = entry.get("event")
            if isinstance(ev, str) and ev not in touched:
                touched.append(ev)
    if not deletes:
        return raw, ()
    new_bytes, _ = rewrite_kimi_toml(raw, delete_indices=deletes)
    return new_bytes, tuple(touched)
