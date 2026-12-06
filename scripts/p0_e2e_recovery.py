"""Relay restart, cursor recovery, offline delivery and link-health scenarios."""
from contextlib import nullcontext
import json
import shutil
import time

from collector.outbox import Outbox, now_utc
from collector.sender import Sender
from scripts.p0_e2e_lab import authorization, check, emit, ms, payload, quiet
from shared.protocol import link_health


def restart(lab, phone):
    with lab.ws() as ws:
        phone.read(ws)
        emit(lab, "run.started", payload())
        lab.drain()
        phone.read(ws)
        before = phone.local
    history = lab.get("events")["events"]
    lab.stop()
    backlog = [emit(lab, k, payload(request_id="wait" if k == "approval.requested" else None))
               for k in ("tool.started", "tool.finished", "approval.requested")]
    failures, _ = lab.queue.retry_state()
    check(lab.sender.tick() is False, "offline send unexpectedly succeeded")
    failed_count, deadline = lab.queue.retry_state()
    check(failed_count == failures + 1 and lab.queue.peek() == backlog[0], "offline FIFO/retry")
    lab.start()
    with lab.ws() as ws:
        phone.read(ws)
        after = phone.local
        check(after["snapshot_version"] > before["snapshot_version"] and after["runs"] == before["runs"]
              and after["cursor_seq"] == before["cursor_seq"] and lab.get("events")["events"] == history,
              "restart did not rebuild original timeline and projection")
        time.sleep(max(0, deadline - time.time()))
        lab.drain()
        frame = phone.read(ws)
        check(frame.get("alert_event") == backlog[-1] and phone.local["summary"]["pending_attention_count"] == 1,
              "missing recovered approval")
        cursor = phone.local["cursor_seq"]
        response = lab.http.post("/api/v1/events", headers=authorization(lab.writer), json=backlog[-1])
        response.raise_for_status()
        duplicate, = response.json()["results"]
        check(duplicate["duplicate"] is True and duplicate["should_alert"] is False and
              duplicate["cursor_seq"] == cursor, "duplicate acknowledged as new")
        quiet(ws)
        records = lab.get(f"events?after_cursor={before['cursor_seq']}")["events"]
        check([r["event"] for r in records] == backlog and len(phone.alerts) == 1 and
              lab.queue.peek() is None and lab.queue.retry_state()[0] == 0, "retry lost or duplicated data")
    return dict(version_before=before["snapshot_version"], version_after_restart=after["snapshot_version"],
                cursor_before=before["cursor_seq"], cursor_rebuilt=after["cursor_seq"], cursor_after=cursor,
                failures_before=failures, failures_offline=failed_count, failures_after=0,
                backlog=len(backlog), duplicate=duplicate["duplicate"], duplicate_should_alert=False, alerts=1)


def reconnect(lab, phone):
    emit(lab, "run.started", payload())
    lab.drain()
    with lab.ws() as ws:
        first = phone.read(ws)["snapshot"]
        old = phone.local
    disconnected = {**old, "link_health": link_health(now_utc(), old["mac_last_seen_at"], relay_connected=False)}
    phone.local = disconnected
    check(disconnected["link_health"] == "relay_disconnected" and
          {**disconnected, "link_health": old["link_health"]} == old, "disconnect mutated cached state")
    binding = payload(request_id="offline-request")
    request = emit(lab, "approval.requested", binding)
    lab.drain()
    # A separate observer confirms the transient wait while the phone is disconnected.
    active = lab.get("snapshot")
    check(active["summary"]["pending_attention_count"] == 1 and
          active["pending_items"][0]["request_id"] == binding["request_id"], "offline approval never opened")
    events = [request, emit(lab, "approval.resolved", binding)]
    lab.drain()
    check(phone.local is disconnected, "disconnected cache changed")
    remote = lab.get("snapshot")
    current = phone.install(remote)
    check(current["snapshot_version"] > old["snapshot_version"] and current["pending_items"] == []
          and current["cursor_seq"] == old["cursor_seq"] + 2, "HTTP reconnect authority")
    for stale in (first, remote):
        check(phone.install(stale) is current and phone.local["received_at"] == current["received_at"],
              "stale/equal version changed receipt")
    with lab.ws(old["cursor_seq"]) as ws:
        replay = phone.read(ws)
        check(replay["type"] == "replay_events" and replay["should_alert"] is False and
              [r["event"] for r in replay["events"]] == events and
              all(r["is_replay"] is True and r["should_alert"] is False for r in replay["events"]),
              "expired offline request did not replay silently")
        frame = phone.read(ws)
        check(frame["type"] == "snapshot" and phone.local["summary"]["pending_attention_count"] == 0 and
              phone.runs()["sample"]["work_state"] == "running", "reconnect restored expired request")
        ws_version = phone.local["snapshot_version"]
        phone.verify_silent_updates(ws)
        check(not phone.alerts, "reconnect generated live alert")
    return dict(cursor_before=old["cursor_seq"], version_before=old["snapshot_version"],
                received_before=old["received_at"], offline_health=disconnected["link_health"],
                cursor_http=current["cursor_seq"], version_http=current["snapshot_version"],
                received_http=current["received_at"], version_ws=ws_version,
                rejected_versions=[first["snapshot_version"], remote["snapshot_version"]],
                pending_while_offline=1, replayed=len(events), pending_after=0, alerts=0)


