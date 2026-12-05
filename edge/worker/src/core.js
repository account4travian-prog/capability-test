"use strict";
/* Capability-test EDGE sitting core (Cloudflare Worker / Durable Object).
 *
 * Environment-agnostic: storage and clock are injected, so the exact same
 * code runs inside the Durable Object (worker.js) and under the Node test
 * harness (tests/harness.mjs). It mirrors src/presenter.py's semantics —
 * zero feedback, one item per screen, fixed domain order, confidence
 * screens, break mechanics, fail-closed integrity behaviour, fixed event
 * strings — with ONE deliberate, Jordan-ruled departure (2026-12-02):
 * the 90:00 deadline is accumulated ACTIVE time, not wall-clock time
 * (see README delta D-1). Active time accrues only while the sitting
 * page is open and checking in.
 *
 * This file contains NO item content, keys, rubrics or judge data. The
 * presentation arrives as an uploaded, hash-verified bundle.
 */

// ------------------------------------------------------------ constants
// Mirrored from src/presenter.py (values and fixed strings verbatim).
const DEADLINE_MS = 90 * 60 * 1000;          // presenter DEADLINE_S = 90*60
const CONFIDENCE_TIMEOUT_MS = 30 * 1000;     // CONFIDENCE_TIMEOUT_S = 30
const HEARTBEAT_MS = 5000;                   // edge: client check-in cadence
const GAP_CAP_MS = 2 * HEARTBEAT_MS;         // jitter tolerance on check-ins
const LOGIN_MAX_FAILURES = 5;                // then lockout (edge addition)
const LOGIN_LOCKOUT_MS = 15 * 60 * 1000;     // edge addition, documented

// Self-serve code issuance (Jordan ruling, 2026-12-02): a visitor can
// request a code for their own name from the sign-in page. The code is
// system-generated (never user-chosen), shown once on screen, and stored
// only as a salted hash — the same record shape as an admin-issued code,
// tagged source: "self". The limits below are implementer's choices for
// basic spam protection, flagged for the delta review.
const SELF_ISSUE_COOLDOWN_MS = 15 * 60 * 1000;      // per label between issues
const SELF_ISSUE_IP_LIMIT = 5;                      // per IP per window
const SELF_ISSUE_IP_WINDOW_MS = 60 * 60 * 1000;     // one hour
const SELF_ISSUE_DAILY_CAP = 25;                    // self-issues per day, all labels
const SELF_ISSUE_TTL_MS = 7 * 24 * 60 * 60 * 1000;  // unused self codes expire

// Sitter identity (Jordan ruling, 2026-12-02): the identity is a LABEL
// — a name or word the sitter chooses ("Jordan", "Test"). No email is
// collected or needed anywhere. Labels are NOT case sensitive: every
// entry point normalizes with trim + lowercase, and the normalized form
// is the storage key and the value bound into the record. A label is
// 1–40 characters of letters, digits, spaces, hyphens, apostrophes and
// periods; anything else is refused at issue time. (Login only
// normalizes — it never validates — so pre-ruling identities, whose
// keys are email-shaped strings, still resolve.)
const LABEL_MAX_CHARS = 40;
const LABEL_PATTERN = /^[\p{L}\p{N} .'’-]+$/u;

function normalizeLabel(raw) {
  return String(raw ?? "").trim().toLowerCase();
}

function labelIsValid(label) {
  return label.length > 0
    && [...label].length <= LABEL_MAX_CHARS
    && LABEL_PATTERN.test(label);
}

// Registration gate (Jordan ruling, 2026-12-02): a watcher counts
// sitters every 10 minutes; at 20 sitters new sitters are disallowed
// until Jordan reopens registration manually. The gate lives in the
// Durable Object (key "registration"), defaults OPEN, and can be read
// or set only through the machine credential. Closing it refuses
// self-issue and the starting of a NEW sitting — nothing else:
// in-progress sittings resume and finish, closed sittings keep their
// status/results screens, sign-in works, and every admin path works.
const REGISTRATION_PAUSED_MESSAGE = ("Registration is paused while results "
  + "are reviewed. If you already have a code, you can still sign in.");

// Bundle allowlist (the independent reviewer edge delta review, E-3): ingest accepts exactly
// these four files, and SHA256SUMS must pin every one of them except the
// sums file itself (a file cannot pin its own hash). Anything else — in
// particular any scoring-inputs file — is refused, so "scoring inputs
// never leave the local machine" is enforced at the edge too, not only
// by the pusher.
const BUNDLE_FILES = ["presentation.json", "manifest.json",
                      "SHA256SUMS.txt", "screen-feasibility.json"];
// Presentation field allowlists (E-3): the presentation may carry only
// the fields the presenter renders. An unlisted field anywhere — a key,
// a rubric, judge data — refuses the bundle.
const PRESENTATION_FIELDS = ["domains", "form_id", "purpose"];
const DOMAIN_FIELDS = ["domain", "items", "title"];
const ITEM_FIELDS = ["aid", "control", "facet", "item_id", "prompt", "rung", "stimulus"];
const CONTROL_FIELDS = ["fields", "options", "type"];

function checkFields(obj, allowed, where) {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
    return where + " is not an object";
  }
  for (const key of Object.keys(obj)) {
    if (!allowed.includes(key)) return where + " carries unlisted field " + key;
  }
  return null;
}

function checkTypes(obj, spec, where) {
  // Value type checks for allowlisted fields (the independent reviewer R-3): a field may be
  // allowlisted by name yet still smuggle structure in its value — an
  // option object carrying a "correct" flag, say. spec maps field name
  // to "string" or "string-list"; fields are checked only when present.
  for (const [field, kind] of Object.entries(spec)) {
    if (!(field in obj)) continue;
    const value = obj[field];
    if (kind === "string" && typeof value !== "string") {
      return where + " field " + field + " is not a string";
    }
    if (kind === "string-list"
        && (!Array.isArray(value)
            || value.some(v => typeof v !== "string"))) {
      return where + " field " + field + " is not a list of strings";
    }
  }
  return null;
}

// Start instructions: the frozen local presenter's text, with the two
// clock claims replaced under Jordan's wording ruling (2026-12-02) —
// under the active-time model (delta D-1) "90 minutes, including
// breaks" and "The clock keeps running" were literally false. Every
// other sentence is verbatim.
const START_INSTRUCTIONS = ("You have 90 minutes of active time. Work "
  + "independently. Use the supplied calculator in the "
  + "quantitative domain. You may use blank scratch paper "
  + "throughout. Use no other aids. Submit locks each "
  + "answer. You can choose \u2018I don\u2019t know\u2019. "
  + "Breaks are available between domains. The timer runs "
  + "only while you are working; you may pause and resume, "
  + "and paused time does not count.");
const EXPECTATION = ("NO RELIABLE WEAKEST is the expected outcome of this short "
  + "test. You can still leave with a task to practise. A fresh "
  + "probe can check whether the difficulty repeats.");
const HONOUR_FOOTER = ("self-administered under an honour protocol; no technical "
  + "barrier to assistance existed");
const CLARIFICATION_RESPONSE = ("Use the item as written. You may submit your "
  + "answer or choose \u2018I don\u2019t know\u2019.");
const EMPTY_SUBMISSION = "Enter an answer or choose \u2018I don\u2019t know\u2019.";
const CONFIDENCE_PROMPT = ("How likely is each answer to earn full credit? Choose "
  + "0%, 25%, 50%, 75%, or 100% for each answer. You may "
  + "leave any blank.");
const CONFIDENCE_CHOICES = [0, 25, 50, 75, 100];
const SITTING_CLOSED = "Sitting closed.";
const ADMIN_INTERRUPTED = "Administration interrupted.";

// ------------------------------------------------------------ utilities
function canonical(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  const keys = Object.keys(value).sort();
  return "{" + keys.map(k => JSON.stringify(k) + ":" + canonical(value[k])).join(",") + "}";
}

async function sha256hex(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, "0")).join("");
}

function constantTimeEqual(a, b) {
  // Constant-time equality for secret-bearing comparisons (security
  // audit F-1): the loop always runs over the full length and folds
  // every byte difference into one accumulator, so the comparison
  // leaks nothing about WHERE two values diverge. Used only where one
  // side is a secret or a digest of one — the code hash at login and
  // the release pin at ingest — where both sides are SHA-256 hex
  // digests, so the length folded in is a digest length, not secret
  // material. (Integrity comparisons over public data — bundle sums,
  // the event hash chain — are not credential checks and keep plain
  // equality.)
  const sa = String(a ?? ""), sb = String(b ?? "");
  let diff = sa.length ^ sb.length;
  const n = Math.max(sa.length, sb.length);
  for (let i = 0; i < n; i++) {
    diff |= (sa.charCodeAt(i) || 0) ^ (sb.charCodeAt(i) || 0);
  }
  return diff === 0;
}

