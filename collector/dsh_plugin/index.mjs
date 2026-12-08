// Zero-dependency Cordis native read-only observer plugin for DeepSeek Harness.
import fs from "node:fs";
import http from "node:http";

export const name = "agent-monitor-observer";

const MAX_ROUTE_BYTES = 16384, MAX_QUEUE = 256, HTTP_TIMEOUT_MS = 750, MAX_CONCURRENCY = 4;

function safeGet(ctx, key) { try { return ctx?.get?.(key) ?? null; } catch { return null; } }
function strVal(v, maxLen = 160) { return typeof v === "string" && v.trim() ? v.trim().slice(0, maxLen) : ""; }
function cellVal(obj, key) { const c = obj?.[key] ?? obj?.rows?.[key]; return c && typeof c === "object" && "val" in c ? c.val : c; }
function sanitizeToolInput(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const out = {};
  for (const k of ["command", "cmd", "file_path", "path", "pattern", "query", "url", "description"]) {
    const v = strVal(raw[k], 240);
    if (v) out[k] = v;
  }
  return Object.keys(out).length ? out : undefined;
}

function readPrivateRoute(routePath, cache) {
  if (!routePath) return null;
  let lst;
  try { lst = fs.lstatSync(routePath); } catch { return null; }
  if (!lst.isFile() || lst.isSymbolicLink() || lst.size <= 0 || lst.size > MAX_ROUTE_BYTES) return null;
  if (typeof process.getuid === "function" && (lst.uid !== process.getuid() || (lst.mode & 0o077) !== 0)) return null;
  if (cache.route && cache.path === routePath && cache.mtimeMs === lst.mtimeMs && cache.size === lst.size) return cache.route;
  let fd = -1;
  try {
    fd = fs.openSync(routePath, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0) | (fs.constants.O_NONBLOCK || 0));
    const st = fs.fstatSync(fd);
    if (!st.isFile() || st.size <= 0 || st.size > MAX_ROUTE_BYTES) return null;
    if (typeof process.getuid === "function" && (st.uid !== process.getuid() || (st.mode & 0o077) !== 0)) return null;
    const buf = Buffer.alloc(st.size);
    const n = fs.readSync(fd, buf, 0, st.size, 0);
    const doc = JSON.parse(buf.subarray(0, n).toString("utf8").replace(/^\uFEFF/, ""));
    const port = doc?.ipc_port, bearer = doc?.ipc_bearer;
    if (!Number.isInteger(port) || port < 1 || port > 65535 || typeof bearer !== "string" || !bearer) {
      cache.route = null;
      return null;
    }
    return Object.assign(cache, { path: routePath, mtimeMs: st.mtimeMs, size: st.size, route: { port, bearer } }).route;
  } catch { return null; } finally { if (fd >= 0) { try { fs.closeSync(fd); } catch {} } }
}