def acked_wait_case(lab, phone, prior_kind, *, legacy=None, switch=False):
    lab.configure_sender(batch_size=1)
    run = prior_kind + ("-legacy" if legacy else "") + ("-switch" if switch else "")
    identity = payload(run, request_id="A")
    prior = emit(lab, prior_kind, identity)
    lab.drain()
    approval = emit(lab, "approval.requested", identity)
    if prior_kind == "activity.confirmed":
        check(lab.queue.enqueue(prior), "duplicate did not enter FIFO")
        backlog = [approval, prior]
        expected = [approval]
    else:
        reply = emit(lab, "reply.requested", identity)
        confirm = emit(lab, "activity.confirmed", identity)
        backlog = [approval, reply, confirm]
        expected = [approval, reply] if switch else []

    if legacy:
        # Recreate the on-disk schema at the handoff, including what that
        # generation actually retained about the already-acknowledged event.
        with lab.queue.transaction():
            lab.queue.db.execute("DROP TRIGGER revalidate_queue_edit")
            lab.queue.db.execute("ALTER TABLE queue DROP COLUMN validated_v1")
            lab.queue.db.execute("DROP TABLE in_flight")
            lab.queue.db.execute("DROP TABLE quarantined_queue")
            if legacy == "delivered_waits":
                lab.queue.db.execute("CREATE TABLE IF NOT EXISTS delivered_waits(id TEXT PRIMARY KEY, run TEXT, body TEXT)")
            else:
                lab.queue.db.execute("CREATE TABLE acked_events(position INTEGER PRIMARY KEY, id TEXT UNIQUE, body TEXT)")
                lab.queue.db.execute("INSERT INTO acked_events(id,body) VALUES(?,?)",
                                     (prior["event_id"], json.dumps(prior)))
    if switch:
        old = lab.get("snapshot")["authority_id"]
        lab.stop()
        (lab.folder / "relay.sqlite").rename(lab.folder / "previous-relay.sqlite")
        lab.start()
        check(lab.get("snapshot")["authority_id"] != old, "authority did not change")
        phone.local = None

    with (Outbox(lab.folder / "outbox.sqlite") if legacy else nullcontext(lab.queue)) as queue, lab.ws() as ws:
        phone.read(ws)
        start = len(phone.alerts)
        sender = Sender(queue, lab.sender.post, batch_size=1)
        sender.next_heartbeat = float("inf")
        for _ in backlog:
            check(sender.tick(), "sender did not advance FIFO")
        check(queue.peek() is None, "unexpected backlog")
        latest = lab.get("snapshot")
        while phone.local["cursor_seq"] < latest["cursor_seq"] or len(phone.alerts) - start < len(expected):
            phone.read(ws)
        quiet(ws)
        check(phone.alerts[start:] == [e["event_id"] for e in expected], "incorrect cross-batch critical frames")
        states = {"approval.requested": "approval_requested", "reply.requested": "awaiting_reply"}
        pending = latest["pending_items"]
        keys = ("run_id", "session_id", "turn_id", "request_id")
        check([tuple(p[k] for k in keys) + (p["work_state"],) for p in pending] ==
              [tuple(e["payload"][k] for k in keys) + (states[e["event_type"]],) for e in expected]
              and phone.local["pending_items"] == latest["pending_items"], "incorrect cross-batch waits")
        history = [r["event"] for r in lab.get("events")["events"]]
        check(all(e in history for e in backlog) and (prior in history) != switch, "unexpected wire history")
        result = dict(batch_size=1, alerts=len(phone.alerts) - start, pending=len(pending))
        # The next case shares this authority and must start with zero pending items.
        for event in expected:
            kind = "approval.resolved" if event["event_type"] == "approval.requested" else "reply.received"
            queue.emit(kind, event["payload"])
        while queue.peek():
            check(sender.tick(), "cleanup did not advance FIFO")
        return result


