// Zero-dependency Cordis native read-only observer plugin for DeepSeek Harness.
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";

export const name = "agent-monitor-observer";

const MAX_ROUTE_BYTES = 16384, MAX_QUEUE = 256, HTTP_TIMEOUT_MS = 750, MAX_CONCURRENCY = 4;
const SOURCE = "deepseek_harness", TTL_MS = 60000, ADMIT_TIMEOUT_MS = 1500, RESOLVE_TIMEOUT_MS = 500;
const RENEW_TTL_SECONDS = 60, MAX_REMOTE_BYTES = 65536, MAX_OPTIONS = 16;
const ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const CONTROL_RE = /[\x00-\x1f\x7f-\x9f]/g;
const CREDENTIAL_RE = new RegExp([
  /sk-[A-Za-z0-9_-]{12,}|(?:Bearer|Authorization\s*:\s*Basic)\s+\S+|gh[pousr]_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{10,}/,
  /glpat-[A-Za-z0-9_-]{8,}|(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}|xox[baprs]-[A-Za-z0-9-]{10,}/,
  /npm_[A-Za-z0-9]{12,}|hf_[A-Za-z0-9]{8,}|pypi-[A-Za-z0-9_-]{8,}|am[cv]_[!-~]{4,}|am[cv]1-[!-~]{3,}/,
  /eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{2,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY/,
  /https?:\/\/[^/\s@]+:[^/\s@]+@|(?:api[_-]?key|secret|token|password|passwd)["']?\s*[:=]\s*\S+/,
].map(pattern => pattern.source).join("|"), "i");
// A JWT JSON header can start with whitespace and have a different base64url prefix.
function containsCredential(text) {
  if (CREDENTIAL_RE.test(text)) return true;
  for (const match of text.matchAll(/\bBasic\s+([A-Za-z0-9+/]+=*)/gi)) {
    if (Buffer.from(match[1], "base64").includes(0x3a)) return true;
  }
  for (const match of text.matchAll(/(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{4,})(?=\.[A-Za-z0-9_-]{2,}\.)/g)) {
    const header = Buffer.from(match[1], "base64url").toString("utf8").trim();
    if (header.startsWith("{") && header.endsWith("}")) return true;
  }
  return false;
}
const ABS_PATH_RE = /(?:^|[\s"'`=:(])(?:\/|~[\\/])|[A-Za-z]:[\\/]|\\\\\S/;

function clampNum(value, fallback, min, max) { const n = Number(value); return Number.isFinite(n) ? Math.min(max, Math.max(min, n)) : fallback; }
function safeGet(ctx, key) { try { return ctx?.get?.(key) ?? null; } catch { return null; } }
function strVal(v, maxLen = 160) { return typeof v === "string" && v.trim() ? v.trim().slice(0, maxLen) : ""; }
function cleanText(value, maxLen) {
  if (typeof value !== "string") return "";
  const text = value.replace(/\s+/g, " ").replace(CONTROL_RE, "").trim();
  return !text || containsCredential(text) || ABS_PATH_RE.test(text) ? "" : text.slice(0, maxLen);
}
function credentialSafeValue(value, maxLen) {
  return typeof value === "string" && !containsCredential(value) ? strVal(value, maxLen) : "";
}
export function aliasId(kind, ...vals) {
  // Match Python json.dumps(..., ensure_ascii=True), including UTF-16 surrogate pairs.
  const encoded = "[" + [kind, ...vals].map(value => JSON.stringify(value)
    .replace(/[\x7f-\uffff]/g, ch => "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0"))).join(", ") + "]";
  return `${kind}-${crypto.createHash("sha256").update(encoded).digest("hex").slice(0, 32)}`;
}
function cellVal(obj, key) { const c = obj?.[key] ?? obj?.rows?.[key]; return c && typeof c === "object" && "val" in c ? c.val : c; }
function sanitizeToolInput(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const out = {};
  for (const k of ["command", "cmd", "file_path", "path", "pattern", "query", "url", "description"]) { const v = credentialSafeValue(raw[k], 240); if (v) out[k] = v; }
  return Object.keys(out).length ? out : undefined;
}

function readPrivateJson(file, maxBytes) {
  let fd = -1;
  try {
    if (!fs.lstatSync(file).isFile()) return null;
    fd = fs.openSync(file, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0) | (fs.constants.O_NONBLOCK || 0));
    const st = fs.fstatSync(fd);
    if (!st.isFile() || st.size <= 0 || st.size > maxBytes) return null;
    if (typeof process.getuid === "function" && (st.uid !== process.getuid() || (st.mode & 0o077))) return null;
    const buf = Buffer.alloc(st.size);
    const n = fs.readSync(fd, buf, 0, st.size, 0);
    return JSON.parse(buf.subarray(0, n).toString("utf8").replace(/^\uFEFF/, ""));
  } catch { return null; } finally { if (fd >= 0) { try { fs.closeSync(fd); } catch {} } }
}

function readPrivateRoute(routePath) {
  const doc = readPrivateJson(routePath, MAX_ROUTE_BYTES);
  const port = doc?.ipc_port, bearer = doc?.ipc_bearer;
  if (!Number.isInteger(port) || port < 1 || port > 65535 || typeof bearer !== "string" || !bearer) return null;
  return { port, bearer, controlEnabled: doc.control_enabled === true, pid: doc.pid,
    launchId: doc.launch_id, statePath: doc.state_path || path.join(path.dirname(routePath), "runtime-state.json") };
}

function currentControlRoute(route) {
  if (!route?.controlEnabled || typeof route.launchId !== "string" || !route.launchId.trim()
      || !Number.isInteger(route.pid) || route.pid <= 0 || route.pid > 0x7fffffff) return false;
  const state = readPrivateJson(route.statePath, 1024 * 1024);
  if (state?.launch_id !== route.launchId || state.core_pid !== route.pid) return false;
  try { process.kill(route.pid, 0); return true; } catch { return false; }
}

function observationRequestId(raw) {
  return typeof raw === "string" && ID_RE.test(raw) && !containsCredential(raw)
    ? raw : `req-${crypto.randomBytes(16).toString("hex")}`;
}

function buildPendingAction(kind, job) {
  try {
    if (!job?.sid) return null;
    const now = Date.now(), requestId = job.rid;
    const action = {
      action_id: aliasId("act", SOURCE, job.sid, requestId), run_id: aliasId("run", SOURCE, job.sid), source: SOURCE,
      action_kind: kind, title: "", created_at: new Date(now).toISOString(), expires_at: new Date(now + TTL_MS).toISOString(),
      request_id: requestId, allowed_kinds: kind === "approval" ? ["approve", "deny"] : ["reply"], can_fallback_local: true,
    };
    if (kind === "approval") {
      action.tool_name = cleanText(job.tName, 128) || "Tool";
      action.title = cleanText(`Permission: ${action.tool_name}`, 256) || "Permission request";
      const summary = cleanText(job.req?.description ?? job.req?.summary, 200);
      if (summary) action.summary = summary;
      return action;
    }
    action.title = cleanText(job.title, 256) || (job.intentKind === "plan-review" ? "Plan review" : "Question");
    const summary = cleanText(job.req?.question ?? job.req?.prompt ?? job.req?.text, 400);
    if (summary) action.summary = summary;
    const options = (Array.isArray(job.req?.options) ? job.req.options : []).slice(0, MAX_OPTIONS)
      .map((o) => cleanText(typeof o === "string" ? o : (o?.label ?? o?.text ?? o?.value), 256)).filter(Boolean);
    if (options.length) action.options = options;
    return action;
  } catch { return null; }
}

function remoteDecision(kind, body, intentKind) {
  if (kind === "approval") {
    if (body?.kind === "approve") return { approved: true, decision: "allow", source: "remote" };
    if (body?.kind === "deny") return { approved: false, decision: "deny", reason: strVal(body.reason, 256) || "已在移动端拒绝此操作", source: "remote" };
    return null;
  }
  if (body?.kind !== "reply") return null;
  const ans = typeof body.answer_text === "string" ? body.answer_text : "";
  return { answered: true, intentKind, answer: ans, answers: { answer: ans }, text: ans, source: "remote" };
}

export function apply(ctx, config = {}) {
  const disposers = [], waterfallOffs = [], queue = [], activeRaces = new Set(), inflightSessions = new Set();
  let inflight = 0, disposed = false;
  const getRoutePath = () => strVal(config?.routePath, 1024) || strVal(process.env.AGENT_MONITOR_ROUTE_PATH, 1024);
  const waitSegmentSeconds = clampNum(config?.waitSegmentSeconds, 20, 0.05, 300);
  const renewIntervalSeconds = clampNum(config?.renewIntervalSeconds, 25, 0.05, 3600);

  function drain() {
    while (!disposed && inflight < MAX_CONCURRENCY && queue.length > 0) {
      const idx = queue.findIndex((item) => !inflightSessions.has(item.session_id));
      if (idx < 0) break;
      const [record] = queue.splice(idx, 1), route = readPrivateRoute(getRoutePath());
      if (!route) continue;
      let body;
      try { body = Buffer.from(JSON.stringify({ source: SOURCE, record }), "utf8"); } catch { continue; }
      if (body.length > 60000) continue;
      inflight += 1;
      inflightSessions.add(record.session_id);
      let settled = false, timer = null;
      const done = () => {
        if (settled) return;
        settled = true; if (timer) clearTimeout(timer);
        inflightSessions.delete(record.session_id);
        inflight = Math.max(0, inflight - 1); drain();
      };
      try {
        const req = http.request({
          host: "127.0.0.1", hostname: "127.0.0.1", port: route.port, path: "/ipc/v1/hooks/raw",
          method: "POST", agent: false, timeout: HTTP_TIMEOUT_MS,
          headers: { Host: `127.0.0.1:${route.port}`, Authorization: `Bearer ${route.bearer}`, "Content-Type": "application/json", "Content-Length": body.length },
        }, (res) => { try { res.on("error", () => {}); res.resume(); res.on("end", done); } catch { done(); } });
        timer = setTimeout(() => { try { req.destroy(); } catch {} done(); }, HTTP_TIMEOUT_MS);
        timer.unref?.();
        req.on("timeout", () => { try { req.destroy(); } catch {} done(); });
        req.on("error", done); req.on("close", done); req.end(body);
      } catch { done(); }
    }
  }

  function postJson(route, path, payload, { signal = null, timeoutMs = ADMIT_TIMEOUT_MS } = {}) {
    if (!currentControlRoute(route)) return Promise.resolve({ status: 0, body: null });
    return new Promise((resolve) => {
      let body, finished = false, timer = null, req = null;
      const finish = (result) => {
        if (finished) return;
        finished = true; if (timer) clearTimeout(timer);
        try { signal?.removeEventListener?.("abort", onAbort); } catch {}
        resolve(result);
      };
      const onAbort = () => { try { req?.destroy(); } catch {} finish({ status: 0, body: null, aborted: true }); };
      if (signal?.aborted) return finish({ status: 0, body: null, aborted: true });
      try { body = Buffer.from(JSON.stringify(payload), "utf8"); } catch { return finish({ status: 0, body: null }); }
      const headers = { Host: `127.0.0.1:${route.port}`, Authorization: `Bearer ${route.bearer}`, "Content-Type": "application/json", "Content-Length": body.length };
      try {
        req = http.request({ host: "127.0.0.1", hostname: "127.0.0.1", port: route.port, path, method: "POST", agent: false, headers }, (res) => {
          let raw = "";
          res.setEncoding("utf8");
          res.on("data", (chunk) => { if (raw.length < MAX_REMOTE_BYTES) raw += chunk; });
          res.on("end", () => { let doc = null; try { doc = JSON.parse(raw); } catch {} finish({ status: res.statusCode || 0, body: doc?.launch_id === route.launchId ? doc : null }); });
          res.on("error", () => finish({ status: 0, body: null }));
          res.on("aborted", () => finish({ status: 0, body: null }));
        });
      } catch { return finish({ status: 0, body: null }); }
      timer = setTimeout(() => { try { req.destroy(); } catch {} finish({ status: 0, body: null, timedOut: true }); }, timeoutMs);
      timer.unref?.();
      try { signal?.addEventListener?.("abort", onAbort, { once: true }); } catch {}
      req.on("error", () => finish({ status: 0, body: null }));
      req.end(body);
    });
  }

  function resolveSession(args) {
    for (const a of args) {
      if (typeof a === "string" && a.trim()) return a.trim();
      if (a && typeof a === "object" && typeof a !== "function") {
        const sid = strVal(a.sessionId ?? a.session_id ?? a.session?.id ?? a.agent?.sessionId, 128);
        if (sid) return sid;
        const aid = strVal(a.agentId ?? a.agent_id ?? a.agent?.id, 128);
        if (aid) { const agSvc = safeGet(ctx, "agents"), mapped = strVal(agSvc?.get?.(aid)?.sessionId ?? agSvc?.[aid]?.sessionId, 128); if (mapped) return mapped; }
      }
    }
    return "";
  }
  function readProjMeta(sid) {
    const sp = safeGet(ctx, "sessionProjections");
    const p = sp?.get?.(sid) ?? sp?.getProjection?.(sid) ?? sp?.getSession?.(sid) ?? sp?.sessions?.get?.(sid) ?? sp?.[sid];
    if (!p || typeof p !== "object") return null;
    const turnOpen = cellVal(p, "approvalState")?.turnOpen, cmds = cellVal(p, "contextTimeline")?.commands;
    return { title: cleanText(cellVal(p, "title"), 120), cwd: strVal(p.cwd ?? p.identity?.cwd ?? cellVal(p, "sessionListMetadata")?.cwd, 512), turnOpen: typeof turnOpen === "boolean" ? turnOpen : undefined, cmds: Array.isArray(cmds) ? cmds : undefined };
  }
  function emitRecord(sid, base) {
    if (disposed || !sid || !base?.hook_event_name || queue.length >= MAX_QUEUE) return;
    const rec = { session_id: sid, observed_at: new Date().toISOString(), ...base }, pm = readProjMeta(sid);
    if (pm) {
      if (!rec.title && pm.title) rec.title = pm.title;
      if (!rec.cwd && pm.cwd) rec.cwd = pm.cwd;
      if (pm.turnOpen !== undefined) rec.turn_open = pm.turnOpen;
      if (pm.cmds) { rec.timeline_command_count = pm.cmds.length; rec.active_commands_count = pm.cmds.filter((c) => c && (c.status === "running" || c.state === "running")).length; }
    }
    queue.push(rec); drain();
  }
  function regOn(list, event, handler, optsList) {
    if (typeof ctx?.on !== "function") return;
    for (const opts of optsList) {
      try { const off = opts === undefined ? ctx.on(event, handler) : ctx.on(event, handler, opts); if (typeof off === "function") list.push(off); return; } catch {}
    }
  }
  const safeWrap = (fn) => (...args) => { try { fn(...args); } catch {} };

  function settleObservation(sid, settlement) {
    try { emitRecord(sid, settlement); } catch {}
  }

  function observeLocal(next, dArgs, req, sid, settlement) {
    let closed = false;
    const sig = req.signal ?? dArgs.find((a) => a && typeof a === "object" && typeof a.addEventListener === "function" && "aborted" in a);
    const finish = () => {
      if (closed) return;
      closed = true;
      try { sig?.removeEventListener?.("abort", finish); } catch {}
      settleObservation(sid, settlement);
    };
    try {
      if (sig?.aborted) finish();
      else sig?.addEventListener?.("abort", finish, { once: true });
    } catch {}
    try {
      const out = next();
      if (out && typeof out.then === "function") out.then(finish, finish);
      else finish();
      return out;
    } catch (err) {
      finish();
      throw err;
    }
  }

  function raceBoth(job) {
    const { route, dArgs, next, req, sid, progress, settlement, kind, intentKind, action } = job;
    const origSig = (req && typeof req === "object" ? req.signal : null)
      ?? dArgs.find((a) => a && typeof a === "object" && typeof a.addEventListener === "function" && "aborted" in a) ?? null;
    return new Promise((resolve, reject) => {
      let settled = false, cleaned = false, hostAborted = false;
      const localAc = new AbortController(), remoteAc = new AbortController();
      let binding = null, resolveReason = null, resolveSent = false;
      const ids = { action_id: action.action_id, run_id: action.run_id, request_id: action.request_id };
      const cleanup = () => { if (cleaned) return; cleaned = true; activeRaces.delete(race); try { origSig?.removeEventListener?.("abort", onHostAbort); } catch {} };
      const race = { cancel: () => { notifyResolve("disposed"); cleanup(); try { localAc.abort("disposed"); } catch {} try { remoteAc.abort("disposed"); } catch {} } };
      activeRaces.add(race);
      const notifyResolve = (reason) => {
        resolveReason ??= reason;
        if (!binding || resolveSent) return;
        resolveSent = true;
        void postJson(route, "/ipc/v2/hook-gate/resolve", { ...ids, ...binding, reason: resolveReason }, { timeoutMs: RESOLVE_TIMEOUT_MS });
      };
      const settleRemote = (decision, commandId) => {
        if (settled || hostAborted) return;
        settled = true;
        try { localAc.abort("remote-decided"); } catch {}
        cleanup(); resolve(decision);
        if (typeof commandId === "string" && commandId) {
          void postJson(route, "/ipc/v2/hook-gate/confirm", { action_id: action.action_id,
            command_id: commandId, control_epoch: binding.control_epoch, admission_id: binding.admission_id },
            { timeoutMs: RESOLVE_TIMEOUT_MS });
        }
        settleObservation(sid, settlement);
      };
      const settleLocal = (value) => {
        if (settled) return;
        settled = true;
        if (hostAborted) { cleanup(); resolve(value); return; }
        try { remoteAc.abort("local-decided"); } catch {}
        notifyResolve("local_settled");
        if (progress) settleObservation(sid, progress);
        settleObservation(sid, settlement);
        cleanup(); resolve(value);
      };
      const settleError = (err) => {
        if (settled) return;
        settled = true;
        if (!hostAborted) {
          notifyResolve("local_settled");
          try { remoteAc.abort("local-rejected"); } catch {}
          settleObservation(sid, settlement);
        }
        cleanup(); reject(err);
      };
      function onHostAbort() {
        if (settled || hostAborted) return;
        hostAborted = true;
        try { localAc.abort(origSig?.reason); } catch {}
        try { remoteAc.abort("host-aborted"); } catch {}
        notifyResolve("host_aborted");
        settleObservation(sid, settlement);
      }
      let derivedSig = localAc.signal;
      if (origSig) {
        try { derivedSig = typeof AbortSignal.any === "function" ? AbortSignal.any([origSig, localAc.signal]) : localAc.signal; } catch { derivedSig = localAc.signal; }
      }
      try { if (origSig?.aborted) onHostAbort(); else origSig?.addEventListener?.("abort", onHostAbort, { once: true }); } catch {}
      let patched = false;
      const patchedArgs = dArgs.map((a) => {
        if (a === origSig) return derivedSig;
        if (!patched && a === req && req && typeof req === "object") { patched = true; return { ...req, signal: derivedSig }; }
        return a;
      });
      (async () => {
        const admitted = await postJson(route, "/ipc/v2/hook-gate/admit", { action, bind: true }, { timeoutMs: ADMIT_TIMEOUT_MS });
        const ack = admitted.body;
        if (admitted.status !== 200 || ack?.admitted !== true || ack.action_id !== action.action_id
            || !Number.isSafeInteger(ack.control_epoch) || ack.control_epoch < 1
            || typeof ack.admission_id !== "string" || !ack.admission_id) return;
        binding = { bind: true, control_epoch: ack.control_epoch, admission_id: ack.admission_id };
        if (resolveReason) { notifyResolve(resolveReason); return; }
        let renewedAt = Date.now();
        while (!settled && !hostAborted && !disposed && !remoteAc.signal.aborted) {
          if ((Date.now() - renewedAt) / 1000 >= renewIntervalSeconds) {
            const renewed = await postJson(route, "/ipc/v2/hook-gate/renew", { action_id: action.action_id, ...binding, ttl_seconds: RENEW_TTL_SECONDS }, { signal: remoteAc.signal, timeoutMs: ADMIT_TIMEOUT_MS });
            if (settled || hostAborted || remoteAc.signal.aborted || renewed.status !== 200 || renewed.body?.renewed !== true) return;
            renewedAt = Date.now();
          }
          const waited = await postJson(route, "/ipc/v2/hook-gate/wait", { action_id: action.action_id, ...binding, timeout_seconds: waitSegmentSeconds }, { signal: remoteAc.signal, timeoutMs: (waitSegmentSeconds + 2) * 1000 });
          if (settled || hostAborted || disposed || remoteAc.signal.aborted || waited.status !== 200 || !waited.body) return;
          if (waited.body.outcome === "decided") { const decision = remoteDecision(kind, waited.body, intentKind); if (decision) settleRemote(decision, waited.body.command_id); return; }
          if (waited.body.outcome !== "handback" || waited.body.reason !== "timeout") return;
        }
      })().catch(() => {});
      let localOut;
      try { localOut = next(...patchedArgs); } catch (err) { localOut = Promise.reject(err); }
      const localP = Promise.resolve(localOut);
      localP.catch(() => {});
      localP.then((value) => settleLocal(value), (err) => settleError(err));
    });
  }

  regOn(disposers, "session/event", safeWrap((...args) => {
    const sid = resolveSession(args), raw = (typeof args[0] === "string" ? args[1] : (args[0]?.event ?? args[0])) || {};
    const kind = strVal(raw.type ?? raw.kind ?? raw.event, 64), tid = raw.turnId ?? raw.turn_id ?? raw.turnSeq;
    const extra = tid !== undefined && tid !== null ? { turn_id: String(tid) } : {};
    if (raw.cwd) extra.cwd = strVal(raw.cwd, 512);
    if (kind === "turn/start" || kind === "turn.start" || kind === "turn_start") {
      const prompt = credentialSafeValue(raw.prompt ?? raw.input, 200);
      emitRecord(sid, { hook_event_name: "UserPromptSubmit", ...(prompt ? { prompt } : {}), ...extra });
    } else if (kind === "turn/end" || kind === "turn.end" || kind === "turn_end") {
      const rk = strVal(raw.reason?.kind ?? raw.reason ?? raw.stopReason ?? "completed", 64).toLowerCase();
      if (rk === "error" || rk === "blocked" || rk === "max-tokens" || rk === "max_tokens") emitRecord(sid, { hook_event_name: "StopFailure", reason: rk, ...extra });
      else if (rk === "aborted" || rk === "interrupted") emitRecord(sid, { hook_event_name: "Interrupt", reason: rk, is_interrupt: true, ...extra });
      else emitRecord(sid, { hook_event_name: "Stop", ...extra });
    } else if (/^tool(?:[/.:-]|Call\/|_)(?:start|call)$/i.test(kind)) {
      const cid = strVal(raw.callId ?? raw.call_id ?? raw.toolCallId ?? raw.tool_use_id ?? raw.id, 128), ti = sanitizeToolInput(raw.input ?? raw.args ?? raw.tool_input);
      emitRecord(sid, { hook_event_name: "PreToolUse", tool_name: cleanText(raw.toolName ?? raw.tool_name ?? raw.name ?? raw.tool, 80) || "Tool", ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(ti ? { tool_input: ti } : {}), ...extra });
    } else if (/^tool(?:[/.:-]|Call\/|_)(?:end|result|error)$/i.test(kind)) {
      const cid = strVal(raw.callId ?? raw.call_id ?? raw.toolCallId ?? raw.tool_use_id ?? raw.id, 128);
      const err = Boolean(raw.isError || raw.is_error || raw.error || kind.endsWith("error"));
      emitRecord(sid, { hook_event_name: "PostToolUse", tool_name: cleanText(raw.toolName ?? raw.tool_name ?? raw.name ?? raw.tool, 80) || "Tool", ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(err ? { is_error: true, error: credentialSafeValue(raw.error?.message ?? raw.error, 160) || "tool_error" } : {}), ...extra });
    } else if (/^(?:subagent|child)[/.:_](?:start|end|stop)$/i.test(kind)) {
      const aid = strVal(raw.agentId ?? raw.agent_id ?? raw.subagentId ?? raw.subagent_id ?? raw.childSessionId, 128);
      if (aid) emitRecord(sid, { hook_event_name: /start$/i.test(kind) ? "SubagentStart" : "SubagentStop", agent_id: aid, agent_type: strVal(raw.agentType ?? raw.role, 80) });
    }
  }), [{ global: true }, undefined]);

  regOn(disposers, "goal/changed", safeWrap((...args) => {
    const sid = resolveSession(args), p = (typeof args[0] === "string" ? args[1] : args[0]) || {};
    const ph = strVal(p.current?.goal?.phase ?? p.goal?.phase ?? p.phase, 32).toLowerCase();
    if (ph === "blocked") emitRecord(sid, { hook_event_name: "StopFailure", reason: "blocked", goal_phase: ph });
    else if ((ph === "complete" || ph === "completed") && readProjMeta(sid)?.turnOpen === false) emitRecord(sid, { hook_event_name: "Stop", goal_phase: ph });
    else if (ph) emitRecord(sid, { hook_event_name: "SessionStart", goal_phase: ph });
  }), [{ global: true }, undefined]);
  regOn(disposers, "agent/error", safeWrap((...args) => {
    const p = (typeof args[0] === "string" ? args[1] : args[0]) || {};
    emitRecord(resolveSession(args), { hook_event_name: "StopFailure", reason: "error", error: credentialSafeValue(p.error?.message ?? p.message ?? p.reason, 160) || "error" });
  }), [{ global: true }, undefined]);
  regOn(disposers, "agent/aborted", safeWrap((...args) => emitRecord(resolveSession(args), { hook_event_name: "Interrupt", reason: "aborted", is_interrupt: true })), [{ global: true }, undefined]);
  for (const [evName, hookName] of [["job/registered", "PreToolUse"], ["job/settled", "PostToolUse"]]) {
    regOn(disposers, evName, safeWrap((...args) => {
      const p = (typeof args[0] === "string" ? args[1] : args[0]) || {}, jid = strVal(p.jobId ?? p.id ?? p.job?.id, 128);
      const fail = hookName === "PostToolUse" && (p.status === "failed" || p.status === "error" || Boolean(p.error));
      emitRecord(resolveSession(args), { hook_event_name: hookName, tool_name: strVal(p.kind ?? p.job?.kind, 64) || "BackgroundJob", ...(jid ? { call_id: jid, tool_use_id: jid } : {}), ...(fail ? { is_error: true, error: "job_failed" } : {}) });
    }), [{ global: true }, undefined]);
  }

  function bindWaterfalls() {
    while (waterfallOffs.length) { try { waterfallOffs.pop()?.(); } catch {} }
    safeGet(ctx, "approval"); safeGet(ctx, "userQuestions");
    const wfOpts = [{ global: true, prepend: true }, { prepend: true }, undefined];
    regOn(waterfallOffs, "approval/request", (...args) => {
      const next = typeof args[args.length - 1] === "function" ? args[args.length - 1] : null;
      const dArgs = next ? args.slice(0, -1) : args;
      let sid = "", req = {}, cid = "", rid = "", tName = "Approval", route = null, action = null;
      try {
        sid = resolveSession(dArgs);
        req = (typeof dArgs[0] === "string" ? dArgs[1] : dArgs[0]) || {};
        cid = strVal(req.callId ?? req.call_id ?? req.toolCallId ?? req.id, 128);
        const requestId = req.requestId ?? req.request_id ?? req.callId ?? req.call_id ?? req.toolCallId ?? req.id;
        rid = observationRequestId(requestId);
        tName = cleanText(req.toolName ?? req.tool_name ?? req.tool, 80) || "Approval";
        route = readPrivateRoute(getRoutePath());
        if (currentControlRoute(route) && next && sid) action = buildPendingAction("approval", { sid, rid, tName, req });
        emitRecord(sid, { hook_event_name: "PermissionRequest", tool_name: tName, ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(rid ? { request_id: rid } : {}), supports_remote_control: Boolean(action) });
      } catch {}
      if (!next) return undefined;
      const keys = { ...(cid ? { call_id: cid, tool_use_id: cid } : {}), request_id: rid };
      const progress = { hook_event_name: "PostToolUse", tool_name: tName, ...keys };
      const settlement = { hook_event_name: "ApprovalResolved", tool_name: tName, ...keys };
      if (!action) return observeLocal(next, dArgs, req, sid, settlement);
      return raceBoth({ route, dArgs, next, req, sid, progress, settlement, kind: "approval", intentKind: "", action });
    }, wfOpts);
    regOn(waterfallOffs, "user-questions/request", (...args) => {
      const next = typeof args[args.length - 1] === "function" ? args[args.length - 1] : null;
      const dArgs = next ? args.slice(0, -1) : args;
      let sid = "", req = {}, cid = "", rid = "", title = "", intentKind = "question", route = null, action = null;
      try {
        sid = resolveSession(dArgs);
        req = (typeof dArgs[0] === "string" ? dArgs[1] : dArgs[0]) || {};
        const rk = strVal(req.intent?.kind ?? req.intentKind ?? req.kind, 32).toLowerCase();
        intentKind = rk === "plan-review" || rk === "plan_review" ? "plan-review" : "question";
        cid = strVal(req.callId ?? req.call_id ?? req.toolCallId ?? req.id, 128);
        const requestId = req.requestId ?? req.request_id ?? req.questionId ?? req.callId ?? req.call_id ?? req.toolCallId ?? req.id;
        rid = observationRequestId(requestId);
        title = cleanText(req.title, 120);
        route = readPrivateRoute(getRoutePath());
        if (currentControlRoute(route) && next && sid) action = buildPendingAction("question", { sid, rid, title, intentKind, req });
        emitRecord(sid, { hook_event_name: "Elicitation", intent: { kind: intentKind }, intent_kind: intentKind, ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(rid ? { request_id: rid, elicitation_id: rid } : {}), supports_remote_control: Boolean(action) });
      } catch {}
      if (!next) return undefined;
      const settlement = { hook_event_name: "ElicitationResult", intent: { kind: intentKind }, intent_kind: intentKind,
        ...(cid ? { call_id: cid, tool_use_id: cid } : {}), request_id: rid, elicitation_id: rid };
      if (!action) return observeLocal(next, dArgs, req, sid, settlement);
      return raceBoth({ route, dArgs, next, req, sid, settlement, kind: "question", intentKind, action });
    }, wfOpts);
  }

  bindWaterfalls();
  regOn(disposers, "agent/created", safeWrap(() => bindWaterfalls()), [{ global: true }, undefined]);
  try {
    ctx?.on?.("dispose", () => {
      disposed = true; queue.length = 0;
      for (const race of [...activeRaces]) { try { race.cancel("disposed"); } catch {} }
      activeRaces.clear();
      while (waterfallOffs.length) { try { waterfallOffs.pop()?.(); } catch {} }
      while (disposers.length) { try { disposers.pop()?.(); } catch {} }
    });
  } catch {}
}