function randomHex(bytes) {
  const buf = new Uint8Array(bytes);
  crypto.getRandomValues(buf);
  return [...buf].map(b => b.toString(16).padStart(2, "0")).join("");
}

function randomDigits(count) {
  // System-generated code digits (never user-chosen).
  const buf = new Uint8Array(count);
  crypto.getRandomValues(buf);
  return [...buf].map(b => String(b % 10)).join("");
}

function answerPresent(answer, control) {
  // Presence validation only — mirrors presenter._answer_present.
  if (!answer || typeof answer !== "object") return false;
  if (control.type === "single_select") {
    const index = answer.selected_index;
    return Number.isInteger(index) && index >= 0 && index < control.options.length;
  }
  if (control.type === "short_answer") {
    return typeof answer.text === "string" && answer.text.trim().length > 0;
  }
  return Boolean(control.type === "two_fields" && answer.fields &&
    control.fields.some(field => typeof answer.fields[field] === "string" &&
      answer.fields[field].trim().length > 0));
}

function parseSums(text) {
  const map = {};
  for (const line of String(text).split("\n")) {
    const m = line.trim().match(/^([0-9a-f]{64})\s+(.+)$/);
    if (m) map[m[2].trim()] = m[1];
  }
  return map;
}

// ------------------------------------------------------------ hash chain
async function chainGenesis(sittingId, manifestHash) {
  return sha256hex("captest-edge-genesis:" + sittingId + ":" + manifestHash);
}

// The scored-payload digest committed into the sitting_closed event
// (the independent reviewer E-1): binds everything that gets scored — the responses, the
// confidence ratings, and the header fields a mutation could otherwise
// rewrite freely (label, close reason, accumulated active time). The
// pull-side verifier (edge/local/captest_edge.py) recomputes this with
// the identical canonical form.
async function scoredDigest(parts) {
  return sha256hex(canonical({
    label: parts.label, form_id: parts.form_id,
    close_reason: parts.close_reason,
    accumulated_active_ms: parts.accumulated_active_ms,
    responses: parts.responses, confidence: parts.confidence,
  }));
}

async function verifyChain(record) {
  // Full verification of a CLOSED run record: the event hash chain, the
  // genesis binding, the payload bindings and the closure digests
  // (the independent reviewer E-1/E-2). A record in the pre-fix format — no per-answer
  // hashes, no closure digests, no close_head — does not verify: it is
  // legacy/unbound and must not be scored.
  if (!record || !Array.isArray(record.events) || record.events.length === 0) {
    return false;
  }
  if (!Array.isArray(record.responses) || !record.confidence) return false;
  let prev = await chainGenesis(record.sitting_id, record.manifest_hash);
  const committed = new Map();  // item_id -> response_committed event
  let closedEvents = 0;
  for (let i = 0; i < record.events.length; i++) {
    const ev = record.events[i];
    if (ev.seq !== i) return false;
    if (ev.prev_hash !== prev) return false;
    const { hash, ...rest } = ev;
    const expect = await sha256hex(prev + "\n" + canonical(rest));
    if (expect !== hash) return false;
    prev = hash;
    if (ev.type === "response_committed") {
      if (committed.has(ev.item_id)) return false;
      committed.set(ev.item_id, ev);
    }
    if (ev.type === "sitting_closed") closedEvents += 1;
    if (ev.type === "confidence_locked" || ev.type === "confidence_auto_locked") {
      // The lock event carries the domain's full ratings map as locked;
      // it must agree with the record's confidence map (E-1).
      if (!ev.ratings || typeof ev.ratings !== "object") return false;
      for (const [itemId, rating] of Object.entries(ev.ratings)) {
        if (record.confidence[itemId] !== rating) return false;
      }
    }
  }
  if (prev !== record.last_hash) return false;
  // Genesis binding: the first event names the sitter and the form.
  const first = record.events[0];
  if (first.type !== "sitting_started") return false;
  if (first.label !== record.label || first.form_id !== record.form_id) return false;
  // The identity's source is part of the genesis binding (the independent reviewer N-1):
  // every record states whether its label was admin-issued or merely
  // self-asserted, and the header must agree with the chained event.
  if (first.identity_source !== record.identity_source) return false;
  if (!first.presentation_sha256) return false;
  // Terminal binding (E-2): exactly one sitting_closed, in last place,
  // and the record's head equals the head the closure itself recorded —
  // a truncated tail cannot satisfy both.
  const last = record.events[record.events.length - 1];
  if (last.type !== "sitting_closed" || closedEvents !== 1) return false;
  if (record.close_head !== record.last_hash) return false;
  if (last.reason !== record.close_reason) return false;
  if (last.accumulated_active_ms !== record.accumulated_active_ms) return false;
  // Payload binding (E-1): every scored response is hash-bound to the
  // answer committed at answer time.
  for (const resp of record.responses) {
    const ev = committed.get(resp.item_id);
    if (resp.status === "missing") {
      if (ev || resp.answer !== null) return false;
      continue;
    }
    if (!ev) return false;
    if (await sha256hex(canonical(resp.answer)) !== ev.answer_sha256) return false;
    if ((ev.explicit_idk === true) !== (resp.status === "idk")) return false;
    committed.delete(resp.item_id);
  }
  if (committed.size !== 0) return false;
  // Closure digests over the scored payload (E-1).
  if (last.responses_sha256 !== await sha256hex(canonical(record.responses))) return false;
  if (last.confidence_sha256 !== await sha256hex(canonical(record.confidence))) return false;
  if (last.scored_sha256 !== await scoredDigest(record)) return false;
  // Break-time header fields are derived from the break events
  // (the independent reviewer W-1, R-1 style): the count and the total wall-clock break
  // duration in the header must recompute from the chained events.
  const breakEvents = record.events.filter(e => e.type === "break");
  const breakMs = breakEvents.reduce((sum, e) => sum
    + (typeof e.duration_ms === "number" ? e.duration_ms
       : (e.seconds || 0) * 1000), 0);
  if (record.break_count !== breakEvents.length) return false;
  if (record.break_ms_observed !== breakMs) return false;
  return true;
}

// ------------------------------------------------------------ core
class EdgeCore {
  constructor(store, nowFn, options = {}) {
    this.store = store;               // async get(key)/put(key, value)
    this.now = nowFn || (() => Date.now());
    // Optional release pin (the independent reviewer E-3): when the Worker carries a
    // MANIFEST_SHA256 secret, ingest refuses any bundle whose manifest
    // hash differs — a leaked machine token then cannot swap the form.
    this.expectedManifestHash = options.expectedManifestHash || null;
    // Production pin requirement (the independent reviewer R-3): the Worker sets this, so
    // an unpinned production deploy refuses ingest outright instead of
    // silently accepting any self-consistent bundle.
    this.requireManifestPin = options.requireManifestPin || false;
  }

