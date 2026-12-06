"""Remote V1 validation, profile upsert/delete, and read-only QR URI generation."""
from dataclasses import asdict, replace
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from collector.pairing import build_pairing_uri
from collector.sender import validate_endpoint

from ._core_ipc import IPCError
from .pairing_uri import valid_name
from .profiles import Profile


def remote_origin(endpoint: str) -> str:
    url = validate_endpoint(endpoint)
    scheme = url.scheme.lower()
    host = (url.hostname or "").lower()
    host_display = f"[{host}]" if ":" in host else host
    port = url.port
    port_suffix = "" if port is None or port == (443 if scheme == "https" else 80) else f":{port}"
    prefix = url.path.removesuffix("/api/v1/events").rstrip("/")
    return f"{scheme}://{host_display}{port_suffix}{prefix}"


def canonical_events_url(endpoint: str) -> str:
    return f"{remote_origin(endpoint)}/api/v1/events"


def remote_configuration(endpoint, writer, viewer):
    url = validate_endpoint(endpoint)
    if url.path in ("", "/"):
        url = url._replace(path="/api/v1/events")
    elif not url.path.endswith("/api/v1/events"):
        raise ValueError("Provide a relay origin or its /api/v1/events URL.")
    if (not _token(writer) or writer.lower().startswith(("amv_", "amv1-"))
            or (viewer is not None and (not _token(viewer) or viewer == writer
                                        or viewer.lower().startswith(("amc_", "amc1-"))))):
        raise ValueError("Provide distinct collector and read-only viewer credentials.")
    return urlsplit(f"{remote_origin(url.geturl())}/api/v1/events")


def _token(token):
    return isinstance(token, str) and 0 < len(token) <= 4096 and all(33 <= ord(c) <= 126 for c in token)


async def probe_remote(url, writer, viewer):
    try:
        async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
            # V1 checks the credential before rejecting a deliberately empty batch.
            # No observations are sent and no remote state can be created by this batch.
            response = await client.post(url.geturl(), json={"events": []},
                                         headers={"Authorization": "Bearer " + writer})
            if response.status_code != 422:
                return "The relay did not accept the collector credential for V1 events."
            if viewer is not None:
                snapshot = url._replace(path=url.path.removesuffix("/events") + "/snapshot")
                async with client.stream("GET", snapshot.geturl(),
                                         headers={"Authorization": "Bearer " + viewer}) as response:
                    if response.status_code != 200:
                        return "The relay did not accept the viewer credential."
    except (httpx.HTTPError, ValueError):
        return "Could not reach the relay. Verify the endpoint and HTTPS configuration."
    return None


def serialize_profiles(core):
    labels = core.settings.get("profile_labels", {})
    items = []
    for item in core.store.list_profiles():
        record = asdict(item)
        if item.mode == "remote":
            origin = remote_origin(item.endpoint)
            host = (urlsplit(origin).hostname or "")[:40]
            viewer = core.secret_store.load(f"viewer-{item.profile_id}")
            record.update(endpoint=origin, label=labels.get(item.profile_id) or host or None,
                          has_viewer_token=bool(viewer))
        else:
            record.update(label=labels.get(item.profile_id), has_viewer_token=False)
        items.append(record)
    return {"active_profile_id": core.selected.profile_id, "profiles": items}


def _same_remote_endpoint(saved_endpoint, target_events_url):
    try:
        return canonical_events_url(saved_endpoint) == target_events_url
    except ValueError:
        return False


