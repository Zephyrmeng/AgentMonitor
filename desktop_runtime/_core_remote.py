"""Validate a remote V1 connection without ingesting any observations."""
import httpx

from collector.sender import validate_endpoint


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
    return url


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
