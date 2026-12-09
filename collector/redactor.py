"""Map private identifiers and select short, sanitized display labels on the Mac."""
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}", re.ASCII)
UNMAPPED_PROJECT = "project-unmapped"
_UNMAPPED_PROJECT = UNMAPPED_PROJECT
_MAX_GIT_META_BYTES = 4096
_MAX_GIT_SEARCH_DEPTH = 32
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# JS treats BOM as whitespace and removes these five control characters after splitting.
_JS_SPACE_DIFF = str.maketrans({"\ufeff": " ", **dict.fromkeys("\x1c\x1d\x1e\x1f\x85", "")})
_CREDENTIAL = re.compile(
    r"sk-[A-Za-z0-9_-]{12,}|(?:Bearer|Authorization\s*:\s*Basic)\s+\S+|gh[pousr]_[A-Za-z0-9]{12,}|"
    r"github_pat_[A-Za-z0-9_]{10,}|"
    r"glpat-[A-Za-z0-9_-]{8,}|(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|npm_[A-Za-z0-9]{12,}|pypi-[A-Za-z0-9_-]{8,}|"
    r"hf_[A-Za-z0-9]{8,}|am[cv]_[\x21-\x7e]{4,}|am[cv]1-[\x21-\x7e]{3,}|"
    r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{2,}(?:\.[A-Za-z0-9_-]{4,})?|"
    r"AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY|"
    r"https?://[^/\s@]+:[^/\s@]+@|"
    r"""(?:api[_-]?key|secret|token|password|passwd)["']?\s*[:=]\s*\S+""", re.I)
# A JSON header can contain whitespace before its first key, changing the usual eyJ prefix.
_JWT_HEADER = re.compile(r"(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{4,})(?=\.[A-Za-z0-9_-]{2,}\.)")
_BASIC_AUTH = re.compile(r"\bBasic\s+([A-Za-z0-9+/]+)", re.I | re.ASCII)
# Reject obvious OS root / home / drive / UNC absolute paths; keep normal slash phrases and file labels readable.
_PRIVATE_PATH = re.compile(
    r"""(?:^|[\s`"'=:(（：\[])(?:/|~[/\\])(?:\S+|$)|[A-Za-z]:[/\\]|\\\\\S|~/\S+|"""
    r"/(?:Users|Volumes|home|private|var|tmp|etc|opt|root|Applications|Library|System|mnt|srv|proc)/")
_TITLE_LINE = re.compile(r"(?:#{1,6}\s+|(?:标题|任务|Title|Task)\s*[:：]\s*)(.+)", re.I)
_TECHNICAL_LINE = re.compile(
    r"^[^\S\r\n]*(?:[$%>]\s|#!|Traceback \(|File \"|at \S+\s*\(|"
    r"(?:def|class|function|import|from|const|let|return|export)\s+\S|"
    r"[A-Za-z_][\w.]*\s*(?:\([^\n]*\)\s*;?\s*$|=(?!=))|"
    r"[\w.-]+[ \t]+--?[\w-]+|"
    r"(?:sudo|bash|sh|zsh|git|curl|wget|rm|ls|cd|cat|echo|python[0-9.]*|pip|npm|npx|"
    r"ssh|docker|kubectl|make|pytest|systemctl|launchctl)(?:\s+|$))", re.M)


def _clean_text(value):
    text = _CONTROLS.sub("", " ".join(value.replace("\ufeff", "").split()))
    return " ".join(text.split())


def _decode_auth_segment(encoded):
    # Node's Buffer decoder ignores an incomplete final sextet and accepts unpadded input.
    if len(encoded) % 4 == 1:
        encoded = encoded[:-1]
    return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))


def _contains_credential(text):
    if _CREDENTIAL.search(text):
        return True
    if any(b":" in _decode_auth_segment(match[1]) for match in _BASIC_AUTH.finditer(text)):
        return True
    for match in _JWT_HEADER.finditer(text):
        header = _decode_auth_segment(match[1]).decode("utf-8", "replace").replace("\ufeff", "").strip()
        if header.startswith("{") and header.endswith("}"):
            return True
    return False