  // ---------------------------------------------------------- bundle
  async ingestBundle(envelope) {
    // envelope: {files: {name: utf8 text}, advance_message: string|null}
    const files = (envelope && envelope.files) || {};
    // Allowlist (E-3): exactly the four bundle files, nothing else.
    for (const name of Object.keys(files)) {
      if (!BUNDLE_FILES.includes(name)) {
        return { ok: false, error: "unexpected file in bundle: " + name };
      }
    }
    for (const name of BUNDLE_FILES) {
      if (typeof files[name] !== "string") {
        return { ok: false, error: "bundle missing " + name };
      }
    }
    const sums = parseSums(files["SHA256SUMS.txt"]);
    const hashes = {};
    for (const [name, text] of Object.entries(files)) {
      hashes[name] = await sha256hex(text);
      // SUMS must pin every uploaded file (the sums file itself is the
      // one exception — it cannot carry its own hash).
      if (name !== "SHA256SUMS.txt" && sums[name] !== hashes[name]) {
        return { ok: false, error: "SHA256SUMS does not pin " + name };
      }
    }
    let manifest, feasibility, presentation;
    try {
      manifest = JSON.parse(files["manifest.json"]);
      feasibility = JSON.parse(files["screen-feasibility.json"]);
      presentation = JSON.parse(files["presentation.json"]);
    } catch (e) {
      return { ok: false, error: "bundle JSON unreadable: " + e.message };
    }
    // Field allowlists (E-3): the presentation carries only the fields
    // the presenter renders — no keys, rubrics or judge data ride along.
    // Value types are checked too (R-3): options and fields must be
    // lists of plain strings, and the text fields plain strings, so an
    // allowlisted field cannot smuggle structure in its value.
    let fieldError = checkFields(presentation, PRESENTATION_FIELDS, "presentation.json")
      || checkTypes(presentation, { form_id: "string", purpose: "string" },
                    "presentation.json");
    if (!fieldError && !Array.isArray(presentation.domains)) {
      fieldError = "presentation.json domains is not a list";
    }
    if (!fieldError) {
      for (const dom of presentation.domains) {
        fieldError = checkFields(dom, DOMAIN_FIELDS, "presentation domain")
          || checkTypes(dom, { domain: "string", title: "string" },
                        "presentation domain");
        if (!fieldError && !Array.isArray(dom.items)) {
          fieldError = "presentation domain items is not a list";
        }
        if (fieldError) break;
        for (const item of dom.items) {
          fieldError = checkFields(item, ITEM_FIELDS, "presentation item")
            || checkTypes(item, { item_id: "string", prompt: "string",
                                  stimulus: "string" }, "presentation item")
            || checkFields(item && item.control, CONTROL_FIELDS, "presentation control")
            || checkTypes(item && item.control,
                          { type: "string", options: "string-list",
                            fields: "string-list" }, "presentation control");
          if (fieldError) break;
        }
        if (fieldError) break;
      }
    }
    if (fieldError) return { ok: false, error: fieldError };
    if (manifest.purpose !== "battery") {
      return { ok: false, error: "manifest purpose is not battery" };
    }
    if (!manifest.files || manifest.files["presentation.json"] !== hashes["presentation.json"]) {
      return { ok: false, error: "manifest does not pin presentation.json" };
    }
    if (manifest.files["screen-feasibility.json"]
        && manifest.files["screen-feasibility.json"] !== hashes["screen-feasibility.json"]) {
      return { ok: false, error: "manifest does not pin screen-feasibility.json" };
    }
    // The advance notice is cross-checked between the pusher's envelope
    // (computed on the machine with the frozen engine) and the committed,
    // hash-verified screen-feasibility.json. The Worker never invents it.
    const committed = feasibility.advance_message ?? null;
    if ((envelope.advance_message ?? null) !== committed) {
      return { ok: false, error: "advance_message does not match committed feasibility file" };
    }
    const sittings = await this._allSittings();
    if (Object.values(sittings).some(s => !s.closed)) {
      return { ok: false, error: "a sitting is in progress; bundle replacement refused" };
    }
    const manifestHash = await sha256hex(files["manifest.json"]);
    if (this.requireManifestPin && !this.expectedManifestHash) {
      return { ok: false, error: "manifest_pin_required: MANIFEST_SHA256 "
              + "is not set on the Worker; ingest refused" };
    }
    if (this.expectedManifestHash
        && !constantTimeEqual(manifestHash, this.expectedManifestHash)) {
      return { ok: false, error: "manifest hash does not match the pinned release" };
    }
    const bundle = {
      files, manifest_hash: manifestHash,
      form_id: manifest.form_id || presentation.form_id || null,
      advance_message: committed,
      ingested_at_ms: this.now(),
    };
    await this.store.put("bundle", bundle);
    return { ok: true, manifest_hash: bundle.manifest_hash, form_id: bundle.form_id };
  }

  async _bundle() { return this.store.get("bundle"); }

  // ---------------------------------------------------------- registration gate
  // Stored as a single small value; absent means OPEN (the default —
  // a fresh deploy must not silently block the sitters it was built
  // for). Only the machine credential reaches these (worker.js routes
  // them under /admin/*); no sitter-facing path reads or sets it.
  async registrationOpen() {
    const reg = await this.store.get("registration");
    return !reg || reg.open !== false;
  }

  async setRegistration(open) {
    const value = { open: Boolean(open), updated_ms: this.now() };
    await this.store.put("registration", value);
    return value;
  }
  async _verifyBundle(bundle) {
    // Mirror of presenter._verify_presentation: the served presentation
    // must still hash to what the manifest and sums pin.
    if (!bundle) return false;
    try {
      const manifest = JSON.parse(bundle.files["manifest.json"]);
      const actual = await sha256hex(bundle.files["presentation.json"]);
      if (manifest.files["presentation.json"] !== actual) return false;
      const sums = parseSums(bundle.files["SHA256SUMS.txt"]);
      if (sums["presentation.json"] !== actual) return false;
      if ((await sha256hex(bundle.files["manifest.json"])) !== bundle.manifest_hash) return false;
      return true;
    } catch (e) { return false; }
  }

  // ---------------------------------------------------------- identities
  async _boundSittingId(ident) {
    // The sitting an identity is bound to, or null. A VOIDED sitting
    // annuls the binding (the independent reviewer N-1/N-2): its record stays in storage,
    // closed and verifiable, but the label is released — a re-issue
    // then starts the sitter fresh instead of resuming them into an
    // annulled (possibly a stranger's) sitting.
    if (!ident || !ident.sitting_id) return null;
    const st = await this._loadSitting(ident.sitting_id);
    if (!st) return null;
    if (st.closed && st.close_reason === "voided") return null;
    return ident.sitting_id;
  }

  async issueCode(label, salt, codeHash) {
    label = normalizeLabel(label);
    if (!labelIsValid(label)) {
      return { ok: false, error: "invalid_label" };
    }
    if (!salt || !/^[0-9a-f]{64}$/.test(codeHash || "")) {
      return { ok: false, error: "label, salt and sha256 code hash required" };
    }
    const identities = (await this.store.get("identities")) || {};
    const existing = identities[label];
    // Identity custody (the independent reviewer N-1): self-issue needs no proof that the
    // label belongs to the requester, so a stranger can hold a sitting
    // under an invited sitter's label. An admin code issued onto that
    // identity would resume the invited sitter inside the stranger's
    // sitting and attribute the stranger's answers to them. Refuse;
    // the remedy is to void the stranger's sitting first (which
    // releases the label).
    if (existing && existing.source === "self"
        && await this._boundSittingId(existing)) {
      return { ok: false, error: "label_held_by_self_issued_sitting" };
    }
    identities[label] = {
      label, salt, code_hash: codeHash,
      sitting_id: await this._boundSittingId(existing),
      failed_attempts: 0, locked_until_ms: 0,
      source: "admin", issued_at_ms: this.now(), last_issue_ms: this.now(),
      expires_at_ms: null,
    };
    // Re-issue invalidates the identity's live sessions (the independent reviewer E-6): a
    // session minted under the old code must not survive the new one.
    const sessions = await this._sessionsWithout(label);
    await this.store.putAll({ identities, sessions });
    return { ok: true, label };
  }

  // The label a stored session belongs to. Sessions minted before the
  // label ruling carry the identifier under the old "email" key; they
  // resolve to the same normalized label.
  _sessionLabel(session) {
    return session.label ?? session.email ?? null;
  }

  async _sessionsWithout(label) {
    const sessions = (await this.store.get("sessions")) || {};
    for (const [key, session] of Object.entries(sessions)) {
      if (this._sessionLabel(session) === label) delete sessions[key];
    }
    return sessions;
  }

