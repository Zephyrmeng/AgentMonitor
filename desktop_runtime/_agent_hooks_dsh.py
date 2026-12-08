"""Lossless Cordis patch & isolated hook JSON manager for DeepSeek Harness ($DSH_HOME)."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil

DSH_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Stop",
    "SubagentStart",
    "SubagentStop",
)
DSH_MATCHERS = frozenset({"PreToolUse", "PostToolUse"})
DSH_BRIDGE_PKG = "@deepseek-ai/dsh-hooks-claude-code"
DSH_PATCH_ID = "agent-monitor-hooks"
DSH_PATCH_FILENAME = "cordis.patch.yml"
DSH_HOOKS_FILENAME = "agent-monitor-hooks.json"
_MAX_YAML_BYTES = 1024 * 1024

DSH_BRIDGE_MISSING_DETAIL = (
    "DeepSeek Harness hook bridge '@deepseek-ai/dsh-hooks-claude-code' is not installed. "
    "Run: dsh plugin --profile web add @deepseek-ai/dsh-hooks-claude-code@<dsh-version>"
)
DSH_BRIDGE_INCOMPATIBLE_DETAIL = (
    "DeepSeek Harness hook bridge '@deepseek-ai/dsh-hooks-claude-code' 0.0.1 is incompatible with DSH 0.2.x. "
    "Upgrade the plugin to match your dsh version or click Repair to switch to plugin-free monitoring."
)
DSH_PATCH_EDITED_DETAIL = (
    "The managed DeepSeek Harness block in cordis.patch.yml was edited. Restore it before retrying."
)
DSH_PATCH_DUPLICATED_DETAIL = (
    "A managed DeepSeek Harness patch block was duplicated in cordis.patch.yml. Restore it before retrying."
)
DSH_PATCH_UNOWNED_DETAIL = (
    "An unowned 'agent-monitor-hooks' entry exists in cordis.patch.yml. Review ~/.dsh/cordis.patch.yml."
)
DSH_HOOKS_UNOWNED_DETAIL = (
    "An unowned agent-monitor-hooks.json already exists in $DSH_HOME. Review ~/.dsh/agent-monitor-hooks.json."
)
DSH_PATCH_LAYOUT_DETAIL = "Existing cordis.patch.yml has an unsupported YAML layout. Edit it manually."

_ID_LINE_RE = re.compile(r"^\s*(?:-\s+)?id\s*:\s*(.+?)\s*$")
_KV_LINE_RE = re.compile(r"^(\s*)(-\s+)?([A-Za-z_][\w-]*)\s*:\s*(.*?)\s*$")


class DshHookError(ValueError):
    """Raised when cordis.patch.yml or agent-monitor-hooks.json cannot be safely edited."""


@dataclass
class _YamlBlock:
    kind: str  # "preamble" | "item"
    text: str
    leading_comments: str = ""


def resolve_dsh_home(home: Path, env: dict[str, str], resolver=None) -> Path:
    for key in ("AGENT_MONITOR_DSH_DIR", "DSH_HOME"):
        val = (env.get(key) or "").strip()
        if val:
            return resolver(home, val, ".dsh", env) if resolver is not None else Path(val).expanduser().resolve()
    default_home = (home / ".dsh").resolve()
    if default_home.is_dir():
        return default_home
    try:
        from ._agent_dsh_discovery import discover_dsh_homes
        found = discover_dsh_homes(home, env)
        if found:
            return found[0]
    except Exception:
        pass
    return default_home


def _bridge_dir_valid(candidate: Path) -> bool:
    try:
        pkg_file = candidate / "package.json"
        if pkg_file.is_file():
            raw = pkg_file.read_bytes()
            if len(raw) <= 256 * 1024:
                doc = json.loads(raw.decode("utf-8-sig"))
                ver = doc.get("version") if isinstance(doc, dict) else None
                if isinstance(ver, str) and re.match(r"^v?0\.0\.1(?:$|[-.+])", ver.strip()):
                    return False
            return True
        return candidate.is_dir()
    except Exception:
        return False


def has_dsh_hook_bridge(
    dsh_home: Path, home: Path, env: dict[str, str], *, platform: str = "", app_roots=None,
) -> bool:
    """Read-only preflight check for @deepseek-ai/dsh-hooks-claude-code in profile or global node_modules."""
    rel = Path("node_modules/@deepseek-ai/dsh-hooks-claude-code")
    if _bridge_dir_valid(dsh_home / rel):
        return True
    profiles_dir = dsh_home / "profiles"
    try:
        if profiles_dir.is_dir():
            for prof in profiles_dir.iterdir():
                if prof.is_dir() and _bridge_dir_valid(prof / rel):
                    return True
    except OSError:
        pass

    search_path = env.get("PATH", os.defpath)
    for binary in ("dsh", "deepseek-harness", "dsh.cmd", "dsh.bat", "dsh.exe"):
        found = shutil.which(binary, path=search_path)
        if not found:
            continue
        start = Path(found)
        try:
            resolved = start.resolve()
        except OSError:
            resolved = start
        anchors = [resolved.parent]
        try:
            if start.is_file() and start.stat().st_size <= 32 * 1024:
                txt = start.read_bytes().decode("utf-8-sig", errors="replace")
                dp0 = str(start.parent)
                txt = txt.replace("%~dp0", dp0).replace("%dp0%", dp0)
                for m in re.finditer(r'["\']?([^\r\n"\']*?node_modules[/\\]@deepseek-ai[/\\][^"\'\s\r\n]+)["\']?', txt, re.I):
                    cand = Path(m.group(1).strip())
                    anchors.append((cand if cand.is_absolute() else (start.parent / cand)).parent)
        except Exception:
            pass
        for anchor in anchors:
            anc = anchor
            for _ in range(6):
                for sub in (
                    rel,
                    Path("@deepseek-ai/dsh-hooks-claude-code") if anc.name == "node_modules" else rel,
                    Path("lib") / rel,
                    Path("lib/node_modules/@deepseek-ai/dsh") / rel,
                    Path("experimental/hooks-claude-code"),
                    Path("packages/experimental/hooks-claude-code"),
                ):
                    if _bridge_dir_valid(anc / sub):
                        return True
                if anc.parent == anc:
                    break
                anc = anc.parent

    if platform == "darwin":
        roots = app_roots if app_roots is not None else (Path("/Applications"), home / "Applications")
        for root in roots:
            for app_name in ("DeepSeek Harness.app", "DSH.app"):
                res_dir = root / app_name / "Contents/Resources"
                if _bridge_dir_valid(res_dir / "app" / rel) or _bridge_dir_valid(res_dir / rel):
                    return True
    return False


def _strip_yaml_scalar(raw_val: str) -> str:
    val = raw_val.strip()
    if not val:
        return ""
    if val[0] == "'" and "'" in val[1:]:
        i, out = 1, []
        while i < len(val):
            if val[i] == "'":
                if i + 1 < len(val) and val[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                rest = val[i + 1:].strip()
                if rest and not rest.startswith("#"):
                    raise DshHookError(DSH_PATCH_LAYOUT_DETAIL)
                return "".join(out)
            out.append(val[i])
            i += 1
        raise DshHookError(DSH_PATCH_LAYOUT_DETAIL)
    if val[0] == '"' and '"' in val[1:]:
        try:
            # Parse JSON-compatible double-quoted scalar after stripping trailing comment
            end = 1
            while end < len(val):
                if val[end] == "\\":
                    end += 2
                    continue
                if val[end] == '"':
                    break
                end += 1
            rest = val[end + 1:].strip()
            if rest and not rest.startswith("#"):
                raise DshHookError(DSH_PATCH_LAYOUT_DETAIL)
            return json.loads(val[: end + 1])
        except (ValueError, IndexError) as exc:
            raise DshHookError(DSH_PATCH_LAYOUT_DETAIL) from exc
    if " #" in val:
        val = val.split(" #", 1)[0].rstrip()
    return val


def format_dsh_cordis_block(hooks_json_path: Path) -> str:
    path_str = str(hooks_json_path)
    if any(ch in path_str for ch in ("\x00", "\r", "\n")):
        raise DshHookError("Invalid hook configPath.")
    escaped = path_str.replace("'", "''")
    return (
        "- insert:\n"
        f"    - id: {DSH_PATCH_ID}\n"
        f"      name: '{DSH_BRIDGE_PKG}'\n"
        "      config:\n"
        f"        configPath: '{escaped}'\n"
    )


def _split_cordis_yaml(raw: bytes | None) -> tuple[str, list[_YamlBlock], bool]:
    """Split cordis.patch.yml into preamble + top-level sequence items; bool indicates empty `[]`."""
    if raw is None:
        return "", [], False
    if len(raw) > _MAX_YAML_BYTES:
        raise DshHookError("cordis.patch.yml exceeds the supported size.")
    if b"\x00" in raw:
        raise DshHookError(DSH_PATCH_LAYOUT_DETAIL)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DshHookError("cordis.patch.yml is not valid UTF-8.") from exc
    if not text.strip():
        return text, [_YamlBlock("preamble", text)] if text else [], False

    lines = text.splitlines(keepends=True)
    idx, n = 0, len(lines)
    preamble_lines: list[str] = []
    saw_empty_seq = False
    while idx < n:
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#") or stripped == "---":
            preamble_lines.append(lines[idx])
            idx += 1
            continue
        if stripped == "[]" or stripped.startswith("[] #"):
            saw_empty_seq = True
            idx += 1
            while idx < n:
                tail_s = lines[idx].strip()
                if not tail_s or tail_s.startswith("#"):
                    preamble_lines.append(lines[idx])
                    idx += 1
                    continue
                raise DshHookError(DSH_PATCH_LAYOUT_DETAIL)
            return text, ([_YamlBlock("preamble", "".join(preamble_lines))] if preamble_lines else []), True
        break

    if idx < n and not (lines[idx].startswith("- ") or lines[idx].rstrip("\r\n") == "-"):
        raise DshHookError(DSH_PATCH_LAYOUT_DETAIL)

    blocks: list[_YamlBlock] = []
    if preamble_lines:
        blocks.append(_YamlBlock("preamble", "".join(preamble_lines)))

    cur_lines: list[str] = []
    for line in lines[idx:]:
        is_top_item = (line.startswith("- ") or line.rstrip("\r\n") == "-") and not line.startswith("---")
        if is_top_item:
            if cur_lines:
                blocks.append(_YamlBlock("item", "".join(cur_lines)))
                cur_lines = []
            cur_lines.append(line)
            continue
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not line.startswith((" ", "\t")):
            raise DshHookError(DSH_PATCH_LAYOUT_DETAIL)
        cur_lines.append(line)
    if cur_lines:
        blocks.append(_YamlBlock("item", "".join(cur_lines)))

    # Keep top-level `#` comments immediately preceding the next `- ` item attached to that next item.
    for i in range(len(blocks) - 1):
        if blocks[i].kind != "item" or blocks[i + 1].kind != "item":
            continue
        b_lines = blocks[i].text.splitlines(keepends=True)
        cut = len(b_lines)
        while cut > 1 and b_lines[cut - 1].startswith("#"):
            cut -= 1
        if cut < len(b_lines):
            moved = "".join(b_lines[cut:])
            blocks[i].text = "".join(b_lines[:cut])
            blocks[i + 1].leading_comments = moved + blocks[i + 1].leading_comments
    return text, blocks, saw_empty_seq


def _classify_cordis_item(item_text: str, hooks_json_path: Path) -> tuple[str, str | None]:
    """Return ('unrelated' | 'exact' | 'tampered', extracted_config_path)."""
    raw_lines = [ln for ln in item_text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    ids_found: list[str] = []
    for ln in raw_lines:
        m = _ID_LINE_RE.match(ln)
        if m:
            try:
                ids_found.append(_strip_yaml_scalar(m.group(1)))
            except DshHookError:
                ids_found.append(m.group(1).strip())
    if DSH_PATCH_ID not in ids_found:
        return "unrelated", None
    if len(ids_found) != 1 or not raw_lines:
        return "tampered", None

    first = raw_lines[0].strip()
    if not (first == "- insert:" or first.startswith("- insert: #")):
        return "tampered", None

    parsed_keys: dict[str, str] = {}
    in_config = False
    config_indent = -1
    for ln in raw_lines[1:]:
        m = _KV_LINE_RE.match(ln)
        if not m:
            return "tampered", None
        indent_str, dash, key, val_raw = m.groups()
        col = len(indent_str.expandtabs(2)) + (len(dash) if dash else 0)
        val = _strip_yaml_scalar(val_raw)
        if in_config and col > config_indent:
            if dash or key != "configPath" or "configPath" in parsed_keys:
                return "tampered", None
            parsed_keys["configPath"] = val
            continue
        in_config = False
        if key == "config" and not val:
            if "config" in parsed_keys:
                return "tampered", None
            parsed_keys["config"] = ""
            in_config = True
            config_indent = col
        elif key in ("id", "name") and key not in parsed_keys:
            parsed_keys[key] = val
        else:
            return "tampered", None

    cfg_path = parsed_keys.get("configPath")
    if (
        parsed_keys.get("id") == DSH_PATCH_ID
        and parsed_keys.get("name") == DSH_BRIDGE_PKG
        and "config" in parsed_keys
        and cfg_path == str(hooks_json_path)
    ):
        return "exact", cfg_path
    return "tampered", cfg_path


def inspect_dsh_cordis_patch(raw: bytes | None, hooks_json_path: Path) -> tuple[str, list[int]]:
    """Return ('missing' | 'exact' | 'tampered' | 'duplicated', matching_block_indices)."""
    _, blocks, _ = _split_cordis_yaml(raw)
    matches: list[tuple[int, str]] = []
    for idx, blk in enumerate(blocks):
        if blk.kind != "item":
            continue
        state, _ = _classify_cordis_item(blk.text, hooks_json_path)
        if state != "unrelated":
            matches.append((idx, state))
    if not matches:
        return "missing", []
    if len(matches) > 1:
        return "duplicated", [i for i, _ in matches]
    idx, state = matches[0]
    return state, [idx]


def is_empty_cordis_seq(raw: bytes | None) -> bool:
    return _split_cordis_yaml(raw)[2]


def rewrite_dsh_cordis_patch(
    raw: bytes | None, hooks_json_path: Path, *, install: bool,
    allow_replace_tampered: bool = False, restore_empty_seq: bool = False,
) -> tuple[bytes, bool]:
    """Losslessly insert/update or remove the managed `id: agent-monitor-hooks` block."""
    orig_text, blocks, saw_empty_seq = _split_cordis_yaml(raw)
    managed_indices: list[int] = []
    states: list[str] = []
    for idx, blk in enumerate(blocks):
        if blk.kind == "item":
            st, _ = _classify_cordis_item(blk.text, hooks_json_path)
            if st != "unrelated":
                managed_indices.append(idx)
                states.append(st)

    if not allow_replace_tampered:
        if len(managed_indices) > 1:
            raise DshHookError(DSH_PATCH_DUPLICATED_DETAIL)
        if states and states[0] == "tampered":
            raise DshHookError(DSH_PATCH_EDITED_DETAIL)

    desired_block = format_dsh_cordis_block(hooks_json_path)
    if install:
        if len(managed_indices) == 1 and states[0] == "exact" and blocks[managed_indices[0]].text.strip() == desired_block.strip():
            return (raw if raw is not None else desired_block.encode("utf-8")), False
        kept: list[str] = []
        replaced = False
        for idx, blk in enumerate(blocks):
            if idx in managed_indices:
                if not replaced:
                    trailing = "\n" if blk.text.endswith("\n\n") else ""
                    kept.append(blk.leading_comments + desired_block + trailing)
                    replaced = True
                continue
            kept.append(blk.leading_comments + blk.text)
        body = "".join(kept)
        if not replaced:
            if body and not body.endswith("\n"):
                body += "\n"
            if body and any(b.kind == "item" for b in blocks) and not body.endswith("\n\n"):
                body += "\n"
            body += desired_block
        return body.encode("utf-8"), body != orig_text

    if not managed_indices:
        return (raw if raw is not None else b""), False
    out_parts: list[str] = []
    for idx, blk in enumerate(blocks):
        if idx in managed_indices:
            if out_parts and out_parts[-1].endswith("\n\n") and (
                idx == len(blocks) - 1 or all(j in managed_indices for j in range(idx, len(blocks)))
            ):
                out_parts[-1] = out_parts[-1][:-1]
            if blk.leading_comments:
                out_parts.append(blk.leading_comments)
            continue
        out_parts.append(blk.leading_comments + blk.text)
    new_text = "".join(out_parts)
    if not any(b.kind == "item" and i not in managed_indices for i, b in enumerate(blocks)):
        if saw_empty_seq or restore_empty_seq:
            if new_text and not new_text.endswith("\n"):
                new_text += "\n"
            new_text += "[]\n"
        elif not new_text.strip():
            new_text = ""
    else:
        new_text = re.sub(r"\n{3,}", "\n\n", new_text)
    return new_text.encode("utf-8"), new_text != orig_text
