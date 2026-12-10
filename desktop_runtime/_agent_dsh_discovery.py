"""Multi-path DSH discovery, profile validation, and native Cordis observer staging."""
from __future__ import annotations

import json, ntpath, os, re, stat, sys
from pathlib import Path

from platform_adapters.atomic_fs import atomic_write

from ._agent_hooks import plain_file
from ._agent_hooks_dsh import (
    DSH_PATCH_DUPLICATED_DETAIL, DSH_PATCH_EDITED_DETAIL, DSH_PATCH_FILENAME,
    DshHookError, _ID_LINE_RE, _KV_LINE_RE, _split_cordis_yaml, _strip_yaml_scalar,
)

DSH_OBSERVER_ID = "agent-monitor-observer"
# Recognize the reserved ID even in flow maps or quoted keys that our
# lossless block editor cannot safely interpret.
_OBSERVER_ID_KEY = re.compile(
    rf"""(?:^\s*(?:-\s+)?|[{{,]\s*)["']?id["']?\s*:\s*["']?{DSH_OBSERVER_ID}(?=["'\s,}}\]]|$)"""
)
DSH_OBSERVER_PKG = "@agent-monitor/dsh-observer"
_DSH_APP_NAMES = ("DeepSeek Harness", "DSH", "DSH NEXT", "DSH Desktop", "dsh-desktop")
_DSH_HOME_SUBDIRS = ("harness-home", "harness", ".dsh")
_DSH_POINTER_FILES = ("desktop-next-location.json", "state.json")
_DSH_POINTER_KEYS = ("harnessHome", "dshHome", "dataDir", "location", "path")


def _is_real_dir(path: Path) -> bool:
    try:
        st = os.lstat(path)
        return not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode)
    except OSError:
        return False


def _expand_path(raw: str, home: Path, base_dir: Path | None = None) -> Path | None:
    cleaned = raw.strip()
    if not cleaned or any(ch in cleaned for ch in ("\x00", "\r", "\n")):
        return None
    if cleaned in ("~", "~/") or cleaned.startswith(("~/", "~\\")):
        return home if cleaned == "~" else (home / cleaned[2:])
    cand = Path(cleaned)
    return (base_dir / cand) if (not cand.is_absolute() and base_dir is not None) else cand


def _read_pointer_paths(app_dir: Path, home: Path) -> list[Path]:
    out: list[Path] = []
    for fname in _DSH_POINTER_FILES:
        ptr = app_dir / fname
        try:
            if not plain_file(ptr) or not (0 < len(raw := ptr.read_bytes()) <= 65536):
                continue
            doc = json.loads(raw.decode("utf-8-sig"))
        except Exception:
            continue
        if isinstance(doc, dict):
            for mapping in (doc, *(v for k in ("dsh", "harness", "storage", "config") if isinstance((v := doc.get(k)), dict))):
                for key in _DSH_POINTER_KEYS:
                    val = mapping.get(key)
                    if isinstance(val, str) and val.strip() and (exp := _expand_path(val, home, base_dir=app_dir)) is not None:
                        out.extend((exp, *(exp / sub for sub in _DSH_HOME_SUBDIRS)))
    return out