  // Self-serve issuance from the public sign-in page (Jordan ruling,
  // 2026-12-02). No message is sent and there is no confirmation step:
  // the generated code is returned once so the page can show it, and
  // only its salted hash is stored. Every refusal is a distinct error
  // code the client renders as a plain message — nothing fails
  // silently. Only successful issues count against the IP window and
  // the daily cap.
  async selfIssue(label, ip, honeypot) {
    // Honeypot: the form carries a field humans never see or fill. A
    // filled one gets the same generic refusal as any other bad request.
    if (honeypot) return { ok: false, error: "issue_refused" };
    // Registration gate (Jordan ruling, 2026-12-02): while paused, no
    // new codes are self-issued. The client renders the refusal as the
    // plain paused message; existing codes and sittings are unaffected.
    if (!(await this.registrationOpen())) {
      return { ok: false, error: "registration_paused" };
    }
    label = normalizeLabel(label);
    if (!labelIsValid(label)) {
      return { ok: false, error: "invalid_label" };
    }
    const now = this.now();
    const identities = (await this.store.get("identities")) || {};
    const existing = identities[label];
    if (existing) {
      // One active code per label. A label with a sitting (open or
      // closed) is never re-issued here — a fresh code would hand the
      // sitting to whoever asked. A voided sitting annuls the binding
      // (see _boundSittingId) and does not block. An admin-issued code
      // is deliberate and likewise stays the only code for that label.
      if (await this._boundSittingId(existing)) {
        return { ok: false, error: "already_has_sitting" };
      }
      if (existing.source !== "self") return { ok: false, error: "already_issued" };
      const since = now - (existing.last_issue_ms || 0);
      if (since < SELF_ISSUE_COOLDOWN_MS) {
        return { ok: false, error: "cooldown",
                 retry_after_ms: SELF_ISSUE_COOLDOWN_MS - since };
      }
    }
    const stats = (await this.store.get("issue_stats"))
      || { ips: {}, day: "", day_count: 0 };
    const day = new Date(now).toISOString().slice(0, 10);
    if (stats.day !== day) { stats.day = day; stats.day_count = 0; }
    if (stats.day_count >= SELF_ISSUE_DAILY_CAP) {
      return { ok: false, error: "daily_cap" };
    }
    const ipKey = String(ip || "unknown");
    const recent = (stats.ips[ipKey] || [])
      .filter(t => now - t < SELF_ISSUE_IP_WINDOW_MS);
    if (recent.length >= SELF_ISSUE_IP_LIMIT) {
      return { ok: false, error: "ip_limit",
               retry_after_ms: recent[0] + SELF_ISSUE_IP_WINDOW_MS - now };
    }
    const code = randomDigits(8);
    const salt = randomHex(8);
    identities[label] = {
      label, salt, code_hash: await sha256hex(salt + ":" + code),
      sitting_id: null, failed_attempts: 0, locked_until_ms: 0,
      source: "self", issued_at_ms: now, last_issue_ms: now,
      expires_at_ms: now + SELF_ISSUE_TTL_MS,
    };
    recent.push(now);
    stats.ips[ipKey] = recent;
    for (const key of Object.keys(stats.ips)) {
      stats.ips[key] = stats.ips[key]
        .filter(t => now - t < SELF_ISSUE_IP_WINDOW_MS);
      if (!stats.ips[key].length) delete stats.ips[key];
    }
    stats.day_count += 1;
    // Re-issue invalidates the identity's live sessions (the independent reviewer E-6).
    const sessions = await this._sessionsWithout(label);
    await this.store.putAll({ identities, issue_stats: stats, sessions });
    return { ok: true, label, code };
  }

  async _newSession(label, sittingId) {
    const token = randomHex(32);
    const sessions = (await this.store.get("sessions")) || {};
    for (const [key, session] of Object.entries(sessions)) {
      if (this._sessionLabel(session) === label) delete sessions[key];
    }
    sessions[await sha256hex(token)] = { label, sitting_id: sittingId, created_ms: this.now() };
    await this.store.put("sessions", sessions);
    return token;
  }

  async sessionFor(token) {
    if (!token) return null;
    const sessions = (await this.store.get("sessions")) || {};
    const session = sessions[await sha256hex(token)] || null;
    // Pre-ruling sessions carry the identifier under "email"; surface
    // it under "label" so every caller sees one field name.
    if (session && session.label === undefined && session.email !== undefined) {
      return { ...session, label: session.email };
    }
    return session;
  }

  async sittingForSession(session) {
    const identities = (await this.store.get("identities")) || {};
    return session.sitting_id || identities[this._sessionLabel(session)]?.sitting_id || null;
  }

  async bindSession(token, sittingId) {
    const key = await sha256hex(token);
    const sessions = (await this.store.get("sessions")) || {};
    if (sessions[key]) {
      sessions[key].sitting_id = sittingId;
      await this.store.put("sessions", sessions);
    }
  }

  async dropSession(token) {
    const sessions = (await this.store.get("sessions")) || {};
    delete sessions[await sha256hex(token)];
    await this.store.put("sessions", sessions);
  }

  async login(label, code) {
    // Login normalizes exactly as issue does (trim + lowercase), so
    // any case variant of the label finds the identity. It does not
    // charset-validate: pre-ruling identities have email-shaped keys
    // and must still resolve; an unknown label is simply invalid_code.
    label = normalizeLabel(label);
    const identities = (await this.store.get("identities")) || {};
    const ident = identities[label];
    const now = this.now();
    if (!ident) return { ok: false, error: "invalid_code" };
    if (ident.locked_until_ms > now) {
      return { ok: false, error: "locked", locked_until_ms: ident.locked_until_ms };
    }
    const candidate = await sha256hex(ident.salt + ":" + String(code || ""));
    if (!constantTimeEqual(candidate, ident.code_hash)) {
      ident.failed_attempts += 1;
      if (ident.failed_attempts >= LOGIN_MAX_FAILURES) {
        ident.locked_until_ms = now + LOGIN_LOCKOUT_MS;
        ident.failed_attempts = 0;
        await this.store.put("identities", identities);
        return { ok: false, error: "locked", locked_until_ms: ident.locked_until_ms };
      }
      await this.store.put("identities", identities);
      return { ok: false, error: "invalid_code" };
    }
    // An unused self-issued code expires SELF_ISSUE_TTL_MS after issue;
    // admin-issued codes never expire. Expiry is revealed only to a
    // caller presenting the correct code — a wrong code stays
    // invalid_code, and a code that started its sitting is used, not
    // unused, so it never expires mid-test.
    if (ident.source === "self" && !ident.sitting_id
        && ident.expires_at_ms && now > ident.expires_at_ms) {
      return { ok: false, error: "code_expired" };
    }
    ident.failed_attempts = 0;
    ident.locked_until_ms = 0;
    await this.store.put("identities", identities);
    if (!ident.sitting_id) {
      const bundle = await this._bundle();
      if (!bundle || !(await this._verifyBundle(bundle))) {
        return { ok: false, error: "interrupted", message: ADMIN_INTERRUPTED };
      }
      const token = await this._newSession(label, null);
      return { ok: true, token, view: this._startView(bundle) };
    }
    // Resume path: an existing sitting is re-entered exactly where it
    // left off. The wall-clock gap since the last check-in is recorded
    // as paused time; accumulated active time is NOT advanced by it
    // (beyond the single-interval fold inside _accrue).
    const st = await this._loadSitting(ident.sitting_id);
    if (!st) return { ok: false, error: "interrupted", message: ADMIN_INTERRUPTED };
    if (!st.closed) {
      const gapMs = Math.max(0, now - st.last_checkin_ms);
      await this._accrue(st, true);  // the resume event below records the gap
      if (st.paused) st.last_checkin_ms = now;
      st.paused = false;
      await this._appendEvent(st, "resume", {
        observed_gap_ms: gapMs, via: "login",
        accumulated_active_ms: st.accumulated_active_ms,
        ...this._locationFields(st),
      });
      await this._applyTimeRules(st);
      await this._saveSitting(st);
    }
    const token = await this._newSession(label, st.sitting_id);
    if (st.closed) {
      // A closed sitting no longer dead-ends at sign-in (Jordan
      // ruling, 2026-12-02): the sitter lands on their status screen —
      // the published results if scoring has finished, otherwise their
      // place in the scoring queue. (The expiry check above already
      // exempts any code that started a sitting: expiry applies only
      // to codes that never started one, so a label+code owning a
      // closed sitting can always sign back in here.)
      return { ok: true, token, view: await this.sittingStatus(st.sitting_id) };
    }
    return { ok: true, token, view: await this.state(st.sitting_id) };
  }

  _startView(bundle) {
    return {
      screen: "start",
      instructions: START_INSTRUCTIONS,
      expectation: EXPECTATION,
      feasibility_notice: bundle ? bundle.advance_message : null,
      footer: HONOUR_FOOTER,
      manifest_hash: bundle ? bundle.manifest_hash : null,
    };
  }

  async startView() {
    const bundle = await this._bundle();
    if (!bundle || !(await this._verifyBundle(bundle))) {
      return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    }
    return this._startView(bundle);
  }

  // ---------------------------------------------------------- sittings
  // Storage layout (the independent reviewer N-2): one key per sitting ("sitting:<id>")
  // plus a small shared index ("sittings_index": the list of ids).
  // The pre-fix layout kept every sitting in a single "sittings"
  // value, rewritten whole on every heartbeat; abandoned sittings
  // grew it without bound until writes failed. The legacy value is
  // migrated lazily on first access — each sitting copied byte-for-
  // byte to its own key, the index written, the legacy key deleted.
  // Migrated records keep their original content: the two live dummy
  // records remain pre-fix records and stay refused as legacy/unbound
  // at pull time.
  async _sittingIds() {
    const index = await this.store.get("sittings_index");
    if (Array.isArray(index)) return index;
    const legacy = await this.store.get("sittings");
    const ids = [];
    const entries = {};
    if (legacy && typeof legacy === "object") {
      for (const [id, st] of Object.entries(legacy)) {
        entries["sitting:" + id] = st;
        ids.push(id);
      }
    }
    entries.sittings_index = ids;
    await this.store.putAll(entries);
    if (legacy && this.store.delete) await this.store.delete("sittings");
    return ids;
  }

