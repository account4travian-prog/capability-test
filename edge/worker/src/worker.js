"use strict";
/* Capability-test edge Worker: routing + Durable Object shell.
 *
 * All sitting logic lives in core.js (EdgeCore); this file only adapts
 * the Durable Object storage API to the core's store interface, checks
 * credentials, and routes requests. A single DO instance ("main") holds
 * the bundle, identities, sessions and one storage key per sitting
 * (the independent reviewer N-2) — sittings are rare and single-sitter, and the DO gives
 * the serialized, strongly consistent writes the commit-once state
 * machine and the event hash chain need (see README, storage decision).
 *
 * Public surface: the static client (assets) and /api/* (sitter session
 * required). /admin/* requires the MACHINE_TOKEN secret — a separate
 * credential, never a sitter code. The local machine is never publicly
 * reachable: it calls /admin/* outbound to push a bundle and pull run
 * records.
 */
import { EdgeCore } from "./core.js";

// Request-body cap for the sitter-facing /api/* routes (security
// audit F-3): a sitting request is a few hundred bytes; anything over
// 64 KB is refused before parsing, so an oversized body cannot spend
// the Durable Object's serialized request queue on JSON parsing.
// /admin/* is deliberately NOT capped here — the bundle push is
// legitimately larger than 64 KB.
const API_BODY_MAX_BYTES = 64 * 1024;

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

class DOStore {
  constructor(storage) { this.storage = storage; }
  async get(key) {
    const v = await this.storage.get(key);
    return v === undefined ? null : v;
  }
  async put(key, value) { await this.storage.put(key, value); }
  async putAll(entries) { await this.storage.put(entries); }
  async delete(key) { await this.storage.delete(key); }
}

export class CapTestDO {
  constructor(state, env) {
    // MANIFEST_SHA256 pins the release (the independent reviewer E-3), and the production
    // Worker REQUIRES it (the independent reviewer R-3): with the secret absent, bundle
    // ingest refuses outright rather than accepting any self-
    // consistent bundle.
    this.core = new EdgeCore(new DOStore(state.storage), undefined,
      { expectedManifestHash: env.MANIFEST_SHA256 || null,
        requireManifestPin: true });
    this.env = env;
    this.pending = Promise.resolve();
  }

  async _machineOk(request) {
    const token = request.headers.get("X-Machine-Token")
      || (request.headers.get("Authorization") || "").replace(/^Bearer /, "");
    if (!this.env.MACHINE_TOKEN || !token) return false;
    // Constant-time credential comparison (security audit F-1): hash
    // both sides and XOR-accumulate over the digest bytes, so the
    // check leaks nothing about where a wrong token diverges.
    const enc = new TextEncoder();
    const [presented, stored] = await Promise.all([
      crypto.subtle.digest("SHA-256", enc.encode(token)),
      crypto.subtle.digest("SHA-256", enc.encode(this.env.MACHINE_TOKEN)),
    ]);
    const a = new Uint8Array(presented), b = new Uint8Array(stored);
    let diff = 0;
    for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
    return diff === 0;
  }

  async _session(request) {
    const token = (request.headers.get("Authorization") || "").replace(/^Bearer /, "");
    if (!token) return null;
    const sess = await this.core.sessionFor(token);
    return sess ? { ...sess, token } : null;
  }

  fetch(request) {
    // A sitting action spans storage reads, hashing and writes. Keep the whole
    // operation in order, including requests from other tabs and heartbeats.
    const response = this.pending.then(() => this._fetch(request));
    this.pending = response.catch(() => {});
    return response;
  }