async def upsert_remote_profile(core, endpoint, write_token, viewer_token=None, label=None, test_only=False):
    clean_label = label.strip() if isinstance(label, str) else None
    if label is not None and clean_label == "":
        clean_label = None
    url = remote_configuration(endpoint, write_token, viewer_token)
    resolved_label = clean_label if clean_label is not None else (url.hostname or "")[:40]
    if not valid_name(resolved_label):
        raise ValueError("Use a profile label between 1 and 40 characters.")
    error = await probe_remote(url, write_token, viewer_token)
    if error:
        return {"ok": False, "profile_id": None, "detail": error}
    if test_only:
        return {"ok": True, "profile_id": None, "detail": "Remote relay credentials verified."}

    target_url = url.geturl()
    existing = next((item for item in core.store.list_profiles()
                     if item.mode == "remote" and _same_remote_endpoint(item.endpoint, target_url)), None)
    original_labels = dict(core.settings.get("profile_labels", {}))
    if existing is not None:
        profile_id = existing.profile_id
        collector_ref = existing.cred_ref or f"collector-{profile_id}"
        viewer_ref = f"viewer-{profile_id}"
        old_collector = core.secret_store.load(collector_ref)
        old_viewer = core.secret_store.load(viewer_ref)
        profile = replace(existing, cred_ref=collector_ref)
        try:
            core.secret_store.store(collector_ref, write_token)
            if viewer_token is not None:
                core.secret_store.store(viewer_ref, viewer_token)
            core._save_settings(profile_labels={**original_labels, profile_id: resolved_label})
            core.store.save(profile)
        except Exception:
            if old_collector is not None:
                core.secret_store.store(collector_ref, old_collector)
            else:
                core.secret_store.delete(collector_ref)
            if viewer_token is not None:
                if old_viewer is not None:
                    core.secret_store.store(viewer_ref, old_viewer)
                else:
                    core.secret_store.delete(viewer_ref)
            if core.settings.get("profile_labels") != original_labels:
                core._save_settings(profile_labels=original_labels)
            raise
        if core.monitoring and core.selected.profile_id == profile_id:
            await core.controller.stop()
            await core._activate(profile)
        return {"ok": True, "profile_id": profile_id, "updated": True, "detail": "Remote profile updated."}

    profile_id = str(uuid4())
    collector_ref, viewer_ref = f"collector-{profile_id}", f"viewer-{profile_id}"
    profile = Profile(profile_id, "remote", endpoint=target_url, cred_ref=collector_ref)
    try:
        core.secret_store.store(collector_ref, write_token)
        if viewer_token is not None:
            core.secret_store.store(viewer_ref, viewer_token)
        core._save_settings(profile_labels={**original_labels, profile_id: resolved_label})
        core.store.save(profile)
    except Exception:
        core.secret_store.delete(collector_ref)
        if viewer_token is not None:
            core.secret_store.delete(viewer_ref)
        if core.settings.get("profile_labels") != original_labels:
            core._save_settings(profile_labels=original_labels)
        raise
    return {"ok": True, "profile_id": profile_id, "updated": False, "detail": "Remote profile saved."}


async def delete_remote_profile(core, profile_id):
    profile = next((item for item in core.store.list_profiles() if item.profile_id == profile_id), None)
    if profile is None:
        raise IPCError(404, "profile_not_found", "This profile was not found.",
                       "Refresh connection profiles.", False)
    if profile.mode == "lan" or profile_id == core.settings.get("lan_profile_id"):
        raise IPCError(409, "cannot_delete_lan", "The built-in LAN profile cannot be deleted.",
                       "Keep the LAN profile available.", False)
    if (core.settings.get("active_profile_id") == profile_id
            or core.controller.state.active_profile_id == profile_id):
        if core.monitoring:
            await core.monitor_stop()
        await core.switch_profile(core.settings["lan_profile_id"])
    core.store.delete(profile_id)
    if profile.cred_ref:
        core.secret_store.delete(profile.cred_ref)
    core.secret_store.delete(f"collector-{profile_id}")
    core.secret_store.delete(f"viewer-{profile_id}")
    labels = dict(core.settings.get("profile_labels", {}))
    if labels.pop(profile_id, None) is not None:
        core._save_settings(profile_labels=labels)
    return {"deleted": True, "profile_id": profile_id,
            "active_profile_id": core.selected.profile_id, "mode": core.selected.mode}


def build_remote_profile_qr(core, profile_id):
    profile = next((item for item in core.store.list_profiles() if item.profile_id == profile_id), None)
    if profile is None:
        raise IPCError(404, "profile_not_found", "This profile was not found.",
                       "Refresh connection profiles.", False)
    if profile.mode != "remote":
        raise IPCError(409, "not_remote_profile", "Remote QR is only supported for remote relay profiles.",
                       "Select a remote relay profile.", False)
    viewer_token = core.secret_store.load(f"viewer-{profile_id}")
    if not viewer_token:
        raise IPCError(409, "viewer_token_missing",
                       "No read-only viewer credential is saved for this remote relay.",
                       "Save a read-only viewer token in Settings first.", False)
    try:
        origin = remote_origin(profile.endpoint)
        host = (urlsplit(origin).hostname or "")[:40]
        qr_label = core.settings.get("profile_labels", {}).get(profile_id) or host or core.display_name
        uri = build_pairing_uri(origin, viewer_token, label=qr_label)
    except ValueError:
        raise IPCError(409, "invalid_remote_qr",
                       "Saved remote URL or viewer credential cannot form a read-only QR code.",
                       "Update the remote endpoint and viewer token in Settings.", False) from None
    return {"uri": uri, "origin": origin, "label": qr_label}
