"""Input identity and display projection for desktop control admissions."""

import hashlib
import json

from collector.redactor import _contains_credential, sanitize_display_text


def action_fingerprint(action: dict) -> bytes:
    """Keep the identity of the original payload across redaction and lease renewal."""
    encoded = json.dumps(action, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).digest()


def redact_action_display(action: dict) -> None:
    if any(_contains_credential(action.get(key, "")) for key in ("action_id", "run_id", "request_id")):
        raise ValueError("Unsafe control action identifier")
    action["source"] = sanitize_display_text(action["source"], max_len=64) or "unknown"
    action["title"] = sanitize_display_text(action["title"], max_len=256) or "Pending action"
    for name, limit in (("summary", 1024), ("detail", 2048), ("project_name", 128), ("tool_name", 128)):
        if name in action:
            safe = sanitize_display_text(action[name], max_len=limit)
            if safe is None:
                del action[name]
            else:
                action[name] = safe
    if "options" in action:
        action["options"] = [safe for option in action["options"]
                             if (safe := sanitize_display_text(option, max_len=256))]