def sanitize_display_text(value, *, max_len):
    if not isinstance(value, str) or max_len < 1:
        return None
    text = _clean_text(value)
    plugin_value = value.translate(_JS_SPACE_DIFF) if text != value else value
    if plugin_value != value and _contains_credential(_clean_text(plugin_value)):
        return None
    if (not text or "`" in text or _contains_credential(text) or _PRIVATE_PATH.search(text)
            or _TECHNICAL_LINE.search(value) or _TECHNICAL_LINE.search(text)
            or re.search(r"[\ud800-\udfff]", text)):
        return None
    if len(text) > max_len:
        return text[:max_len - 1].rstrip() + "…"
    return text


def _safe_home():
    try:
        return Path.home()
    except (OSError, RuntimeError):
        return None


def safe_project_name(cwd, entry=None):
    raw_explicit = entry.get("project_name") if isinstance(entry, dict) else None
    if isinstance(raw_explicit, str) and raw_explicit.strip():
        return sanitize_display_text(raw_explicit, max_len=64)
    if not isinstance(cwd, str) or "://" in cwd or cwd.startswith(("//", "\\\\")):
        return None
    path = PureWindowsPath(cwd) if "\\" in cwd or re.match(r"^[A-Za-z]:", cwd) else Path(cwd)
    home = _safe_home()
    if (not path.name or path.name.startswith("~") or path.name in (".", "..")
            or cwd.rstrip("/\\").endswith(("/.", "\\."))
            or ".." in path.parts or (home is not None and path == home)
            or re.fullmatch(r"(?:/Users|/home|[A-Za-z]:/Users)/[^/]+", path.as_posix(), re.I)):
        return None
    return sanitize_display_text(path.name, max_len=64)


def extract_prompt_title(prompt):
    if not isinstance(prompt, str) or _contains_credential(_clean_text(prompt)):
        return None
    for line in prompt.splitlines():
        if line.strip():
            match = _TITLE_LINE.fullmatch(line.strip())
            return sanitize_display_text(match[1], max_len=80) if match else None
    return None


def alias(kind, *values):
    if any(not isinstance(v, str) or not v for v in values):
        raise ValueError("Missing source identifier")
    encoded = json.dumps([kind, *values], ensure_ascii=True).encode()
    return f"{kind}-{hashlib.sha256(encoded).hexdigest()[:32]}"


def public_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("Invalid configured public ID")
    return value


@dataclass(frozen=True)
class GitWorktreeInfo:
    main_repo: str
    worktree_root: str
    worktree_id: str
    default_project_name: str | None