  async _fetch(request) {
    const url = new URL(request.url);
    const path = url.pathname;
    let body = {};
    if (request.method === "POST") {
      if (path.startsWith("/api/")) {
        // Sitter-facing routes: enforce the body cap BEFORE parsing
        // (security audit F-3). Admin routes keep the plain parse
        // below — the bundle push is larger than the cap.
        const text = await request.text();
        if (new TextEncoder().encode(text).length > API_BODY_MAX_BYTES) {
          return json({ error: "body_too_large" }, 413);
        }
        try {
          body = JSON.parse(text);
        } catch {
          return json({ error: "invalid_request" }, 400);
        }
      } else {
        try {
          body = await request.json();
        } catch {
          return json({ error: "invalid_request" }, 400);
        }
      }
      if (!body || typeof body !== "object" || Array.isArray(body)) {
        return json({ error: "invalid_request" }, 400);
      }
    }

    // ---------------------------------------------------------- admin
    if (path.startsWith("/admin/")) {
      if (!(await this._machineOk(request))) return json({ error: "unauthorized" }, 401);
      if (path === "/admin/bundle" && request.method === "POST") {
        const res = await this.core.ingestBundle(body);
        return json(res, res.ok ? 200 : 400);
      }
      if (path === "/admin/issue-code" && request.method === "POST") {
        const res = await this.core.issueCode(body.label, body.salt, body.code_hash);
        return json(res, res.ok ? 200 : 400);
      }
      if (path === "/admin/sittings" && request.method === "GET") {
        return json({ sittings: await this.core.listSittings() });
      }
      if (path === "/admin/registration" && request.method === "GET") {
        return json({ open: await this.core.registrationOpen() });
      }
      if (path === "/admin/registration" && request.method === "POST") {
        // Registration gate (Jordan ruling, 2026-12-02): the watcher
        // closes it at 5 finished sitters; Jordan reopens it manually. The
        // machine credential checked above is the only way in — no
        // sitter session can read or set the gate.
        if (typeof body.open !== "boolean") {
          return json({ error: "open must be a boolean" }, 400);
        }
        const reg = await this.core.setRegistration(body.open);
        return json({ ok: true, open: reg.open });
      }
      if (path === "/admin/publish-result" && request.method === "POST") {
        // Publish a scored sitting's sitter-facing summary (machine
        // credential only; built locally from the frozen report's
        // outputs — scores only, never judge data or item content).
        const res = await this.core.publishResult(
          body.sitting_id, body.summary, body.replace === true);
        return json(res, res.ok ? 200
          : res.error === "result_conflict" ? 409
          : res.error === "no_such_sitting" ? 404 : 400);
      }
      const voidMatch = path.match(/^\/admin\/void\/([0-9a-f]+)$/);
      if (voidMatch && request.method === "POST") {
        // Audited void of an abandoned sitting (the independent reviewer N-2): the closure
        // is appended to the sitting's own hash chain by the core.
        const res = await this.core.voidSitting(voidMatch[1]);
        return json(res, res.ok ? 200 : res.error === "no_such_sitting" ? 404 : 400);
      }
      const runMatch = path.match(/^\/admin\/runs\/([0-9a-f]+)$/);
      if (runMatch && request.method === "GET") {
        const record = await this.core.getRunRecord(runMatch[1]);
        if (!record) return json({ error: "no finished run record for that sitting" }, 404);
        return json(record);
      }
      return json({ error: "not found" }, 404);
    }

    // ---------------------------------------------------------- public
    if (path === "/api/login" && request.method === "POST") {
      const res = await this.core.login(body.label, body.code);
      return json(res, res.ok ? 200 : res.error === "interrupted" ? 503 : 401);
    }
    if (path === "/api/issue-code" && request.method === "POST") {
      // Public self-serve issuance (no session yet): the core enforces
      // the per-label cooldown, the per-IP window and the daily cap.
      const res = await this.core.selfIssue(
        body.label, request.headers.get("CF-Connecting-IP") || "", body.website);
      const limited = ["cooldown", "ip_limit", "daily_cap"].includes(res.error);
      const status = res.ok ? 200 : limited ? 429
        : res.error === "registration_paused" ? 403 : 400;
      return json(res, status);
    }

    const sess = await this._session(request);
    if (!sess) return json({ error: "unauthorized" }, 401);

    if (path === "/api/start-view" && request.method === "GET") {
      return json(await this.core.startView());
    }
    const sid = await this.core.sittingForSession(sess);
    if (path === "/api/state" && ["GET", "POST"].includes(request.method)) {
      return json(sid ? await this.core.stateOrStatus(sid) : await this.core.startView());
    }
    if (request.method !== "POST") return json({ error: "method_not_allowed" }, 405);
    if (path === "/api/sign-out") {
      await this.core.dropSession(sess.token);
      return json({ ok: true });
    }
    if (path === "/api/start" && request.method === "POST") {
      if (sid) return json(await this.core.state(sid));
      const view = await this.core.startSitting(sess.label, body.device || "");
      if (view.sitting_id) await this.core.bindSession(sess.token, view.sitting_id);
      return json(view);
    }
    if (!sid) return json({ error: "no sitting bound to this session" }, 400);
    const routes = {
      "/api/heartbeat": () => this.core.heartbeat(sid),
      "/api/submit": () => this.core.submit(sid, body.item_id, body.answer),
      "/api/idk": () => this.core.idk(sid, body.item_id),
      "/api/clarification": () => this.core.clarification(sid, body.item_id),
      "/api/show-again": () => this.core.showAgain(sid),
      "/api/confidence-save": () => this.core.confidenceSave(sid, body.selections || {}, body.domain),
      "/api/confidence-submit": () => this.core.confidenceSubmit(sid, body.selections || {}, body.domain),
      "/api/continue": () => this.core.continueNext(sid),
      "/api/break": () => this.core.takeBreak(sid),
      "/api/resume": () => this.core.resumeBreak(sid),
      "/api/resume-interruption": () => this.core.resumeInterruption(sid),
      "/api/end": () => this.core.endSitting(sid),
      "/api/pause": () => this.core.pause(sid, sess.token),
    };
    const handler = routes[path];
    if (!handler) return json({ error: "not found" }, 404);
    return json(await handler());
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/admin/")) {
      const stub = env.CAPTEST.get(env.CAPTEST.idFromName("main"));
      return stub.fetch(request);
    }
    return env.ASSETS.fetch(request);
  },
};