export function apply(ctx, config = {}) {
  const disposers = [], waterfallOffs = [], queue = [];
  const routeCache = { path: "", mtimeMs: -1, size: -1, route: null };
  let inflight = 0, disposed = false;
  const getRoutePath = () => strVal(config?.routePath, 1024) || strVal(process.env.AGENT_MONITOR_ROUTE_PATH, 1024);

  function drain() {
    while (!disposed && inflight < MAX_CONCURRENCY && queue.length > 0) {
      const record = queue.shift(), route = readPrivateRoute(getRoutePath(), routeCache);
      if (!route) continue;
      let body;
      try { body = Buffer.from(JSON.stringify({ source: "deepseek_harness", record }), "utf8"); } catch { continue; }
      if (body.length > 60000) continue;
      inflight += 1;
      let settled = false, timer = null;
      const done = () => {
        if (settled) return;
        settled = true;
        if (timer) clearTimeout(timer);
        inflight = Math.max(0, inflight - 1);
        drain();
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
  function resolveSession(args) {
    for (const a of args) {
      if (typeof a === "string" && a.trim()) return a.trim();
      if (a && typeof a === "object" && typeof a !== "function") {
        const sid = strVal(a.sessionId ?? a.session_id ?? a.session?.id ?? a.agent?.sessionId, 128);
        if (sid) return sid;
        const aid = strVal(a.agentId ?? a.agent_id ?? a.agent?.id, 128);
        if (aid) {
          const agSvc = safeGet(ctx, "agents"), mapped = strVal(agSvc?.get?.(aid)?.sessionId ?? agSvc?.[aid]?.sessionId, 128);
          if (mapped) return mapped;
        }
      }
    }
    return "";
  }
  function readProjMeta(sid) {
    const sp = safeGet(ctx, "sessionProjections");
    const p = sp?.get?.(sid) ?? sp?.getProjection?.(sid) ?? sp?.getSession?.(sid) ?? sp?.sessions?.get?.(sid) ?? sp?.[sid];
    if (!p || typeof p !== "object") return null;
    const turnOpen = cellVal(p, "approvalState")?.turnOpen, cmds = cellVal(p, "contextTimeline")?.commands;
    return { title: strVal(cellVal(p, "title"), 120), cwd: strVal(p.cwd ?? p.identity?.cwd ?? cellVal(p, "sessionListMetadata")?.cwd, 512), turnOpen: typeof turnOpen === "boolean" ? turnOpen : undefined, cmds: Array.isArray(cmds) ? cmds : undefined };
  }
  function emitRecord(sid, base) {
    if (disposed || !sid || !base?.hook_event_name || queue.length >= MAX_QUEUE) return;
    const rec = { session_id: sid, ...base }, pm = readProjMeta(sid);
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

  regOn(disposers, "session/event", safeWrap((...args) => {
    const sid = resolveSession(args), raw = (typeof args[0] === "string" ? args[1] : (args[0]?.event ?? args[0])) || {};
    const kind = strVal(raw.type ?? raw.kind ?? raw.event, 64), tid = raw.turnId ?? raw.turn_id ?? raw.turnSeq;
    const extra = tid !== undefined && tid !== null ? { turn_id: String(tid) } : {};
    if (raw.cwd) extra.cwd = strVal(raw.cwd, 512);
    if (kind === "turn/start" || kind === "turn.start" || kind === "turn_start") {
      const prompt = strVal(raw.prompt ?? raw.input, 200);
      emitRecord(sid, { hook_event_name: "UserPromptSubmit", ...(prompt ? { prompt } : {}), ...extra });
    } else if (kind === "turn/end" || kind === "turn.end" || kind === "turn_end") {
      const rk = strVal(raw.reason?.kind ?? raw.reason ?? raw.stopReason ?? "completed", 64).toLowerCase();
      if (rk === "error" || rk === "blocked" || rk === "max-tokens" || rk === "max_tokens") emitRecord(sid, { hook_event_name: "StopFailure", reason: rk, ...extra });
      else if (rk === "aborted" || rk === "interrupted") emitRecord(sid, { hook_event_name: "Interrupt", reason: rk, is_interrupt: true, ...extra });
      else emitRecord(sid, { hook_event_name: "Stop", ...extra });
    } else if (/^tool(?:[/.:-]|Call\/|_)(?:start|call)$/i.test(kind)) {
      const cid = strVal(raw.callId ?? raw.call_id ?? raw.toolCallId ?? raw.tool_use_id ?? raw.id, 128), ti = sanitizeToolInput(raw.input ?? raw.args ?? raw.tool_input);
      emitRecord(sid, { hook_event_name: "PreToolUse", tool_name: strVal(raw.toolName ?? raw.tool_name ?? raw.name ?? raw.tool, 80) || "Tool", ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(ti ? { tool_input: ti } : {}), ...extra });
    } else if (/^tool(?:[/.:-]|Call\/|_)(?:end|result|error)$/i.test(kind)) {
      const cid = strVal(raw.callId ?? raw.call_id ?? raw.toolCallId ?? raw.tool_use_id ?? raw.id, 128);
      const err = Boolean(raw.isError || raw.is_error || raw.error || kind.endsWith("error"));
      emitRecord(sid, { hook_event_name: "PostToolUse", tool_name: strVal(raw.toolName ?? raw.tool_name ?? raw.name ?? raw.tool, 80) || "Tool", ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(err ? { is_error: true, error: strVal(raw.error?.message ?? raw.error, 160) || "tool_error" } : {}), ...extra });
    } else if (/^(?:subagent|child)[/.:_]start$/i.test(kind)) {
      const aid = strVal(raw.agentId ?? raw.agent_id ?? raw.subagentId ?? raw.subagent_id ?? raw.childSessionId, 128);
      if (aid) emitRecord(sid, { hook_event_name: "SubagentStart", agent_id: aid, agent_type: strVal(raw.agentType ?? raw.role, 80) });
    } else if (/^(?:subagent|child)[/.:_](?:end|stop)$/i.test(kind)) {
      const aid = strVal(raw.agentId ?? raw.agent_id ?? raw.subagentId ?? raw.subagent_id ?? raw.childSessionId, 128);
      if (aid) emitRecord(sid, { hook_event_name: "SubagentStop", agent_id: aid, agent_type: strVal(raw.agentType ?? raw.role, 80) });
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
    emitRecord(resolveSession(args), { hook_event_name: "StopFailure", reason: "error", error: strVal(p.error?.message ?? p.message ?? p.reason, 160) || "error" });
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
      let settleWait = null;
      try {
        const dArgs = next ? args.slice(0, -1) : args, sid = resolveSession(dArgs), req = (typeof dArgs[0] === "string" ? dArgs[1] : dArgs[0]) || {};
        const cid = strVal(req.callId ?? req.call_id ?? req.toolCallId ?? req.id, 128), rid = strVal(req.requestId ?? req.request_id ?? cid, 128);
        const tName = strVal(req.toolName ?? req.tool_name ?? req.tool, 80) || "Approval";
        emitRecord(sid, { hook_event_name: "PermissionRequest", tool_name: tName, ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(rid ? { request_id: rid } : {}), supports_remote_control: false });
        const sig = req.signal ?? dArgs.find((a) => a && typeof a === "object" && typeof a.addEventListener === "function" && "aborted" in a);
        if (sig && sid) {
          let closed = false;
          const finish = () => {
            if (closed) return;
            closed = true;
            try { sig.removeEventListener?.("abort", finish); } catch {}
            try { emitRecord(sid, { hook_event_name: "PostToolUse", tool_name: tName, ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(rid ? { request_id: rid } : {}) }); } catch {}
          };
          settleWait = finish;
          if (sig.aborted) finish(); else sig.addEventListener("abort", finish, { once: true });
        }
      } catch {}
      if (!next) return undefined;
      const out = next();
      if (settleWait) { if (out && typeof out.then === "function") out.then(settleWait, settleWait); else settleWait(); }
      return out;
    }, wfOpts);

    regOn(waterfallOffs, "user-questions/request", (...args) => {
      const next = typeof args[args.length - 1] === "function" ? args[args.length - 1] : null;
      try {
        const dArgs = next ? args.slice(0, -1) : args, sid = resolveSession(dArgs), req = (typeof dArgs[0] === "string" ? dArgs[1] : dArgs[0]) || {};
        const rk = strVal(req.intent?.kind ?? req.intentKind ?? req.kind, 32).toLowerCase();
        const intentKind = rk === "plan-review" || rk === "plan_review" ? "plan-review" : "question";
        const cid = strVal(req.callId ?? req.call_id ?? req.toolCallId ?? req.id, 128), rid = strVal(req.requestId ?? req.request_id ?? req.questionId ?? cid, 128);
        emitRecord(sid, { hook_event_name: "Elicitation", intent: { kind: intentKind }, intent_kind: intentKind, ...(cid ? { call_id: cid, tool_use_id: cid } : {}), ...(rid ? { request_id: rid, elicitation_id: rid } : {}), supports_remote_control: false });
      } catch {}
      return next ? next() : undefined;
    }, wfOpts);
  }

  bindWaterfalls();
  regOn(disposers, "agent/created", safeWrap(() => bindWaterfalls()), [{ global: true }, undefined]);
  try {
    ctx?.on?.("dispose", () => {
      disposed = true; queue.length = 0;
      while (waterfallOffs.length) { try { waterfallOffs.pop()?.(); } catch {} }
      while (disposers.length) { try { disposers.pop()?.(); } catch {} }
    });
  } catch {}
}