def offline_waits(lab, phone):
    cases = {}
    for name, size, requests, resolved in (
        ("closed_one_batch", 64, ("A",), ("A",)),
        ("closed_across_batches", 1, ("A",), ("A",)),
        ("still_open", 64, ("B",), ()),
        ("mixed", 64, ("A", "B"), ("A",)),
    ):
        lab.stop()
        lab.configure_sender(size)
        ids = {key: emit(lab, "approval.requested", payload(name, request_id=key))["event_id"]
               for key in requests}
        check(not lab.sender.tick(), "offline batch did not enter backoff")
        for key in resolved:
            emit(lab, "approval.resolved", payload(name, request_id=key))
        lab.start()
        with lab.ws() as ws:
            phone.read(ws)
            start = len(phone.alerts)
            time.sleep(max(0, lab.queue.retry_state()[1] - time.time()))
            lab.drain()
            latest = lab.get("snapshot")
            while phone.local["cursor_seq"] < latest["cursor_seq"]:
                phone.read(ws)
            quiet(ws)
            pending = [key for key in requests if key not in resolved]
            check(phone.alerts[start:] == [ids[key] for key in pending], "wrong recovered live alerts")
            check([i["request_id"] for i in phone.local["pending_items"]] == pending,
                  "wrong recovered pending bindings")
            cases[name] = dict(batch_size=size, alerts=len(phone.alerts) - start, pending=len(pending))
            for key in pending:
                emit(lab, "approval.resolved", payload(name, request_id=key))
            if pending:
                lab.drain()
                phone.read(ws)
    cases["acked_reply_first"] = acked_wait_case(lab, phone, "reply.received")
    cases["acked_confirmation_duplicate"] = acked_wait_case(lab, phone, "activity.confirmed")
    cases["legacy_reply_first"] = acked_wait_case(lab, phone, "reply.received", legacy="delivered_waits")
    cases["legacy_confirmation_duplicate"] = acked_wait_case(lab, phone, "activity.confirmed", legacy="delivered_waits")
    cases["empty_authority"] = acked_wait_case(lab, phone, "reply.received", legacy="acked_events", switch=True)
    return cases


def lost_response(lab, phone):
    path = lab.folder / "outbox.sqlite"
    in_flight = emit(lab, "tool.started", payload("in-flight"))
    victim = emit(lab, "collector.heartbeat", {"status": "alive"})
    attempts = []
    now = [0]
    with lab.ws() as ws:
        phone.read(ws)
        def post(body):
            attempts.append(body)
            status = lab.sender.post(body)
            check(status == 200, "relay did not commit")
            if len(attempts) == 1:
                with Outbox(path, max_queue_size=2) as writer:
                    wait = writer.emit("approval.requested", payload("in-flight", request_id="A"))
                    check(wait and writer.stats()["evicted_normal"] == 1, "pressure did not evict")
                    check(writer.peek() == in_flight, "in-flight event evicted")
                    check(not writer.emit("reply.requested", wait["payload"]), "protected prefix evicted")
                raise ConnectionResetError("lost response")
            return status

        sender = Sender(lab.queue, post, batch_size=1, clock=lambda: now[0])
        sender.next_heartbeat = float("inf")
        check(not sender.tick() and not sender.tick() and len(attempts) == 1, "missing backoff")
        now[0] = 1
        with Outbox(path) as restarted:
            sender = Sender(restarted, post, batch_size=1, clock=lambda: now[0])
            sender.next_heartbeat = float("inf")
            check(sender.tick() and sender.tick() and restarted.peek() is None, "retry failed")
        check(attempts[:2] == [{"events": [in_flight], "drain_more": True}] * 2, "changed retry")
        wait, = attempts[2]["events"]
        while not phone.alerts:
            phone.read(ws)
        quiet(ws)
        history = [r["event"] for r in lab.get("events")["events"]]
        check(history.count(in_flight) == history.count(wait) == 1 and victim not in history, "wrong history")
        check(phone.alerts == [wait["event_id"]] and phone.local["pending_items"] == lab.get("snapshot")["pending_items"]
              and len(phone.local["pending_items"]) == 1, "incorrect recovered projection")
    return dict(post_attempts=len(attempts), evicted=1, alerts=1, pending=1)