  async _allSittings() {
    const all = {};
    for (const id of await this._sittingIds()) {
      const st = await this.store.get("sitting:" + id);
      if (st) all[id] = st;
    }
    return all;
  }

  async _loadSitting(sittingId) {
    await this._sittingIds();
    return this.store.get("sitting:" + sittingId);
  }

  async _saveSitting(st) {
    const ids = await this._sittingIds();
    const entries = { ["sitting:" + st.sitting_id]: st };
    if (!ids.includes(st.sitting_id)) {
      entries.sittings_index = [...ids, st.sitting_id];
    }
    if (st.closed && !(await this.getRunRecord(st.sitting_id))) {
      entries["run:" + st.sitting_id] = this._runRecord(st);
    }
    await this.store.putAll(entries);
  }

  async _appendEvent(st, type, fields) {
    const ev = {
      seq: st.events.length, type,
      ts: new Date(this.now()).toISOString(), ts_ms: this.now(),
      ...(fields || {}),
    };
    ev.prev_hash = st.last_hash;
    ev.hash = await sha256hex(st.last_hash + "\n" + canonical(ev));
    st.events.push(ev);
    st.last_hash = ev.hash;
    return ev;
  }

  _locationFields(st) {
    // Which screen/item was on screen (the independent reviewer E-7), recorded on pause,
    // resume and checkin_gap events so a gap in the record is located,
    // not just measured.
    let itemId = null;
    if (st.screen === "item") {
      const dom = st.presentation.domains[st.domain_index];
      const item = dom && dom.items[st.item_index];
      itemId = item ? item.item_id : null;
    }
    return { screen: st.screen, item_id: itemId };
  }

  // Active-time accrual (delta D-1): fold the time since the last
  // check-in into accumulated_active_ms. A gap up to GAP_CAP_MS folds in
  // full (normal heartbeat jitter); a longer gap folds ONE heartbeat
  // interval only — the rest is paused time, recorded as a checkin_gap
  // event. Accumulated active time never decreases; the deadline never
  // resets.
  // Break screen (the independent reviewer W-1, Jordan's active-time ruling): time on the
  // between-domain break screen is NOT working time, so it never
  // accrues — whether the page stays open heartbeating or is closed
  // and re-entered. The break's wall-clock duration is recorded by the
  // break event itself (see _endBreak) and surfaces in the run record
  // as break time, separate from active time.
  async _accrue(st, silentGap = false) {
    const now = this.now();
    if (st.closed || st.interrupted || st.paused) { return; }
    if (st.screen === "break" || st.on_break) {
      st.last_checkin_ms = now;
      return;
    }
    const gap = now - st.last_checkin_ms;
    if (gap <= 0) { st.last_checkin_ms = now; return; }
    if (gap <= GAP_CAP_MS) {
      st.accumulated_active_ms += gap;
    } else {
      st.accumulated_active_ms += HEARTBEAT_MS;
      if (!silentGap) {
        await this._appendEvent(st, "checkin_gap", {
          observed_gap_ms: gap, folded_ms: HEARTBEAT_MS,
          accumulated_active_ms: st.accumulated_active_ms,
          ...this._locationFields(st),
        });
      }
    }
    st.last_checkin_ms = now;
  }

  async _applyTimeRules(st) {
    if (st.closed || st.interrupted) return;
    if (st.screen === "confidence" && !st.confidence_locked
        && st.confidence_open_active_ms !== null
        && st.accumulated_active_ms - st.confidence_open_active_ms
           >= CONFIDENCE_TIMEOUT_MS) {
      st.confidence_locked = true;
      st.screen = "domain_end";
      const dom = st.presentation.domains[st.domain_index];
      await this._appendEvent(st, "confidence_auto_locked",
        { domain: dom.domain, ratings: this._domainRatings(st, dom) });
    }
    if (st.accumulated_active_ms >= DEADLINE_MS) {
      await this._close(st, "timeout");
    }
    // NOTE (delta D-1): the local presenter's different-calendar-day
    // close is NOT carried over — under the pause model it would act as
    // an invented expiry on a paused sitting.
  }

  _domainRatings(st, dom) {
    // The domain's full confidence ratings map, as locked (the independent reviewer E-1).
    const ratings = {};
    for (const item of dom.items) {
      ratings[item.item_id] = st.confidence[item.item_id] ?? null;
    }
    return ratings;
  }

  _responsesArray(st) {
    // The scored responses in presentation order — one construction,
    // used by both the closure digest and the run record, so the digest
    // the closure commits to is over exactly what gets scored.
    const responses = [];
    for (const dom of st.presentation.domains) {
      for (const item of dom.items) {
        const resp = st.responses[item.item_id];
        responses.push(resp
          ? { item_id: item.item_id, status: resp.status, answer: resp.answer }
          : { item_id: item.item_id, status: "missing", answer: null });
      }
    }
    return responses;
  }

  async _close(st, reason) {
    // A sitting closed while on the break screen first ends the break,
    // so the break's duration is on the record (the independent reviewer W-1) whatever the
    // close reason — completion, early end, timeout or void.
    if (st.on_break || st.screen === "break") await this._endBreak(st);
    st.closed = true;
    st.close_reason = reason;
    st.screen = "closed";
    // The closure commits the scored payload into the chain (the independent reviewer E-1):
    // digests of the responses and the confidence map, plus a digest
    // over the whole scored record including the header fields. The
    // head hash after this event is written onto the sitting itself
    // (close_head, E-2/E-5) so the pull side has an anchor outside the
    // record it is checking.
    const responses = this._responsesArray(st);
    const closedEv = await this._appendEvent(st, "sitting_closed", {
      reason,
      accumulated_active_ms: st.accumulated_active_ms,
      responses_sha256: await sha256hex(canonical(responses)),
      confidence_sha256: await sha256hex(canonical(st.confidence)),
      scored_sha256: await scoredDigest({
        label: st.label, form_id: st.form_id, close_reason: reason,
        accumulated_active_ms: st.accumulated_active_ms,
        responses, confidence: st.confidence,
      }),
    });
    // finished_wall_ms IS the closing event's timestamp (the independent reviewer R-1):
    // the pull tool derives the header's wall-clock fields from the
    // event log and refuses on any mismatch, so they must agree by
    // construction, not by two separate clock reads.
    st.finished_wall_ms = closedEv.ts_ms;
    st.close_head = st.last_hash;
  }

  _runRecord(st) {
    const responses = this._responsesArray(st);
    const pauses = st.events.filter(e => e.type === "pause").length;
    const gapMs = st.events
      .filter(e => e.type === "resume" || e.type === "checkin_gap")
      .reduce((sum, e) => sum + (e.observed_gap_ms || 0), 0);
    // Break time (the independent reviewer W-1): derived from the break events, never from
    // active time. Each break event carries its wall-clock duration;
    // the header fields below are recomputed from them by both
    // verifiers (JS verifyChain and the Python pull, R-1 style).
    const breakEvents = st.events.filter(e => e.type === "break");
    const breakMs = breakEvents.reduce((sum, e) => sum
      + (typeof e.duration_ms === "number" ? e.duration_ms
         : (e.seconds || 0) * 1000), 0);
    return {
      sitting_id: st.sitting_id, label: st.label, device: st.device,
      identity_source: st.identity_source || null,
      form_id: st.form_id, manifest_hash: st.manifest_hash,
      started_wall_ms: st.started_wall_ms, finished_wall_ms: st.finished_wall_ms,
      total_wall_ms: st.finished_wall_ms - st.started_wall_ms,
      accumulated_active_ms: st.accumulated_active_ms,
      paused_gap_ms_observed: gapMs, pause_count: pauses,
      break_count: breakEvents.length, break_ms_observed: breakMs,
      close_reason: st.close_reason, closed: true,
      responses, confidence: st.confidence,
      events: st.events, last_hash: st.last_hash,
      close_head: st.close_head || null,
    };
  }

  async getRunRecord(sittingId) {
    return this.store.get("run:" + sittingId);
  }

