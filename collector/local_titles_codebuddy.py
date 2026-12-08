"""Read-only CodeBuddy metadata lookup from ~/.codebuddy/projects/<slug>/<id>.jsonl."""
from __future__ import annotations

import re
import time
from pathlib import Path

from collector.redactor import extract_prompt_title, sanitize_display_text

_SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.I | re.S)
_OPEN_SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*$", re.I | re.S)
_TEXT_PART_TYPES = frozenset({"input_text", "text"})


def _clean_prompt_text(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    cleaned = _OPEN_SYSTEM_REMINDER_RE.sub("", _SYSTEM_REMINDER_RE.sub("", text))
    return cleaned if cleaned.strip() else None


def _content_text(content: object) -> str | None:
    if isinstance(content, str):
        return _clean_prompt_text(content)
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") in _TEXT_PART_TYPES or item.get("type") is None:
                text = _clean_prompt_text(item.get("text"))
                if text is not None:
                    return text
    return None


def _user_message_text(obj: dict) -> str | None:
    message = obj.get("message") if isinstance(obj.get("message"), dict) else None
    is_user = (
        obj.get("type") == "user"
        or (obj.get("type") == "message" and obj.get("role") == "user")
        or (message is not None and message.get("role") == "user")
    )
    if not is_user:
        return None
    content = obj.get("content")
    if content is None and message is not None:
        content = message.get("content")
    return _content_text(content)


def _extract_codebuddy_jsonl(path: Path) -> tuple[str | None, str | None]:
    from collector.local_titles_extra import _iter_jsonl_dicts

    cwd = ai_title = prompt_text = None
    for obj in _iter_jsonl_dicts(path):
        if cwd is None:
            candidate = obj.get("cwd")
            if isinstance(candidate, str) and candidate.strip():
                cwd = candidate
        if obj.get("type") == "ai-title":
            value = obj.get("aiTitle") or obj.get("title")
            if isinstance(value, str) and value.strip():
                ai_title = value
        if prompt_text is None:
            prompt_text = _user_message_text(obj)
    title = sanitize_display_text(ai_title, max_len=80) if ai_title is not None else None
    if title is None and prompt_text is not None:
        title = extract_prompt_title(prompt_text)
    return title, cwd


def lookup_codebuddy_metadata(
    session_id: str, *, transcript_path: str | Path | None = None, codebuddy_dir: str | Path | None = None,
) -> WorkBuddyLocalMetadata:
    """Best-effort read-only metadata lookup from CodeBuddy's projects JSONL transcripts."""
    from collector.local_titles_extra import (
        WorkBuddyLocalMetadata,
        _LOOKUP_BUDGET_SECONDS,
        _is_safe_id,
        _resolve_with_fallbacks,
        _safe_child,
        _safe_under,
        _scan_projects,
    )

    if not _is_safe_id(session_id):
        return WorkBuddyLocalMetadata()
    base = _resolve_with_fallbacks(
        codebuddy_dir, "AGENT_MONITOR_CODEBUDDY_DIR", ".codebuddy", ("CODEBUDDY_CONFIG_DIR",),
    )
    if base is None or not base.is_dir() or base.is_symlink():
        return WorkBuddyLocalMetadata()
    projects_dir = _safe_child(base, "projects")
    if projects_dir is None or not projects_dir.is_dir():
        return WorkBuddyLocalMetadata()

    safe_tx = _safe_under(projects_dir, transcript_path)
    if safe_tx is not None and safe_tx.is_file():
        title, cwd = _extract_codebuddy_jsonl(safe_tx)
        return WorkBuddyLocalMetadata(title=title, cwd=cwd)

    deadline = time.monotonic() + _LOOKUP_BUDGET_SECONDS

    def probe(project_dir: Path) -> tuple[bool, tuple[str | None, str | None] | None]:
        candidate = _safe_child(project_dir, f"{session_id}.jsonl")
        if candidate is None or not candidate.is_file():
            return False, None
        return True, _extract_codebuddy_jsonl(candidate)

    found, value = _scan_projects(projects_dir, deadline, probe)
    if not found or value is None:
        return WorkBuddyLocalMetadata()
    title, cwd = value
    return WorkBuddyLocalMetadata(title=title, cwd=cwd)