def discover_dsh_homes(home: Path, env: dict[str, str], *, platform: str = "") -> list[Path]:
    """Scan and deduplicate existing non-symlink DSH home directories in priority order."""
    eff_plat = (platform or sys.platform).lower()
    candidates: list[Path] = []
    for env_key in ("AGENT_MONITOR_DSH_DIR", "DSH_HOME"):
        if (raw_val := (env.get(env_key) or "").strip()) and (exp := _expand_path(raw_val, home)) is not None:
            candidates.append(exp)
    candidates.extend((home / ".dsh", home / ".dsh-beta"))

    app_roots: list[Path] = []
    if eff_plat == "darwin":
        app_roots.append(home / "Library" / "Application Support")
    elif eff_plat.startswith("win"):
        for env_k, fb in (("APPDATA", Path("AppData/Roaming")), ("LOCALAPPDATA", Path("AppData/Local"))):
            rp = _expand_path(r, home) if (r := (env.get(env_k) or "").strip()) else (home / fb)
            if rp is not None and rp not in app_roots:
                app_roots.append(rp)
    else:
        if _is_real_dir(home / "Library" / "Application Support"):
            app_roots.append(home / "Library" / "Application Support")
        for env_k in ("APPDATA", "LOCALAPPDATA"):
            if (r := (env.get(env_k) or "").strip()) and (rp := _expand_path(r, home)) is not None:
                app_roots.append(rp)

    for root in app_roots:
        if not _is_real_dir(root):
            continue
        for app_name in _DSH_APP_NAMES:
            if not _is_real_dir(app_dir := root / app_name):
                continue
            candidates.extend(app_dir / sub for sub in _DSH_HOME_SUBDIRS)
            candidates.extend(_read_pointer_paths(app_dir, home))
            if _is_real_dir(app_dir / "profiles") or _is_real_dir(app_dir / "storages"):
                candidates.append(app_dir)

    found, seen = [], set()
    for cand in candidates:
        if _is_real_dir(cand):
            try:
                if (res := cand.resolve(strict=True)) not in seen:
                    seen.add(res)
                    found.append(res)
            except OSError:
                continue
    return found


def is_valid_cordis_profile_dir(profile_dir: Path) -> bool:
    """Verify a non-symlink Cordis profile dir with regular `cordis.yml` and DSH profile `package.json`."""
    pkg_path = profile_dir / "package.json"
    if not _is_real_dir(profile_dir) or not plain_file(profile_dir / "cordis.yml") or not plain_file(pkg_path):
        return False
    try:
        if not (0 < len(raw := pkg_path.read_bytes()) <= 262144):
            return False
        doc = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        return False
    if not isinstance(doc, dict):
        return False
    dsh_meta = doc.get("dsh")
    if isinstance(dsh_meta, dict) and "profile" in dsh_meta and dsh_meta["profile"] not in (None, "", False):
        return True
    return isinstance(name := doc.get("name"), str) and name.strip().startswith("@deepseek-ai/dsh-profile")


