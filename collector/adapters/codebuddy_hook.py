"""CodeBuddy read-only hook observation layered on the WorkBuddy adapter."""
from __future__ import annotations

from collector.activity import classify_tool_activity
from collector.local_titles_codebuddy import lookup_codebuddy_metadata
from collector.adapters.workbuddy_hook import observe as _observe_workbuddy
from collector.adapters.workbuddy_hook import tool_error

CODEBUDDY_SOURCE = "codebuddy"


def observe(
    record, redactor, queue, *, activity_classifier=classify_tool_activity, title_lookup=None, metadata_lookup=None,
):
    """Map one CodeBuddy hook stdin JSON object to a redacted V1 read-only observation."""
    if metadata_lookup is None and title_lookup is None:
        transcript = (
            record.get("transcript_path") or record.get("transcriptPath") if isinstance(record, dict) else None
        )
        metadata_lookup = lambda sid: lookup_codebuddy_metadata(sid, transcript_path=transcript)  # noqa: E731
    return _observe_workbuddy(
        record, redactor, queue, activity_classifier=activity_classifier,
        title_lookup=title_lookup, metadata_lookup=metadata_lookup, source=CODEBUDDY_SOURCE,
    )