def abandoned_drain(lab, phone):
    lab.stop()
    lab.defer_seconds = 0.6
    lab.start()
    lab.configure_sender(batch_size=1)
    lab.sender.next_heartbeat = float("inf")
    wait = emit(lab, "approval.requested", payload("abandoned", request_id="A"))
    tail = emit(lab, "collector.heartbeat", {"status": "alive"})
    with lab.ws() as ws:
        phone.read(ws)
        check(lab.sender.tick() and lab.queue.peek() == tail, "sender did not stop between batches")
        normal = phone.read(ws)
        check(normal["type"] == "snapshot_update" and not phone.alerts, "premature wait alert")
        frame = phone.read(ws)
        check(frame.get("alert_event") == wait and frame["snapshot"]["snapshot_version"] >
              normal["snapshot"]["snapshot_version"], "timeout did not deliver installable wait alert")
        elapsed = ms(frame["server_received_at"], frame["server_broadcast_at"])
        check(lab.defer_seconds * 1000 <= elapsed < lab.defer_seconds * 1000 + 250, "wrong timeout")
        quiet(ws)
        lab.drain()
        phone.read(ws)
        quiet(ws)
        check(phone.alerts == [wait["event_id"]] and len(phone.local["pending_items"]) == 1, "duplicate alert")
    return dict(timeout_ms=lab.defer_seconds * 1000, elapsed_ms=elapsed, alerts=1, pending=1)


def authority_paging(lab, phone):
    db = lab.folder / "relay.sqlite"
    backup = lab.folder / "old.sqlite"
    auth = phone.local["authority_id"]
    lab.stop()
    shutil.copyfile(db, backup)
    lab.start()
    for _ in range(205):
        emit(lab, "collector.heartbeat", {"status": "alive"})
    lab.drain()
    cached = phone.refresh()
    tail = lab.get(f"events?tail=true&limit=5&authority_id={auth}")
    end = cached["cursor_seq"]
    check(tail["cursor_valid"] and not tail["has_more"] and tail["page_last_cursor"] == end
          and [r["cursor_seq"] for r in tail["events"]] == list(range(end - 4, end + 1)), "wrong cold tail")
    cursor, sizes = 0, []
    while cursor < end:
        page = lab.get(f"events?after_cursor={cursor}&authority_id={auth}")
        last = page["page_last_cursor"]
        check(page["cursor_valid"] and not page["reset_required"] and page["cursor_seq"] == end
              and cursor < last <= end and page["has_more"] == (last < end)
              and [r["cursor_seq"] for r in page["events"]] == list(range(cursor + 1, last + 1)),
              "history page skipped a cursor")
        sizes.append(len(page["events"]))
        cursor = last
    check(sizes == [100, 100, 6], "unexpected default pages")
    for reason in ("cursor_ahead", "authority_mismatch"):
        lab.stop()
        if reason == "cursor_ahead":
            shutil.copyfile(backup, db)
        else:
            db.unlink()
        lab.start()
        page = lab.get(f"events?after_cursor={end}&authority_id={auth}")
        check(page["reset_required"] and not page["cursor_valid"] and not page["events"],
              "invalid cursor reported as synchronized")
        with lab.ws(end, auth) as ws:
            reset = json.loads(ws.recv(timeout=3))
            snapshot = json.loads(ws.recv(timeout=3))
            check(reset["type"] == "cursor_reset_required" and reset["reason"] == reason
                  and snapshot["type"] == "snapshot" and snapshot["snapshot"] == reset["snapshot"]
                  and reset["authority_id"] == snapshot["authority_id"] == page["authority_id"]
                  and reset["cursor_seq"] == page["cursor_seq"] < end, "wrong reset handoff")
            check((page["authority_id"] == auth) == (reason == "cursor_ahead"), "wrong stream identity")
    return dict(forward_pages=sizes, tail_count=len(tail["events"]), reset_reasons=["cursor_ahead", "authority_mismatch"])