def discover_valid_cordis_profiles(dsh_homes: list[Path]) -> list[tuple[str, Path]]:
    """Return deduplicated `(profile_name, patch_path)` pairs across discovered DSH homes."""
    results, seen = [], set()
    for dsh_home in dsh_homes:
        profiles_dir = dsh_home / "profiles"
        if not _is_real_dir(dsh_home) or not _is_real_dir(profiles_dir):
            continue
        try:
            entries = sorted(profiles_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for prof in entries:
            if not prof.name.startswith(".") and is_valid_cordis_profile_dir(prof):
                try:
                    if (key := prof.resolve(strict=True) / DSH_PATCH_FILENAME) not in seen:
                        seen.add(key)
                        results.append((prof.name, prof / DSH_PATCH_FILENAME))
                except OSError:
                    continue
    return results


def bundled_dsh_observer_bytes(plugin_src: Path | None = None) -> bytes:
    if plugin_src is not None:
        src_path = Path(plugin_src) / "index.mjs" if Path(plugin_src).is_dir() else Path(plugin_src)
    else:
        src_path = Path(__file__).resolve().parents[1] / "collector" / "dsh_plugin" / "index.mjs"
        if not plain_file(src_path) and getattr(sys, "_MEIPASS", None):
            src_path = Path(sys._MEIPASS) / "collector" / "dsh_plugin" / "index.mjs"
    if not plain_file(src_path) or not (src_bytes := src_path.read_bytes()):
        raise DshHookError(f"Bundled DSH observer plugin is missing or empty: {src_path}")
    return src_bytes


def stage_dsh_observer_plugin(data_dir: Path, *, plugin_src: Path | None = None) -> Path:
    """Atomically deploy the bundled observer and its package manifest."""
    src_bytes = bundled_dsh_observer_bytes(plugin_src)
    base = Path(data_dir)
    target_dir = base / "managed-plugins" / "dsh-observer"
    if any(d.is_symlink() for d in (base, base / "managed-plugins", target_dir)):
        raise DshHookError("Refusing symlinked managed plugin directory.")
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (target_dir / "package.json").is_symlink() or (target_dir / "index.mjs").is_symlink():
        raise DshHookError("Refusing symlinked managed plugin file.")
    atomic_write(target_dir / "package.json", bundled_dsh_observer_manifest())
    atomic_write(target_dir / "index.mjs", src_bytes)
    return target_dir


def bundled_dsh_observer_manifest() -> bytes:
    pkg_doc = {"name": DSH_OBSERVER_PKG, "version": "1.2.0", "private": True, "type": "module", "main": "./index.mjs"}
    return (json.dumps(pkg_doc, indent=2) + "\n").encode("utf-8")


def format_dsh_observer_cordis_block(plugin_dir: Path, route_path: Path) -> str:
    p_str, r_str = str(plugin_dir), str(route_path)
    if any(ch in p_str or ch in r_str for ch in ("\x00", "\r", "\n")):
        raise DshHookError("Invalid observer plugin or route path.")
    esc_p, esc_r = p_str.replace("'", "''"), r_str.replace("'", "''")
    return f"- insert:\n    - id: {DSH_OBSERVER_ID}\n      name: '{esc_p}'\n      config:\n        routePath: '{esc_r}'\n"


def _classify_observer_item(item_text: str, plugin_dir: Path, route_path: Path) -> str:
    raw_lines = [ln for ln in item_text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    ids_found: list[str] = []
    for ln in raw_lines:
        if m := _ID_LINE_RE.match(ln):
            try:
                ids_found.append(_strip_yaml_scalar(m.group(1)))
            except DshHookError:
                ids_found.append(m.group(1).strip())
    if DSH_OBSERVER_ID not in ids_found:
        if any(_OBSERVER_ID_KEY.search(line) for line in raw_lines):
            return "tampered"
        return "unrelated"
    first = raw_lines[0].strip() if raw_lines else ""
    if len(ids_found) != 1 or (first != "- insert:" and not first.startswith("- insert: #")):
        return "tampered"
    parsed, in_cfg, cfg_indent = {}, False, -1
    item_col = None
    for ln in raw_lines[1:]:
        if not (m := _KV_LINE_RE.match(ln)):
            return "tampered"
        ind, dash, key, val_raw = m.groups()
        col, val = len(ind.expandtabs(2)) + (len(dash) if dash else 0), _strip_yaml_scalar(val_raw)
        if item_col is None:
            if not dash:
                return "tampered"
            item_col = col
        elif dash:
            return "tampered"  # The fields of two plugin entries cannot prove ownership.
        if in_cfg and col > cfg_indent:
            if key != "routePath" or "routePath" in parsed:
                return "tampered"
            parsed["routePath"] = val
            continue
        in_cfg = False
        if col != item_col:
            return "tampered"
        if key == "config" and not val and "config" not in parsed:
            parsed["config"], in_cfg, cfg_indent = "", True, col
        elif key in ("id", "name") and key not in parsed:
            parsed[key] = val
        else:
            return "tampered"
    return "exact" if (
        parsed.get("id") == DSH_OBSERVER_ID and parsed.get("name") == str(plugin_dir)
        and "config" in parsed and parsed.get("routePath") == str(route_path)
    ) else "tampered"


def inspect_dsh_observer_cordis_patch(raw: bytes | None, plugin_dir: Path, route_path: Path) -> tuple[str, bool]:
    """Return `('missing' | 'exact' | 'tampered' | 'duplicated', saw_empty_seq)`."""
    _, blocks, saw_empty_seq = _split_cordis_yaml(raw)
    states = [st for b in blocks if b.kind == "item" and (st := _classify_observer_item(b.text, plugin_dir, route_path)) != "unrelated"]
    return ("missing" if not states else ("duplicated" if len(states) > 1 else states[0])), saw_empty_seq


def rewrite_dsh_observer_cordis_patch(
    raw: bytes | None, plugin_dir: Path, route_path: Path, *, install: bool,
    allow_replace_tampered: bool = False, restore_empty_seq: bool = False,
) -> tuple[bytes, bool]:
    """Losslessly insert/update or remove the `id: agent-monitor-observer` Cordis patch block."""
    orig_text, blocks, saw_empty_seq = _split_cordis_yaml(raw)
    matched = [(i, st) for i, b in enumerate(blocks) if b.kind == "item" and (st := _classify_observer_item(b.text, plugin_dir, route_path)) != "unrelated"]
    managed_idx = {i for i, _ in matched}
    if not allow_replace_tampered and len(matched) > 1:
        raise DshHookError(DSH_PATCH_DUPLICATED_DETAIL)
    if not allow_replace_tampered and matched and matched[0][1] == "tampered":
        raise DshHookError(DSH_PATCH_EDITED_DETAIL)
    desired = format_dsh_observer_cordis_block(plugin_dir, route_path)
    if install:
        if len(matched) == 1 and matched[0][1] == "exact" and blocks[matched[0][0]].text.strip() == desired.strip():
            return (raw if raw is not None else desired.encode("utf-8")), False
        kept, replaced = [], False
        for idx, blk in enumerate(blocks):
            if idx in managed_idx:
                if not replaced:
                    kept.append(blk.leading_comments + desired + ("\n" if blk.text.endswith("\n\n") else ""))
                    replaced = True
            else:
                kept.append(blk.leading_comments + blk.text)
        body = "".join(kept)
        if not replaced:
            body += ("" if not body or body.endswith("\n") else "\n")
            if body and any(b.kind == "item" for b in blocks) and not body.endswith("\n\n"):
                body += "\n"
            body += desired
        return body.encode("utf-8"), body != orig_text
    if not managed_idx:
        return (raw if raw is not None else b""), False
    out_parts: list[str] = []
    for idx, blk in enumerate(blocks):
        if idx in managed_idx:
            if out_parts and out_parts[-1].endswith("\n\n") and all(j in managed_idx for j in range(idx, len(blocks))):
                out_parts[-1] = out_parts[-1][:-1]
            if blk.leading_comments:
                out_parts.append(blk.leading_comments)
        else:
            out_parts.append(blk.leading_comments + blk.text)
    new_text = "".join(out_parts)
    if not any(b.kind == "item" and i not in managed_idx for i, b in enumerate(blocks)):
        new_text = ((new_text + "\n" if new_text and not new_text.endswith("\n") else new_text) + "[]\n") if (saw_empty_seq or restore_empty_seq) else ("" if not new_text.strip() else new_text)
    else:
        new_text = re.sub(r"\n{3,}", "\n\n", new_text)
    return new_text.encode("utf-8"), new_text != orig_text


def decode_win_subprocess_bytes(raw: bytes) -> str:
    """Decode Windows subprocess stdout/stderr: strict UTF-8 first, falling back to GBK / GB18030."""
    if not raw:
        return ""
    buf = bytes(raw)
    for enc in ("utf-8-sig", "gbk", "gb18030"):
        try:
            return buf.decode(enc)
        except UnicodeDecodeError:
            continue
    return buf.decode("utf-8", errors="replace")


def resolve_windows_system32_tool(tool_name: str, env: dict[str, str] | None = None) -> str:
    """Return absolute `%SystemRoot%\\System32\\<tool_name>` path without trusting CWD/PATH."""
    clean = (tool_name or "").strip()
    if not clean or any(ch in clean for ch in ("/", "\\", ":", "\x00")) or ".." in clean:
        raise ValueError(f"Invalid Windows System32 tool name: {tool_name!r}")
    sys_root = next((v.strip().rstrip("\\/") for k, v in (env if env is not None else os.environ).items() if isinstance(k, str) and k.lower() == "systemroot" and isinstance(v, str) and v.strip()), "")
    if not sys_root:
        sys_root = next((v.strip().rstrip("\\/") for k, v in (env if env is not None else os.environ).items() if isinstance(k, str) and k.lower() == "windir" and isinstance(v, str) and v.strip()), r"C:\Windows")
    return ntpath.normpath(ntpath.join(sys_root, "System32", clean))