  // ---------------------------------------------------------- results
  // Post-submission results + scoring queue (Jordan ruling,
  // 2026-12-02). A published result is a sitter-facing SUMMARY built
  // on the local machine from the frozen report's outputs — per-domain
  // scores, the overall figure and the practice-target lines, nothing
  // else. It is the only scoring-derived data that ever leaves the
  // local machine, and it reaches the edge only through the machine
  // credential (POST /admin/publish-result). A sitting's status is
  // visible only through that sitting's own label+code session: there
  // is no list endpoint and no cross-sitter position data.
  async publishResult(sittingId, summary, replace = false) {
    const st = await this._loadSitting(sittingId);
    if (!st) return { ok: false, error: "no_such_sitting" };
    if (!st.closed) return { ok: false, error: "sitting_not_closed" };
    if (st.close_reason === "voided") {
      return { ok: false, error: "voided_not_publishable" };
    }
    const record = await this.getRunRecord(sittingId);
    if (!record || !record.close_head) {
      // Only payload-bound records (the independent reviewer E-1/E-2 format) can carry a
      // result; the legacy dummy records predate the binding.
      return { ok: false, error: "legacy_unbound: record predates the "
              + "payload binding; not publishable" };
    }
    if (!summary || typeof summary !== "object" || Array.isArray(summary)
        || !Array.isArray(summary.domains)) {
      return { ok: false, error: "invalid_summary" };
    }
    if (summary.sitting_id !== sittingId) {
      return { ok: false, error: "summary_sitting_mismatch" };
    }
    const key = "result:" + sittingId;
    const existing = await this.store.get(key);
    if (existing) {
      // A second publish must agree with the first on every score, or
      // carry the explicit replace flag — a silently different result
      // for the same sitting is refused by name.
      const projection = s => canonical({
        domains: s.domains, overall: s.overall, practice: s.practice });
      if (projection(existing) === projection(summary)) {
        return { ok: true, sitting_id: sittingId,
                 already_published: true, replaced: false };
      }
      if (!replace) return { ok: false, error: "result_conflict" };
    }
    await this.store.put(key,
      { ...summary, published_at_ms: this.now() });
    return { ok: true, sitting_id: sittingId,
             already_published: false, replaced: Boolean(existing) };
  }

  async _queueRows() {
    // The scoring queue: closed sittings in the current payload-bound
    // record format, ordered by close time. Legacy records (no close
    // head — the two dummy sittings) and voided sittings never enter
    // it. Published sittings stay listed here; the position count
    // skips over them, which is what removes them from the queue.
    const rows = [];
    for (const st of Object.values(await this._allSittings())) {
      if (!st.closed || st.close_reason === "voided") continue;
      const record = await this.getRunRecord(st.sitting_id);
      if (!record || !record.close_head) continue;
      rows.push({ sitting_id: st.sitting_id,
                  finished_wall_ms: record.finished_wall_ms ?? 0 });
    }
    // Ordered by close time; rows are built in sittings-index
    // (creation) order and the sort is stable, so sittings that
    // closed in the same millisecond keep their creation order.
    rows.sort((a, b) => a.finished_wall_ms - b.finished_wall_ms);
    return rows;
  }

  async sittingStatus(sittingId) {
    // The post-submission view for a closed sitting: the published
    // results when they exist, otherwise the sitter's queue position
    // (1 + the earlier-closed, still-unpublished sittings ahead).
    const st = await this._loadSitting(sittingId);
    if (!st || !st.closed) return null;
    const base = { sitting_id: sittingId, footer: HONOUR_FOOTER,
                   close_reason: st.close_reason };
    const result = await this.store.get("result:" + sittingId);
    if (result) return { ...base, screen: "results", result };
    if (st.close_reason === "voided") {
      return { ...base, screen: "status", queue_position: null };
    }
    const rows = await this._queueRows();
    const idx = rows.findIndex(r => r.sitting_id === sittingId);
    let position = null;
    if (idx >= 0) {
      let ahead = 0;
      for (let i = 0; i < idx; i++) {
        if (!(await this.store.get("result:" + rows[i].sitting_id))) {
          ahead += 1;
        }
      }
      position = ahead + 1;
    }
    return { ...base, screen: "status", queue_position: position };
  }

  async stateOrStatus(sittingId) {
    // /api/state for a session bound to a closed sitting serves the
    // status/results view; an open sitting serves the state machine
    // exactly as before.
    const st = await this._loadSitting(sittingId);
    if (st && st.closed) return this.sittingStatus(sittingId);
    return this.state(sittingId);
  }

  async listSittings() {
    const all = await this._allSittings();
    return Object.values(all).map(s => ({
      sitting_id: s.sitting_id, label: s.label ?? s.email ?? null, closed: s.closed,
      close_reason: s.close_reason, accumulated_active_ms: s.accumulated_active_ms,
      // Custody anchors (the independent reviewer E-2/E-7): the machine can check a pulled
      // record's head against the sitting's own recorded close head.
      last_hash: s.last_hash, close_head: s.close_head || null,
      events_count: s.events ? s.events.length : 0,
    }));
  }

  // ---------------------------------------------------------- start/state
  async startSitting(label, device) {
    const bundle = await this._bundle();
    if (!bundle || !(await this._verifyBundle(bundle))) {
      return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    }
    const identities = (await this.store.get("identities")) || {};
    const ident = identities[label];
    if (ident && ident.sitting_id) {
      return this.state(ident.sitting_id);
    }
    // Registration gate (Jordan ruling, 2026-12-02): a NEW sitting
    // cannot start while registration is paused — for admin-issued
    // codes exactly as for self-issued ones. An existing sitting
    // returned above, and every other path (resume, heartbeat, close,
    // status/results) is untouched by the gate.
    if (!(await this.registrationOpen())) {
      return { screen: "registration_paused",
               error: "registration_paused",
               message: REGISTRATION_PAUSED_MESSAGE,
               footer: HONOUR_FOOTER };
    }
    const presentation = JSON.parse(bundle.files["presentation.json"]);
    // The served copy's hash, taken at start (the independent reviewer E-4): the integrity
    // trip re-hashes the sitting's own copy against this, so a change
    // to the copy — not just to the stored bundle — is detected.
    const presentationSha = await sha256hex(canonical(presentation));
    // Whether this label was admin-issued or merely self-asserted is
    // part of the record's identity custody (the independent reviewer N-1).
    const identitySource = ident ? (ident.source || "admin") : "unknown";
    const now = this.now();
    const sittingId = randomHex(6);
    const st = {
      sitting_id: sittingId, label, device: device || "",
      identity_source: identitySource,
      manifest_hash: bundle.manifest_hash,
      form_id: bundle.form_id, presentation,
      presentation_sha256: presentationSha, close_head: null,
      started_wall_ms: now, finished_wall_ms: null,
      accumulated_active_ms: 0, last_checkin_ms: now,
      screen: "item", domain_index: 0, item_index: 0,
      responses: {}, confidence: {},
      confidence_open_active_ms: null, confidence_locked: false,
      on_break: false, break_started_active_ms: null,
      break_started_wall_ms: null,
      closed: false, close_reason: null,
      interrupted: false, interruption_reason: null, interrupted_item_id: null,
      paused: false, events: [], last_hash: null,
    };
    st.last_hash = await chainGenesis(sittingId, bundle.manifest_hash);
    // Genesis binding (the independent reviewer E-1): the first event names the sitter, the
    // form, the identity source and the presentation hash, so the
    // record's header fields are recomputed from the chain, not
    // trusted from the record itself. started_wall_ms IS the genesis
    // event's timestamp (the independent reviewer R-1 header derivation).
    const startedEv = await this._appendEvent(st, "sitting_started", {
      device: st.device, label, form_id: st.form_id,
      identity_source: identitySource,
      presentation_sha256: presentationSha,
    });
    st.started_wall_ms = startedEv.ts_ms;
    await this._appendEvent(st, "domain_started",
      { domain: presentation.domains[0].domain });
    if (ident) ident.sitting_id = sittingId;
    const ids = await this._sittingIds();
    const entries = {
      ["sitting:" + sittingId]: st,
      sittings_index: [...ids, sittingId],
    };
    if (ident) entries.identities = identities;
    await this.store.putAll(entries);
    return this.state(sittingId);
  }

  _currentItem(st) {
    const dom = st.presentation.domains[st.domain_index];
    return [dom, dom.items[st.item_index]];
  }