def ordering(lab, phone):
    outcomes = {}
    with lab.ws() as ws, Outbox(":memory:", producer_id="delayed-source") as source:
        phone.read(ws)
        for index, (terminal, expected) in enumerate((("turn.ended", "turn_ended"),
                                                     ("run.completed", "completed"),
                                                     ("stop_failure", "failed"))):
            run = f"ordered-{index}"
            identity = payload(run)
            # Create in source order, deliver through the collector in a different order.
            late_tool = source.emit("tool.started", identity)
            late_wait = source.emit("approval.requested", {**identity, "request_id": "late"})
            end = source.emit(terminal, identity)
            check(lab.queue.enqueue(end), "terminal enqueue")
            lab.drain()
            check(phone.read(ws).get("alert_event") == end and phone.runs()[run]["work_state"] == expected,
                  "missing terminal observation")
            cursor = phone.local["cursor_seq"]
            for event in (late_tool, late_wait):
                check(lab.queue.enqueue(event), "delayed event enqueue")
            lab.drain()
            history = lab.get(f"events?after_cursor={cursor}")["events"]
            check([r["event"] for r in history] == [late_tool, late_wait], "missing delayed arrivals")
            phone.refresh()
            check(phone.runs()[run]["work_state"] == expected and phone.local["pending_items"] == [],
                  "terminal regressed after late events")
            quiet(ws)
            next_turn = source.emit("turn.started", {**identity, "turn_id": "turn-2"})
            check(lab.queue.enqueue(next_turn), "new turn enqueue")
            lab.drain()
            phone.read(ws)
            check(phone.runs()[run]["work_state"] == "running" and phone.runs()[run]["turn_id"] == "turn-2",
                  "new turn failed to reopen")
            outcomes[terminal] = dict(after_late_events=expected, pending=0, new_turn="running")
    return dict(outcomes=outcomes, late_events=6)


def heartbeat(lab, phone):
    with lab.ws() as ws:
        phone.read(ws)
        emit(lab, "run.started", payload("active"))
        emit(lab, "approval.requested", payload("waiting", request_id="live"))
        emit(lab, "collector.heartbeat", {"status": "alive"})
        lab.drain()
        phone.read(ws)  # live approval
        phone.read(ws)  # new heartbeat
        online = phone.local
        check(online["link_health"] == "online" and online["summary"]["total_runs"] == 2 and
              online["summary"]["pending_attention_count"] == 1, "online baseline")
        phone.read(ws)
        stale = phone.local
        check(stale["link_health"] == "collector_stale" and
              ms(online["mac_last_seen_at"], stale["generated_at"]) > lab.stale * 1000, "heartbeat expiry")
        emit(lab, "collector.heartbeat", {"status": "alive"})
        lab.drain()
        phone.read(ws)
        restored = phone.local
        check(restored["link_health"] == "online" and restored["mac_last_seen_at"] > online["mac_last_seen_at"],
              "new heartbeat did not restore link")
        check(all(s[k] == online[k] for s in (stale, restored)
                  for k in ("runs", "pending_items", "summary", "data_as_of")), "heartbeat changed work")
    cursor = restored["cursor_seq"]
    responses = {}
    for name in ("events", "heartbeat"):
        response = lab.http.post("/api/v1/" + name, json={})
        responses["viewer_" + name] = response.status_code
        check(response.status_code == 403, "viewer write permitted")
    for role, credential in (("viewer", lab.viewer), ("collector", lab.writer)):
        response = lab.http.post("/api/v1/commands", headers=authorization(credential), json={})
        body = response.json()
        check(response.status_code == 403 and body["error"] == "READ_ONLY_V1" and body["read_only"] is True
              and body["control_supported"] is False, "command boundary failed")
        responses[role + "_commands"] = dict(status=response.status_code, error=body["error"])
    check(phone.refresh()["cursor_seq"] == cursor and phone.local["read_only"], "rejected write mutated timeline")
    return dict(stale_seconds=lab.stale, production_stale_seconds=90,
                expiry_observed_ms=ms(online["mac_last_seen_at"], stale["generated_at"]),
                link_states=[s["link_health"] for s in (online, stale, restored)],
                preserved_runs=2, preserved_pending=1, responses=responses)