def _read_regular_text(path, limit=_MAX_GIT_META_BYTES):
    """Read a small regular non-symlink file safely, returning (text, stat_result) or (None, None)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None, None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None, None
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(limit + 1)
    except OSError:
        return None, None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > limit:
        return None, None
    try:
        return raw.decode("utf-8"), st
    except UnicodeDecodeError:
        return None, None


def _single_line(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) != 1 or "\x00" in lines[0]:
        return None
    return lines[0]


def _safe_worktree_id(worktree_root):
    name = worktree_root.name
    cleaned = sanitize_display_text(name, max_len=96)
    if cleaned and cleaned == name and ID.fullmatch(name):
        return name
    return alias("wt", str(worktree_root))


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _dir_inode(path):
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino) if stat.S_ISDIR(st.st_mode) else None
    except (OSError, ValueError):
        return None


def _same_dir(a, b):
    ia = _dir_inode(a)
    ib = _dir_inode(b)
    return ia is not None and ia == ib


def _resolve_non_symlink_dir(candidate):
    try:
        st = os.lstat(candidate)
        if not stat.S_ISDIR(st.st_mode):
            return None
        return candidate.resolve(strict=True)
    except (OSError, ValueError):
        return None


def resolve_git_worktree(cwd):
    """Pure read-only detection of standard Git linked worktrees without spawning git."""
    if (not isinstance(cwd, str) or not cwd.startswith("/") or cwd.startswith("//")
            or "://" in cwd or "\\" in cwd or "\x00" in cwd):
        return None
    start = Path(cwd)
    if ".." in start.parts:
        return None
    home = _safe_home()
    home_inode = _dir_inode(home) if home is not None else None

    cur = start
    worktree_root = None
    dot_git = None
    for _ in range(_MAX_GIT_SEARCH_DEPTH):
        try:
            cur_st = os.lstat(cur)
        except (OSError, ValueError):
            return None
        if not stat.S_ISDIR(cur_st.st_mode):
            return None
        if cur == cur.parent:
            return None
        if home_inode is not None and (cur_st.st_dev, cur_st.st_ino) == home_inode:
            return None
        candidate = cur / ".git"
        try:
            git_st = os.lstat(candidate)
        except FileNotFoundError:
            cur = cur.parent
            continue
        except (OSError, ValueError):
            return None
        if stat.S_ISLNK(git_st.st_mode) or stat.S_ISDIR(git_st.st_mode):
            return None
        if not stat.S_ISREG(git_st.st_mode):
            return None
        try:
            worktree_root = cur.resolve(strict=True)
        except (OSError, ValueError):
            return None
        dot_git = worktree_root / ".git"
        break
    else:
        return None

    git_text, dot_st = _read_regular_text(dot_git)
    if git_text is None:
        return None
    git_line = _single_line(git_text)
    if not git_line or not git_line.startswith("gitdir:"):
        return None
    raw_gitdir = git_line[len("gitdir:"):].strip()
    if not raw_gitdir or "\x00" in raw_gitdir:
        return None
    gitdir_path = Path(raw_gitdir)
    if not gitdir_path.is_absolute():
        gitdir_path = worktree_root / gitdir_path
    gitdir_resolved = _resolve_non_symlink_dir(gitdir_path)
    if gitdir_resolved is None:
        return None

    common_text, _ = _read_regular_text(gitdir_resolved / "commondir")
    if common_text is None:
        return None
    raw_common = _single_line(common_text)
    if not raw_common:
        return None
    common_path = Path(raw_common)
    if not common_path.is_absolute():
        common_path = gitdir_resolved / common_path
    common_resolved = _resolve_non_symlink_dir(common_path)
    if common_resolved is None:
        return None

    worktrees_dir = _resolve_non_symlink_dir(common_resolved / "worktrees")
    if worktrees_dir is None or not _same_dir(gitdir_resolved.parent, worktrees_dir):
        return None
    head_text, _ = _read_regular_text(common_resolved / "HEAD")
    if head_text is None or _single_line(head_text) is None:
        return None

    # Verify bidirectional linkage so arbitrary or hard-linked .git files cannot claim another repo.
    back_text, _ = _read_regular_text(gitdir_resolved / "gitdir")
    if back_text is None:
        return None
    raw_back = _single_line(back_text)
    if not raw_back:
        return None
    back_path = Path(raw_back)
    if not back_path.is_absolute():
        back_path = gitdir_resolved / back_path
    try:
        back_st = os.lstat(back_path)
        if not stat.S_ISREG(back_st.st_mode):
            return None
        back_parent = back_path.resolve(strict=True).parent
        if ((back_st.st_dev, back_st.st_ino) != (dot_st.st_dev, dot_st.st_ino)
                or back_path.name.lower() != ".git"
                or not _same_dir(back_parent, worktree_root)):
            return None
    except (OSError, ValueError):
        return None
    canonical_wt_root = back_parent

    if common_resolved.name == ".git":
        main_repo = common_resolved.parent
        main_inode = _dir_inode(main_repo)
        if main_repo == main_repo.parent or (home_inode is not None and main_inode == home_inode):
            return None
        default_name = safe_project_name(str(main_repo))
    elif common_resolved.name.endswith(".git") and len(common_resolved.name) > 4:
        main_repo = common_resolved
        if home_inode is not None and _dir_inode(common_resolved) == home_inode:
            return None
        stem = common_resolved.name[:-4]
        if not stem or stem in (".", "..") or stem.startswith("~") or "/" in stem or "\\" in stem:
            default_name = None
        else:
            default_name = safe_project_name(str(common_resolved.parent / stem))
    else:
        return None

    return GitWorktreeInfo(
        main_repo=str(main_repo),
        worktree_root=str(canonical_wt_root),
        worktree_id=_safe_worktree_id(canonical_wt_root),
        default_project_name=default_name,
    )


class Redactor:
    """Config values are operator-reviewed public labels. Keys stay local."""

    def __init__(self, config=None):
        self.config = config if isinstance(config, dict) else {}
        self._workspace_inodes = None

    @classmethod
    def load(cls, filename):
        return cls(json.loads(Path(filename).read_bytes()))

    def _build_workspace_inodes(self):
        if self._workspace_inodes is not None:
            return self._workspace_inodes
        mapping = {}
        workspaces = _as_dict(self.config.get("workspaces"))
        for key, value in workspaces.items():
            if not isinstance(key, str) or not key.startswith("/") or "\x00" in key or not isinstance(value, dict):
                continue
            inode = _dir_inode(key)
            if inode is not None and inode not in mapping:
                mapping[inode] = value
        self._workspace_inodes = mapping
        return mapping

    def _workspace_entry(self, path, *, match_resolved=False):
        if not isinstance(path, str) or not path or "\x00" in path:
            return None
        workspaces = _as_dict(self.config.get("workspaces"))
        entry = workspaces.get(path)
        if isinstance(entry, dict):
            return entry
        stripped = path.rstrip("/")
        if stripped and stripped != path:
            entry = workspaces.get(stripped)
            if isinstance(entry, dict):
                return entry
        if match_resolved and workspaces:
            inode = _dir_inode(path)
            if inode is not None:
                entry = self._build_workspace_inodes().get(inode)
                if isinstance(entry, dict):
                    return entry
        return None

    def _workspace_layers(self, cwd):
        cwd_entry = self._workspace_entry(cwd, match_resolved=True)
        wt = resolve_git_worktree(cwd)
        if wt is None:
            return cwd_entry or {}, None, {}, {}
        wt_entry = self._workspace_entry(wt.worktree_root, match_resolved=True) or {}
        main_entry = self._workspace_entry(wt.main_repo, match_resolved=True) or {}
        return cwd_entry or {}, wt, wt_entry, main_entry

    def _workspace_from_layers(self, layers):
        cwd_entry, wt, wt_entry, main_entry = layers
        project = (cwd_entry.get("project_id") or wt_entry.get("project_id")
                   or main_entry.get("project_id") or _UNMAPPED_PROJECT)
        worktree = (cwd_entry.get("worktree_id") or wt_entry.get("worktree_id")
                    or (wt.worktree_id if wt is not None else None))
        return (public_id(project), public_id(worktree) if worktree else None)

    def _project_name_from_layers(self, cwd, layers, *, project_id=None):
        cwd_entry, wt, wt_entry, main_entry = layers
        aliases = _as_dict(_as_dict(self.config.get("aliases")).get("project_names"))
        mapped = None
        for candidate_pid in (project_id, cwd_entry.get("project_id"),
                              wt_entry.get("project_id"), main_entry.get("project_id")):
            if not isinstance(candidate_pid, str) or not candidate_pid or candidate_pid == _UNMAPPED_PROJECT:
                continue
            val = aliases.get(candidate_pid)
            if isinstance(val, str) and val.strip():
                mapped = val
                break
        for raw in (cwd_entry.get("project_name"), wt_entry.get("project_name"),
                    main_entry.get("project_name"), mapped):
            if isinstance(raw, str) and raw.strip():
                return sanitize_display_text(raw, max_len=64)
        if wt is not None:
            return wt.default_project_name
        return safe_project_name(cwd)

    def workspace(self, cwd):
        return self._workspace_from_layers(self._workspace_layers(cwd))

    def project_name(self, cwd, *, project_id=None):
        return self._project_name_from_layers(cwd, self._workspace_layers(cwd), project_id=project_id)

    def label(self, kind, value):
        mapped = _as_dict(_as_dict(self.config.get("aliases")).get(kind)).get(value)
        return public_id(mapped) if mapped is not None else alias(kind, value)

    def codex_source(self, session):
        source = _as_dict(self.config.get("codex_sessions")).get(session)
        return source if source in ("codex_cli", "codex_desktop") else None

    def _independent_from_workspace(self, source, session, project, worktree):
        return dict(source=source, project_id=project, worktree_id=worktree,
                    task_id=None, task_id_confirmed=False, parent_run_id=None,
                    run_id=alias("run", source, session), session_id=alias("session", session),
                    capabilities=dict(approval_wait="unknown" if source == "antigravity" else "supported",
                                      parent_relation="unknown"))

    def independent(self, source, session, cwd):
        project, worktree = self.workspace(cwd)
        return self._independent_from_workspace(source, session, project, worktree)

    def independent_with_project_name(self, source, session, cwd):
        layers = self._workspace_layers(cwd)
        project, worktree = self._workspace_from_layers(layers)
        identity = self._independent_from_workspace(source, session, project, worktree)
        return identity, self._project_name_from_layers(cwd, layers, project_id=project)