  _itemPayload(st) {
    const [dom, item] = this._currentItem(st);
    const position = st.presentation.domains
      .slice(0, st.domain_index)
      .reduce((n, d) => n + d.items.length, 0) + st.item_index + 1;
    const total = st.presentation.domains.reduce((n, d) => n + d.items.length, 0);
    return {
      item_id: item.item_id, domain: dom.domain, rung: item.rung,
      stimulus: item.stimulus || "", prompt: item.prompt || "",
      control: item.control, aid: item.aid || "none",
      calculator: dom.domain === "D2", position, total_items: total,
    };
  }

  _confidencePayload(st) {
    const dom = st.presentation.domains[st.domain_index];
    return {
      domain: dom.domain, prompt: CONFIDENCE_PROMPT, choices: CONFIDENCE_CHOICES,
      items: dom.items.map(item => {
        const response = st.responses[item.item_id];
        const answer = response?.answer ?? null;
        return {
          item_id: item.item_id, answer, status: response?.status ?? "missing",
          option_text: item.control.type === "single_select" && answer
            ? item.control.options[answer.selected_index] : null,
          rating: st.confidence[item.item_id] ?? null,
        };
      }),
      locked: st.confidence_locked, timeout_s: CONFIDENCE_TIMEOUT_MS / 1000,
    };
  }

  _hasVerifiedPresentation(st, bundle) {
    return bundle?.manifest_hash === st.manifest_hash && this._verifyBundle(bundle);
  }

  async _servedCopyOk(st) {
    // The sitting's own presentation copy still hashes to the value
    // recorded at start (the independent reviewer E-4). Sittings started before this check
    // existed carry no start hash; there is nothing to check against.
    if (!st.presentation_sha256) return true;
    return await sha256hex(canonical(st.presentation)) === st.presentation_sha256;
  }

  async _integrityTrip(st) {
    if (st.closed || st.interrupted) return false;
    const bundle = await this._bundle();
    if (await this._hasVerifiedPresentation(st, bundle)
        && await this._servedCopyOk(st)) return false;
    const [, item] = this._currentItem(st);
    st.interrupted = true;
    st.interruption_reason = "presentation_hash";
    st.interrupted_item_id = item ? item.item_id : null;
    await this._appendEvent(st, "interruption",
      { item_id: st.interrupted_item_id, detail: "release hash verification failed" });
    await this._saveSitting(st);
    return true;
  }

  async _technicalResumeAvailable(st) {
    if (!st.interrupted || st.interruption_reason !== "presentation_hash") return false;
    if (st.accumulated_active_ms >= DEADLINE_MS) return false;
    const bundle = await this._bundle();
    if (!(await this._hasVerifiedPresentation(st, bundle))) return false;
    if (!(await this._servedCopyOk(st))) return false;
    const [, item] = this._currentItem(st);
    return item && item.item_id === st.interrupted_item_id;
  }

  async state(sittingId) {
    const st = await this._loadSitting(sittingId);
    if (!st) return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    await this._accrue(st);
    await this._applyTimeRules(st);
    if (!st.closed && !st.interrupted) await this._integrityTrip(st);
    await this._saveSitting(st);
    const base = {
      sitting_id: sittingId, footer: HONOUR_FOOTER,
      accumulated_active_ms: st.accumulated_active_ms,
      remaining_active_ms: Math.max(0, DEADLINE_MS - st.accumulated_active_ms),
      confidence_remaining_ms: st.screen === "confidence" ? Math.max(0,
        CONFIDENCE_TIMEOUT_MS - (st.accumulated_active_ms - st.confidence_open_active_ms)) : null,
      paused: st.paused,
    };
    if (st.interrupted) {
      return { ...base, screen: "interrupted", message: ADMIN_INTERRUPTED,
               can_resume: await this._technicalResumeAvailable(st) };
    }
    if (st.closed) {
      return { ...base, screen: "closed", message: SITTING_CLOSED, close_reason: st.close_reason };
    }
    if (st.screen === "item") return { ...base, screen: "item", item: this._itemPayload(st) };
    if (st.screen === "confidence") {
      return { ...base, screen: "confidence", confidence: this._confidencePayload(st) };
    }
    if (st.screen === "domain_end") {
      return { ...base, screen: "domain_end", controls: ["Continue", "Take a break"] };
    }
    if (st.screen === "break") return { ...base, screen: "break", controls: ["Resume"] };
    return { ...base, screen: st.screen };
  }

  // ---------------------------------------------------------- guards
  async _guardCommit(st) {
    await this._accrue(st);
    await this._applyTimeRules(st);
    return st.closed || st.interrupted || st.paused || await this._integrityTrip(st);
  }

  async _loadForAction(sittingId) {
    const st = await this._loadSitting(sittingId);
    if (!st) return null;
    const blocked = await this._guardCommit(st);
    if (blocked) { await this._saveSitting(st); return { blocked: await this.state(sittingId) }; }
    return { st };
  }

  // ---------------------------------------------------------- actions
  async _advance(st) {
    const dom = st.presentation.domains[st.domain_index];
    if (st.item_index < dom.items.length - 1) { st.item_index += 1; return; }
    await this._appendEvent(st, "domain_ended", { domain: dom.domain });
    st.screen = "confidence";
    st.confidence_open_active_ms = st.accumulated_active_ms;
    st.confidence_locked = false;
    for (const item of dom.items) {
      if (!(item.item_id in st.confidence)) st.confidence[item.item_id] = null;
    }
  }

  async submit(sittingId, itemId, answer) {
    const got = await this._loadForAction(sittingId);
    if (!got) return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    if (got.blocked) return got.blocked;
    const st = got.st;
    if (Object.hasOwn(st.responses, itemId) || st.screen !== "item") {
      await this._saveSitting(st);
      return this.state(sittingId);
    }
    const [dom, item] = this._currentItem(st);
    if (itemId !== item.item_id || !answerPresent(answer, item.control)) {
      await this._saveSitting(st);
      const state = await this.state(sittingId);
      return itemId === item.item_id && state.screen === "item"
        ? { ...state, error: EMPTY_SUBMISSION } : state;
    }
    st.responses[itemId] = { status: "answered", answer, committed_active_ms: st.accumulated_active_ms };
    // The answer is hash-bound into the chain at commit time (the independent reviewer E-1):
    // a later edit of the stored answer fails verification.
    await this._appendEvent(st, "response_committed", {
      item_id: itemId, domain: dom.domain,
      answer_sha256: await sha256hex(canonical(answer)),
    });
    await this._advance(st);
    await this._saveSitting(st);
    return this.state(sittingId);
  }

  async idk(sittingId, itemId) {
    const got = await this._loadForAction(sittingId);
    if (!got) return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    if (got.blocked) return got.blocked;
    const st = got.st;
    if (Object.hasOwn(st.responses, itemId) || st.screen !== "item") {
      await this._saveSitting(st);
      return this.state(sittingId);
    }
    const [dom, item] = this._currentItem(st);
    if (itemId !== item.item_id) {
      await this._saveSitting(st);
      return this.state(sittingId);
    }
    st.responses[itemId] = { status: "idk", answer: null, committed_active_ms: st.accumulated_active_ms };
    await this._appendEvent(st, "response_committed", {
      item_id: itemId, domain: dom.domain, explicit_idk: true,
      answer_sha256: await sha256hex(canonical(null)),
    });
    await this._advance(st);
    await this._saveSitting(st);
    return this.state(sittingId);
  }

  async clarification(sittingId, itemId) {
    const got = await this._loadForAction(sittingId);
    if (!got || got.blocked) return got?.blocked ?? this.state(sittingId);
    const st = got.st;
    const [dom, item] = this._currentItem(st);
    if (st.screen === "item" && item.item_id === itemId) {
      await this._appendEvent(st, "clarification", { item_id: itemId, domain: dom.domain });
      await this._saveSitting(st);
      return { message: CLARIFICATION_RESPONSE };
    }
    await this._saveSitting(st);
    return this.state(sittingId);
  }

  async showAgain(sittingId) {
    const got = await this._loadForAction(sittingId);
    if (!got || got.blocked) return got?.blocked ?? this.state(sittingId);
    const st = got.st;
    if (st.screen === "item") {
      const [dom, item] = this._currentItem(st);
      await this._appendEvent(st, "item_shown_again", { item_id: item.item_id, domain: dom.domain });
    }
    await this._saveSitting(st);
    return this.state(sittingId);
  }

  async confidenceSave(sittingId, selections, domain, submit = false) {
    const got = await this._loadForAction(sittingId);
    if (!got || got.blocked) return got?.blocked ?? this.state(sittingId);
    const st = got.st;
    const dom = st.presentation.domains[st.domain_index];
    if (st.screen === "confidence" && (!domain || domain === dom.domain)) {
      for (const { item_id: id } of dom.items) {
        const rating = selections[id];
        if (rating === null || CONFIDENCE_CHOICES.includes(rating)) st.confidence[id] = rating;
      }
      if (submit) {
        st.confidence_locked = true;
        st.screen = "domain_end";
        await this._appendEvent(st, "confidence_locked",
          { domain: dom.domain, ratings: this._domainRatings(st, dom) });
      }
    }
    await this._saveSitting(st);
    return this.state(sittingId);
  }

  async confidenceSubmit(sittingId, selections, domain) {
    return this.confidenceSave(sittingId, selections, domain, true);
  }

  async _endBreak(st) {
    // The break's duration is WALL-CLOCK time between the break_started
    // event and now (the independent reviewer W-1): it is recorded on the break event as
    // duration_ms (and seconds, for readers) — never derived from
    // active time, which by the ruling does not advance on the break
    // screen at all.
    const startedEv = [...st.events].reverse()
      .find(e => e.type === "break_started");
    const endMs = this.now();
    const startMs = startedEv?.ts_ms ?? st.break_started_wall_ms ?? endMs;
    const durationMs = Math.max(0, endMs - startMs);
    st.screen = "domain_end";
    st.on_break = false;
    st.break_started_wall_ms = null;
    st.break_started_active_ms = null;
    await this._appendEvent(st, "break", {
      domain: st.presentation.domains[st.domain_index].domain,
      seconds: durationMs / 1000, duration_ms: durationMs,
    });
  }

  async continueNext(sittingId) {
    const got = await this._loadForAction(sittingId);
    if (!got) return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    if (got.blocked) return got.blocked;
    const st = got.st;
    if (st.screen !== "domain_end" && st.screen !== "break") {
      await this._saveSitting(st);
      return this.state(sittingId);
    }
    if (st.screen === "break") await this._endBreak(st);
    if (st.domain_index >= st.presentation.domains.length - 1) {
      await this._close(st, "completed");
      await this._saveSitting(st);
      return this.state(sittingId);
    }
    st.domain_index += 1;
    st.item_index = 0;
    st.screen = "item";
    st.on_break = false;
    await this._appendEvent(st, "domain_started",
      { domain: st.presentation.domains[st.domain_index].domain });
    await this._saveSitting(st);
    return this.state(sittingId);
  }

  async takeBreak(sittingId) {
    const got = await this._loadForAction(sittingId);
    if (!got || got.blocked) return got?.blocked ?? this.state(sittingId);
    const st = got.st;
    if (st.screen === "domain_end") {
      st.screen = "break";
      st.on_break = true;
      st.break_started_active_ms = st.accumulated_active_ms;
      st.break_started_wall_ms = this.now();
      await this._appendEvent(st, "break_started",
        { domain: st.presentation.domains[st.domain_index].domain });
    }
    await this._saveSitting(st);
    return this.state(sittingId);
  }

  async resumeBreak(sittingId) {
    const got = await this._loadForAction(sittingId);
    if (!got || got.blocked) return got?.blocked ?? this.state(sittingId);
    const st = got.st;
    if (st.screen === "break") await this._endBreak(st);
    await this._saveSitting(st);
    return this.state(sittingId);
  }

  async endSitting(sittingId) {
    const st = await this._loadSitting(sittingId);
    if (!st) return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    if (!st.closed) {
      await this._accrue(st);
      await this._applyTimeRules(st);
      if (!st.closed) await this._close(st, "early_end");
      await this._saveSitting(st);
    }
    return this.state(sittingId);
  }

  // Admin void (the independent reviewer N-2 / E-5 residue): close an abandoned sitting
  // through the SAME closure machinery as any other close — _close
  // appends the sitting_closed event (reason "voided") to the hash
  // chain, writes close_head, and _saveSitting stores the run record
  // atomically with the closed sitting — so a voided record verifies
  // end to end, and the bundle-ingest gate (which refuses while any
  // sitting is open) opens again. The act is audited by the chain
  // itself: the closure event, its timestamp and its reason are part
  // of the pulled record. No time is accrued at void: the record
  // keeps the active time as of the sitter's last check-in.
  async voidSitting(sittingId) {
    const st = await this._loadSitting(sittingId);
    if (!st) return { ok: false, error: "no_such_sitting" };
    if (st.closed) return { ok: false, error: "sitting_already_closed" };
    await this._close(st, "voided");
    await this._saveSitting(st);
    // Any live session bound to the voided sitting dies with it.
    const sessions = (await this.store.get("sessions")) || {};
    let dropped = false;
    for (const [key, session] of Object.entries(sessions)) {
      if (session.sitting_id === sittingId) {
        delete sessions[key];
        dropped = true;
      }
    }
    if (dropped) await this.store.put("sessions", sessions);
    return { ok: true, sitting_id: sittingId, close_reason: "voided",
             close_head: st.close_head };
  }

  // Pause (Jordan ruling, 2026-12-02): fold accrued time, log the pause,
  // revoke the session. The sitter returns to the login interface and
  // resumes later with the same issued code. A paused sitting never
  // expires on any schedule of ours.
  async pause(sittingId, token) {
    const st = await this._loadSitting(sittingId);
    if (!st) return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    if (!st.closed && !st.interrupted && !st.paused) {
      await this._accrue(st);
      await this._applyTimeRules(st);
      if (!st.closed) {
        st.paused = true;
        await this._appendEvent(st, "pause", {
          accumulated_active_ms: st.accumulated_active_ms,
          ...this._locationFields(st),
        });
      }
      await this._saveSitting(st);
    }
    if (st.closed) return this.state(sittingId);
    if (token) await this.dropSession(token);
    return { screen: "paused", message: "Paused. Sign in again to resume." };
  }

  async heartbeat(sittingId) {
    const st = await this._loadSitting(sittingId);
    if (!st) return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    await this._accrue(st);
    await this._applyTimeRules(st);
    if (!st.closed && !st.interrupted) await this._integrityTrip(st);
    await this._saveSitting(st);
    return {
      sitting_id: sittingId, screen: st.closed ? "closed" : st.interrupted ? "interrupted" : st.screen,
      paused: st.paused,
      accumulated_active_ms: st.accumulated_active_ms,
      remaining_active_ms: Math.max(0, DEADLINE_MS - st.accumulated_active_ms),
      confidence_remaining_ms: st.screen === "confidence" ? Math.max(0,
        CONFIDENCE_TIMEOUT_MS - (st.accumulated_active_ms - st.confidence_open_active_ms)) : null,
    };
  }

  async resumeInterruption(sittingId) {
    const st = await this._loadSitting(sittingId);
    if (!st) return { screen: "interrupted", message: ADMIN_INTERRUPTED, footer: HONOUR_FOOTER };
    if (!st.interrupted || st.interruption_reason !== "presentation_hash") {
      return this.state(sittingId);
    }
    if (st.accumulated_active_ms >= DEADLINE_MS) {
      st.interrupted = false;
      await this._close(st, "timeout");
      await this._saveSitting(st);
      return this.state(sittingId);
    }
    const bundle = await this._bundle();
    if (!(await this._hasVerifiedPresentation(st, bundle))) return this.state(sittingId);
    const [, item] = this._currentItem(st);
    if (!item || item.item_id !== st.interrupted_item_id) return this.state(sittingId);
    st.interrupted = false;
    st.interruption_reason = null;
    const itemId = st.interrupted_item_id;
    st.interrupted_item_id = null;
    st.last_checkin_ms = this.now();
    await this._appendEvent(st, "interruption_resolved", {
      item_id: itemId,
      detail: "presentation hash verified after technical interruption; identical item restored",
    });
    await this._saveSitting(st);
    return this.state(sittingId);
  }
}

export {
  EdgeCore, verifyChain, chainGenesis, sha256hex, canonical, parseSums,
  constantTimeEqual,
  normalizeLabel, labelIsValid, REGISTRATION_PAUSED_MESSAGE,
  DEADLINE_MS, CONFIDENCE_TIMEOUT_MS, HEARTBEAT_MS, GAP_CAP_MS,
  ADMIN_INTERRUPTED, SITTING_CLOSED, HONOUR_FOOTER,
  SELF_ISSUE_COOLDOWN_MS, SELF_ISSUE_IP_LIMIT, SELF_ISSUE_IP_WINDOW_MS,
  SELF_ISSUE_DAILY_CAP, SELF_ISSUE_TTL_MS,
};
