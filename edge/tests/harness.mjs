"use strict";
/* Local test harness for the edge sitting core — no deployment, no
 * network. Runs EdgeCore (the exact code the Durable Object wraps)
 * against an in-memory store with an injected clock.
 * Run: node tests/harness.mjs   (exit 0 = all checks passed)
 * Writes tests/fixtures-out/run-record.json for the Python conversion
 * cross-check (tests/convert_check.py). */
import { EdgeCore, verifyChain, sha256hex, DEADLINE_MS, HEARTBEAT_MS,
         constantTimeEqual,
         SELF_ISSUE_COOLDOWN_MS, SELF_ISSUE_IP_LIMIT, SELF_ISSUE_IP_WINDOW_MS,
         SELF_ISSUE_DAILY_CAP, SELF_ISSUE_TTL_MS }
  from "../worker/src/core.js";
import { CapTestDO } from "../worker/src/worker.js";
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
let failures = 0;
function check(name, cond, extra = "") {
  if (cond) { console.log("PASS  " + name); }
  else { failures += 1; console.log("FAIL  " + name + (extra ? " — " + extra : "")); }
}

class MemoryStore {
  constructor() { this.map = new Map(); }
  async get(k) { return this.map.has(k) ? structuredClone(this.map.get(k)) : null; }
  async put(k, v) { this.map.set(k, structuredClone(v)); }
  async putAll(entries) {
    for (const [k, v] of Object.entries(entries)) this.map.set(k, structuredClone(v));
  }
  async delete(k) { this.map.delete(k); }
}

// ------------------------------------------------------------ fixture bundle
function makeDomain(domain) {
  const shapes = [
    { rung: "R1", control: { type: "single_select", options: ["a", "b", "c", "d"] } },
    { rung: "R2", control: { type: "single_select", options: ["a", "b", "c", "d"] } },
    { rung: "R3", control: { type: "short_answer" } },
    { rung: "R4", control: { type: "two_fields", fields: ["A", "B"] } },
    { rung: "R5", control: { type: "two_fields", fields: ["A", "B"] } },
  ];
  return { domain, items: shapes.map((s, i) => ({
    item_id: domain + "-" + s.rung, rung: s.rung, facet: "fixture",
    stimulus: "fixture stimulus", prompt: "fixture prompt " + (i + 1),
    aid: "none", control: s.control })) };
}

const NOTICE = "This form can nominate practice targets but cannot resolve a unique weakest domain";

async function makeBundle() {
  const presentation = JSON.stringify(
    { form_id: "fixture-v0", purpose: "battery",
      domains: [makeDomain("D1"), makeDomain("D2")] }, null, 2);
  const feasibility = JSON.stringify(
    { any_witness: false, advance_message: NOTICE }, null, 2);
  const presHash = await sha256hex(presentation);
  const feasHash = await sha256hex(feasibility);
  const manifest = JSON.stringify(
    { form_id: "fixture-v0", purpose: "battery",
      files: { "presentation.json": presHash, "screen-feasibility.json": feasHash } }, null, 2);
  const manHash = await sha256hex(manifest);
  const files = { "presentation.json": presentation, "manifest.json": manifest,
                  "screen-feasibility.json": feasibility };
  const sums = [[presHash, "presentation.json"], [feasHash, "screen-feasibility.json"],
                [manHash, "manifest.json"]]
    .map(([h, n]) => h + "  " + n).join("\n") + "\n";
  files["SHA256SUMS.txt"] = sums;
  return { files, advance_message: NOTICE };
}

// ------------------------------------------------------------ clock + core
let nowMs = 1_700_000_000_000;
const core = new EdgeCore(new MemoryStore(), () => nowMs);
const advance = ms => { nowMs += ms; };

// ------------------------------------------------------------ bundle ingest
const bundle = await makeBundle();
const good = await core.ingestBundle(bundle);
check("bundle ingest accepts a verifying bundle", good.ok === true, JSON.stringify(good));

const corrupt = structuredClone(bundle);
corrupt.files["presentation.json"] = corrupt.files["presentation.json"].replace("fixture prompt 1", "tampered prompt");
const bad1 = await core.ingestBundle(corrupt);
check("bundle ingest refuses a presentation that fails its sums", bad1.ok === false);

const mismatch = structuredClone(bundle);
mismatch.advance_message = "some other notice";
const bad2 = await core.ingestBundle(mismatch);
check("bundle ingest refuses an advance-message mismatch", bad2.ok === false);
await core.ingestBundle(bundle);  // restore the good bundle

// ------------------------------------------------- E-3: ingest allowlists + pin
const core5 = new EdgeCore(new MemoryStore(), () => nowMs);
const extraFile = structuredClone(bundle);
extraFile.files["keys.json"] = "{}";
check("ingest refuses a bundle carrying an extra file (E-3)",
      (await core5.ingestBundle(extraFile)).ok === false);
const scoringFile = structuredClone(bundle);
scoringFile.files["scoring-inputs.json"] = "{}";
check("ingest refuses a bundle carrying scoring inputs (E-3)",
      (await core5.ingestBundle(scoringFile)).ok === false);
const unpinned = structuredClone(bundle);
unpinned.files["SHA256SUMS.txt"] = unpinned.files["SHA256SUMS.txt"]
  .split("\n").filter(l => !l.includes("manifest.json")).join("\n");
check("ingest refuses a bundle whose sums do not pin every file (E-3)",
      (await core5.ingestBundle(unpinned)).ok === false);
const fieldTamper = structuredClone(bundle);
const presObj = JSON.parse(fieldTamper.files["presentation.json"]);
presObj.domains[0].items[0].answer_key = "b";
fieldTamper.files["presentation.json"] = JSON.stringify(presObj, null, 2);
const presHash2 = await sha256hex(fieldTamper.files["presentation.json"]);
const manObj = JSON.parse(fieldTamper.files["manifest.json"]);
manObj.files["presentation.json"] = presHash2;
fieldTamper.files["manifest.json"] = JSON.stringify(manObj, null, 2);
const manHash2 = await sha256hex(fieldTamper.files["manifest.json"]);
fieldTamper.files["SHA256SUMS.txt"] = fieldTamper.files["SHA256SUMS.txt"]
  .split("\n").map(l => l.includes("presentation.json")
    ? presHash2 + "  presentation.json"
    : l.includes("manifest.json") ? manHash2 + "  manifest.json" : l).join("\n");
check("ingest refuses a presentation carrying an unlisted field (E-3)",
      (await core5.ingestBundle(fieldTamper)).ok === false);
const fixtureManifestHash = await sha256hex(bundle.files["manifest.json"]);
const corePinOk = new EdgeCore(new MemoryStore(), () => nowMs,
  { expectedManifestHash: fixtureManifestHash });
check("ingest accepts the bundle when the release pin matches (E-3)",
      (await corePinOk.ingestBundle(bundle)).ok === true);
const corePinBad = new EdgeCore(new MemoryStore(), () => nowMs,
  { expectedManifestHash: "0".repeat(64) });
check("ingest refuses a bundle when the release pin differs (E-3)",
      (await corePinBad.ingestBundle(bundle)).ok === false);

// ------------------------------------------------------------ sign-in
const LABEL = "sitter-test", CODE = "12345678", SALT = "testsalt";
// Admin issue with mixed case: the identity is stored under the
// normalized (trim + lowercase) label, and every later entry point
// normalizes the same way (Jordan's label ruling, 2026-12-02).
await core.issueCode("Sitter-Test", SALT, await sha256hex(SALT + ":" + CODE));
for (let i = 0; i < 4; i++) {
  const r = await core.login(LABEL, "00000000");
  check("wrong code rejected (attempt " + (i + 1) + ")", r.ok === false && r.error === "invalid_code");
}
const fifth = await core.login(LABEL, "00000000");
check("fifth wrong attempt locks sign-in", fifth.ok === false && fifth.error === "locked");
const whileLocked = await core.login(LABEL, CODE);
check("correct code still refused during lockout", whileLocked.ok === false && whileLocked.error === "locked");
advance(16 * 60 * 1000);
const login = await core.login(LABEL, CODE);
check("sign-in succeeds after lockout expires", login.ok === true);
check("start view carries the exact advance notice",
      login.view && login.view.feasibility_notice === NOTICE);
// Jordan's wording ruling (2026-12-02): the two clock claims in the
// start instructions replaced with the approved active-time sentences;
// every other sentence verbatim.
check("start instructions carry the ruled clock wording (Jordan 2026-12-02)",
      login.view && login.view.instructions === (
        "You have 90 minutes of active time. Work independently. Use the "
        + "supplied calculator in the quantitative domain. You may use "
        + "blank scratch paper throughout. Use no other aids. Submit "
        + "locks each answer. You can choose \u2018I don\u2019t know\u2019. "
        + "Breaks are available between domains. The timer runs only "
        + "while you are working; you may pause and resume, and paused "
        + "time does not count."),
      login.view && login.view.instructions);
let token = login.token;

// ------------------------------------------------------------ sitting flow
let view = await core.startSitting(LABEL, "test-device");
const sid = view.sitting_id;
check("sitting starts at D1-R1", view.screen === "item" && view.item.item_id === "D1-R1");
check("deadline starts at the full 90:00 of active time", view.remaining_active_ms === DEADLINE_MS);

view = await core.submit(sid, "D1-R1", { selected_index: 1 });
check("submit advances to D1-R2", view.item && view.item.item_id === "D1-R2");
const dup = await core.submit(sid, "D1-R1", { selected_index: 2 });
check("duplicate submit is a no-op (commit-once)", dup.item && dup.item.item_id === "D1-R2");
const empty = await core.submit(sid, "D1-R2", { selected_index: null });
check("empty submission returns the presence error",
      empty.error === "Enter an answer or choose \u2018I don\u2019t know\u2019.");
view = await core.idk(sid, "D1-R2");
view = await core.submit(sid, "D1-R3", { text: "fixture answer" });
view = await core.submit(sid, "D1-R4", { fields: { A: "a", B: "b" } });
view = await core.submit(sid, "D1-R5", { fields: { A: "a", B: "b" } });
check("fifth commit of a domain opens the confidence screen", view.screen === "confidence");
check("confidence screen lists all five domain items",
      view.confidence && view.confidence.items.length === 5);

// confidence auto-lock after 30s of ACTIVE time
for (let i = 0; i < 6; i++) { advance(HEARTBEAT_MS); await core.heartbeat(sid); }
view = await core.state(sid);
check("confidence auto-locks after 30s active and moves to domain_end",
      view.screen === "domain_end", view.screen);

// break mechanics
view = await core.takeBreak(sid);
check("break opens from domain_end", view.screen === "break");
view = await core.resumeBreak(sid);
check("break resume returns to domain_end", view.screen === "domain_end");
view = await core.continueNext(sid);
check("continue starts D2 at its first item",
      view.screen === "item" && view.item.item_id === "D2-R1");
check("D2 items carry the calculator flag", view.item.calculator === true);

// ------------------------------------------------------------ pause / resume
const before = await core.state(sid);
const activeBefore = before.accumulated_active_ms;
const pausedView = await core.pause(sid, token);
check("pause returns the paused screen", pausedView.screen === "paused");
check("pause revokes the session", (await core.sessionFor(token)) === null);
advance(60 * 60 * 1000);  // one wall-clock hour passes while paused
const relogin = await core.login(LABEL, CODE);
token = relogin.token;
check("re-login resumes at the exact item left off",
      relogin.view.screen === "item" && relogin.view.item.item_id === "D2-R1");
check("the paused hour added at most one heartbeat interval of active time",
      relogin.view.accumulated_active_ms - activeBefore <= HEARTBEAT_MS,
      "delta=" + (relogin.view.accumulated_active_ms - activeBefore));
const stAfterResume = await core._loadSitting(sid);
const resumeEv = stAfterResume.events.find(e => e.type === "resume");
check("resume event records the observed gap",
      Boolean(resumeEv) && resumeEv.observed_gap_ms >= 59 * 60 * 1000,
      resumeEv ? String(resumeEv.observed_gap_ms) : "no resume event");
const pauseEv = stAfterResume.events.find(e => e.type === "pause");
check("pause event records accumulated active time",
      Boolean(pauseEv) && typeof pauseEv.accumulated_active_ms === "number");

// ------------------------------------------------------------ heartbeat accrual + implicit pause
let hb = await core.heartbeat(sid);
const a1 = hb.accumulated_active_ms;
advance(HEARTBEAT_MS); hb = await core.heartbeat(sid);
check("heartbeat folds elapsed active time", hb.accumulated_active_ms - a1 === HEARTBEAT_MS);
advance(60 * 60 * 1000); hb = await core.heartbeat(sid);  // tab closed for an hour
check("a long check-in gap folds only one interval (implicit pause)",
      hb.accumulated_active_ms - a1 === 2 * HEARTBEAT_MS,
      "delta=" + (hb.accumulated_active_ms - a1));
const stGap = await core._loadSitting(sid);
check("the gap is recorded as a checkin_gap event",
      stGap.events.some(e => e.type === "checkin_gap" && e.observed_gap_ms >= 59 * 60 * 1000));

// ------------------------------------------------------------ hard deadline (active time)
let guard = 0;
while (guard++ < 2000) {
  advance(HEARTBEAT_MS);
  hb = await core.heartbeat(sid);
  if (hb.screen === "closed") break;
}
view = await core.state(sid);
check("sitting closes at 90:00 of accumulated active time",
      view.screen === "closed" && view.close_reason === "timeout",
      view.screen + "/" + view.close_reason);
check("no active time remains after the deadline", view.remaining_active_ms === 0);

// ------------------------------------------------------------ run record + chain
const record = await core.getRunRecord(sid);
check("a finished run record is stored for machine pull", Boolean(record));
check("run record carries identity, answers and confidence",
      record.label === LABEL && record.responses.length === 10
      && Object.keys(record.confidence).length === 5);
check("run record states the identity source, bound at genesis (N-1)",
      record.identity_source === "admin"
      && record.events[0].identity_source === "admin");
check("run record pause profile counts the pause", record.pause_count === 1);
check("hash chain verifies on the exported record", await verifyChain(record));
const tampered = structuredClone(record);
tampered.events[3] = { ...tampered.events[3], detail: "tampered" };
check("hash chain detects a tampered event", !(await verifyChain(tampered)));

// --------------------------------- the independent reviewer E-1/E-2 tamper probes (his §1 rows)
const editAnswer = structuredClone(record);
editAnswer.responses[0].answer = { selected_index: 3 };
check("tamper probe: an edited answer fails verification (E-1)",
      !(await verifyChain(editAnswer)));
const editConf = structuredClone(record);
editConf.confidence[Object.keys(editConf.confidence)[0]] = 100;
check("tamper probe: an edited confidence rating fails verification (E-1)",
      !(await verifyChain(editConf)));
const editReason = structuredClone(record);
editReason.close_reason = "completed";
check("tamper probe: an edited close_reason fails verification (E-1)",
      !(await verifyChain(editReason)));
const editActive = structuredClone(record);
editActive.accumulated_active_ms += 1000;
check("tamper probe: an edited accumulated_active_ms fails verification (E-1)",
      !(await verifyChain(editActive)));
const editLabel = structuredClone(record);
editLabel.label = "other-test";
check("tamper probe: an edited label fails verification (E-1)",
      !(await verifyChain(editLabel)));
const truncatedTail = structuredClone(record);
truncatedTail.events = truncatedTail.events.slice(0, -3);
truncatedTail.last_hash = truncatedTail.events[truncatedTail.events.length - 1].hash;
check("tamper probe: a truncated tail with last_hash reset fails verification (E-2)",
      !(await verifyChain(truncatedTail)));
const noTerminal = structuredClone(record);
noTerminal.events = noTerminal.events.slice(0, -1);
noTerminal.last_hash = noTerminal.events[noTerminal.events.length - 1].hash;
check("tamper probe: a missing terminal event fails verification (E-2)",
      !(await verifyChain(noTerminal)));

mkdirSync(join(HERE, "fixtures-out"), { recursive: true });
writeFileSync(join(HERE, "fixtures-out", "run-record.json"),
              JSON.stringify(record, null, 2) + "\n");
// The fixture release's own files, for the Python R-2 probes (a scoring
// pull against the release the record was actually served from).
writeFileSync(join(HERE, "fixtures-out", "presentation.json"),
              bundle.files["presentation.json"]);
writeFileSync(join(HERE, "fixtures-out", "manifest.json"),
              bundle.files["manifest.json"]);

// ------------------------------------------------------------ self-serve issuance
const SELF_IP = "198.51.100.10";
const self1 = await core.selfIssue("friend-one", SELF_IP, "");
check("self-issue returns a system-generated 8-digit code",
      self1.ok === true && /^[0-9]{8}$/.test(self1.code || ""), JSON.stringify(self1));
const selfLogin = await core.login("friend-one", self1.code);
check("a self-issued code signs in", selfLogin.ok === true);
const tooSoon = await core.selfIssue("friend-one", SELF_IP, "");
check("re-issue inside the cooldown is refused",
      tooSoon.ok === false && tooSoon.error === "cooldown", JSON.stringify(tooSoon));
advance(SELF_ISSUE_COOLDOWN_MS + 1000);
const self2 = await core.selfIssue("friend-one", SELF_IP, "");
check("re-issue succeeds once the cooldown has passed", self2.ok === true);
const oldCode = await core.login("friend-one", self1.code);
check("re-issue invalidates the previous code",
      oldCode.ok === false && oldCode.error === "invalid_code");
const newCodeLogin = await core.login("friend-one", self2.code);
check("the replacement code signs in", newCodeLogin.ok === true);
advance(SELF_ISSUE_COOLDOWN_MS + 1000);
const self3 = await core.selfIssue("friend-one", SELF_IP, "");
check("a later self re-issue succeeds after the cooldown", self3.ok === true);
check("self re-issue invalidates the identity's live sessions (E-6)",
      (await core.sessionFor(newCodeLogin.token)) === null);
const hp = await core.selfIssue("bot-label", SELF_IP, "http://spam.example/");
check("a filled honeypot is refused, generically",
      hp.ok === false && hp.error === "issue_refused");
const hpClean = await core.selfIssue("bot-label", SELF_IP, "");
check("a honeypot refusal consumes no cooldown", hpClean.ok === true);
const badLabel = await core.selfIssue("not a label!", SELF_IP, "");
check("a label with characters outside the allowed set is refused by name",
      badLabel.ok === false && badLabel.error === "invalid_label");
const blankLabel = await core.selfIssue("   ", SELF_IP, "");
check("a blank label is refused by name",
      blankLabel.ok === false && blankLabel.error === "invalid_label");
const longLabel = await core.selfIssue("x".repeat(41), SELF_IP, "");
check("a label over 40 characters is refused by name",
      longLabel.ok === false && longLabel.error === "invalid_label");
const atLabel = await core.selfIssue("someone@test.example", SELF_IP, "");
check("an email-shaped label is refused by name (no emails anymore)",
      atLabel.ok === false && atLabel.error === "invalid_label");

// expiry + admin/sitting refusals on a fresh core (own clock, own bundle)
let now2 = 1_700_000_000_000;
const store2 = new MemoryStore();
const core2 = new EdgeCore(store2, () => now2);
await core2.ingestBundle(bundle);
const ADMIN2 = "admin-two", ACODE = "87654321", ASALT = "adminsalt";
await core2.issueCode(ADMIN2, ASALT, await sha256hex(ASALT + ":" + ACODE));
const adminSelf = await core2.selfIssue(ADMIN2, "198.51.100.20", "");
check("self-issue refuses an admin-issued label",
      adminSelf.ok === false && adminSelf.error === "already_issued");
const exp = await core2.selfIssue("expire-label", "198.51.100.20", "");
check("fresh-core self-issue succeeds", exp.ok === true);
now2 += SELF_ISSUE_TTL_MS + 1000;
const expired = await core2.login("expire-label", exp.code);
check("an unused self-issued code expires after 7 days",
      expired.ok === false && expired.error === "code_expired", JSON.stringify(expired));
const expiredWrong = await core2.login("expire-label", "99999999");
check("a wrong code on an expired identity stays invalid_code",
      expiredWrong.ok === false && expiredWrong.error === "invalid_code");
const adminLogin = await core2.login(ADMIN2, ACODE);
check("an admin-issued code never expires", adminLogin.ok === true);
check("the admin login minted a live session",
      (await core2.sessionFor(adminLogin.token)) !== null);
await core2.issueCode(ADMIN2, ASALT, await sha256hex(ASALT + ":" + ACODE));
check("admin re-issue invalidates the identity's live sessions (E-6)",
      (await core2.sessionFor(adminLogin.token)) === null);
const seated = await core2.selfIssue("seated-label", "198.51.100.20", "");
const seatedLogin = await core2.login("seated-label", seated.code);
check("a self-issued code signs in before its sitting", seatedLogin.ok === true);
await core2.startSitting("seated-label", "test-device");
const seatedRefusal = await core2.selfIssue("seated-label", "198.51.100.20", "");
check("self-issue refuses a label that already has a sitting",
      seatedRefusal.ok === false && seatedRefusal.error === "already_has_sitting");
// Per-sitting storage layout (N-2): the sitting lives under its own
// key; tamper with that key's copy directly.
const seatedId = (await store2.get("sittings_index"))[0];
const seatedState = await store2.get("sitting:" + seatedId);
seatedState.presentation.domains[0].items[0].prompt = "tampered prompt";
await store2.put("sitting:" + seatedId, seatedState);
const tripped = await core2.state(seatedId);
check("a tampered served presentation copy trips the interruption (E-4)",
      tripped.screen === "interrupted", tripped.screen);

// per-IP window on a fresh core
let now3 = 1_700_000_000_000;
const core3 = new EdgeCore(new MemoryStore(), () => now3);
let ipOk = 0;
for (let i = 0; i < SELF_ISSUE_IP_LIMIT; i++) {
  const r = await core3.selfIssue("ip-" + i, "203.0.113.7", "");
  if (r.ok) ipOk += 1;
}
check("the per-IP window allows its limit of issues", ipOk === SELF_ISSUE_IP_LIMIT);
const ipOver = await core3.selfIssue("ip-over", "203.0.113.7", "");
check("the next issue from the same IP is refused",
      ipOver.ok === false && ipOver.error === "ip_limit");
const ipOther = await core3.selfIssue("ip-over", "203.0.113.8", "");
check("the same label can still issue from another IP", ipOther.ok === true);
now3 += SELF_ISSUE_IP_WINDOW_MS + 1000;
const ipAgain = await core3.selfIssue("ip-again", "203.0.113.7", "");
check("the per-IP window resets after an hour", ipAgain.ok === true);

// global daily cap on a fresh core (rotating IPs stay under the IP limit)
const core4 = new EdgeCore(new MemoryStore(), () => 1_700_000_000_000);
let dayOk = 0;
for (let i = 0; i < SELF_ISSUE_DAILY_CAP; i++) {
  const ip = "192.0.2." + (1 + Math.floor(i / SELF_ISSUE_IP_LIMIT));
  const r = await core4.selfIssue("day-" + i, ip, "");
  if (r.ok) dayOk += 1;
}
check("the daily cap allows its limit of issues",
      dayOk === SELF_ISSUE_DAILY_CAP, "issued=" + dayOk);
const dayOver = await core4.selfIssue("day-over", "192.0.2.99", "");
check("the next issue that day is refused",
      dayOver.ok === false && dayOver.error === "daily_cap");

// ------------------------------------------------- R-3: pin required + value types
async function repinnedBundle(mutator) {
  // A bundle whose presentation was mutated, with manifest + sums
  // honestly rebuilt — so only the check under test can refuse it.
  const b = structuredClone(bundle);
  const pres = JSON.parse(b.files["presentation.json"]);
  mutator(pres);
  b.files["presentation.json"] = JSON.stringify(pres, null, 2);
  const pHash = await sha256hex(b.files["presentation.json"]);
  const man = JSON.parse(b.files["manifest.json"]);
  man.files["presentation.json"] = pHash;
  b.files["manifest.json"] = JSON.stringify(man, null, 2);
  const mHash = await sha256hex(b.files["manifest.json"]);
  const fHash = await sha256hex(b.files["screen-feasibility.json"]);
  b.files["SHA256SUMS.txt"] = [[pHash, "presentation.json"],
    [fHash, "screen-feasibility.json"], [mHash, "manifest.json"]]
    .map(([h, n]) => h + "  " + n).join("\n") + "\n";
  return b;
}
const corePinReq = new EdgeCore(new MemoryStore(), () => nowMs,
  { requireManifestPin: true });
const pinMissing = await corePinReq.ingestBundle(bundle);
check("production ingest refuses when the manifest pin is absent (R-3)",
      pinMissing.ok === false && pinMissing.error.includes("manifest_pin_required"),
      JSON.stringify(pinMissing));
const optObject = await repinnedBundle(p => {
  p.domains[0].items[0].control.options = ["a", { text: "b", correct: true }, "c"];
});
check("ingest refuses an option that is not a plain string (R-3)",
      (await core5.ingestBundle(optObject)).ok === false);
const fieldNumber = await repinnedBundle(p => {
  p.domains[0].items[3].control.fields = ["A", 2];
});
check("ingest refuses a field name that is not a string (R-3)",
      (await core5.ingestBundle(fieldNumber)).ok === false);
const promptNumber = await repinnedBundle(p => {
  p.domains[0].items[0].prompt = 42;
});
check("ingest refuses an item text field that is not a string (R-3)",
      (await core5.ingestBundle(promptNumber)).ok === false);

// ------------------------------------------------- N-1 fixture: stranger's sitting vs admin code
let now6 = 1_700_000_000_000;
const core6 = new EdgeCore(new MemoryStore(), () => now6);
await core6.ingestBundle(bundle);
const INVITED = "invited-label";
const stranger = await core6.selfIssue(INVITED, "198.51.100.30", "");
check("N-1 fixture: a stranger self-issues for the invited label",
      stranger.ok === true);
const strangerLogin = await core6.login(INVITED, stranger.code);
check("N-1 fixture: the stranger signs in", strangerLogin.ok === true);
const strangerView = await core6.startSitting(INVITED, "stranger-device");
const strangerSid = strangerView.sitting_id;
check("N-1 fixture: the stranger starts a sitting",
      strangerView.screen === "item" && Boolean(strangerSid));
const ISALT = "invitedsalt", ICODE = "55556666";
const adminOntoStranger = await core6.issueCode(
  INVITED, ISALT, await sha256hex(ISALT + ":" + ICODE));
check("admin issue onto a self-issued sitting is refused (N-1)",
      adminOntoStranger.ok === false
      && adminOntoStranger.error === "label_held_by_self_issued_sitting",
      JSON.stringify(adminOntoStranger));
const voidStranger = await core6.voidSitting(strangerSid);
check("the stranger's sitting can be voided (N-2 path)",
      voidStranger.ok === true && voidStranger.close_reason === "voided");
const strangerRecord = await core6.getRunRecord(strangerSid);
check("the voided record verifies end to end, source disclosed (N-1/N-2)",
      strangerRecord !== null && strangerRecord.close_reason === "voided"
      && strangerRecord.identity_source === "self"
      && await verifyChain(strangerRecord));
writeFileSync(join(HERE, "fixtures-out", "voided-run-record.json"),
              JSON.stringify(strangerRecord, null, 2) + "\n");
const adminAfterVoid = await core6.issueCode(
  INVITED, ISALT, await sha256hex(ISALT + ":" + ICODE));
check("admin issue succeeds once the stranger's sitting is voided (N-1)",
      adminAfterVoid.ok === true, JSON.stringify(adminAfterVoid));
const invitedLogin = await core6.login(INVITED, ICODE);
check("the invited sitter signs in with the admin code", invitedLogin.ok === true);
const invitedView = await core6.startSitting(INVITED, "invited-device");
check("the invited sitter starts a FRESH sitting, not the stranger's (N-1)",
      invitedView.screen === "item" && invitedView.sitting_id !== strangerSid,
      invitedView.sitting_id + " vs " + strangerSid);
const noSit = await core6.selfIssue("nosit-label", "198.51.100.30", "");
const adminOntoSelfNoSit = await core6.issueCode(
  "nosit-label", ISALT, await sha256hex(ISALT + ":" + ICODE));
check("admin issue onto a self identity with NO sitting stays allowed (N-1)",
      noSit.ok === true && adminOntoSelfNoSit.ok === true);

// ------------------------------------------------- N-2 fixture: per-sitting storage + void gate
let now7 = 1_700_000_000_000;
const store7 = new MemoryStore();
const core7 = new EdgeCore(store7, () => now7);
await core7.ingestBundle(bundle);
const crowdIds = [];
for (let i = 0; i < 6; i++) {
  const email = "crowd-" + i;
  const salt = "crowdsalt" + i, code = "7777000" + i;
  await core7.issueCode(email, salt, await sha256hex(salt + ":" + code));
  const li = await core7.login(email, code);
  const v = await core7.startSitting(email, "crowd-device");
  crowdIds.push(v.sitting_id);
}
const crowdList = await core7.listSittings();
check("six sittings coexist, all open (N-2)",
      crowdList.length === 6 && crowdList.every(s => !s.closed),
      "count=" + crowdList.length);
check("each sitting lives under its own storage key, index lists all (N-2)",
      crowdIds.every(id => store7.map.has("sitting:" + id))
      && (await store7.get("sittings_index")).length === 6
      && !store7.map.has("sittings"));
const crowdAnswer = await core7.submit(crowdIds[0], "D1-R1", { selected_index: 0 });
check("a crowded sitting still functions (submit advances)",
      crowdAnswer.item && crowdAnswer.item.item_id === "D1-R2");
const pushBlocked = await core7.ingestBundle(bundle);
check("a bundle push is refused while sittings are open (N-2)",
      pushBlocked.ok === false
      && pushBlocked.error.includes("a sitting is in progress"),
      JSON.stringify(pushBlocked));
const voidOne = await core7.voidSitting(crowdIds[0]);
check("void closes one sitting through the closure machinery (N-2)",
      voidOne.ok === true && voidOne.close_reason === "voided"
      && typeof voidOne.close_head === "string");
const voidedRecord = await core7.getRunRecord(crowdIds[0]);
check("the voided sitting's record verifies with reason voided (N-2)",
      voidedRecord !== null && voidedRecord.close_reason === "voided"
      && await verifyChain(voidedRecord));
const voidAgain = await core7.voidSitting(crowdIds[0]);
check("voiding a closed sitting is refused by name (N-2)",
      voidAgain.ok === false && voidAgain.error === "sitting_already_closed");
const voidGhost = await core7.voidSitting("deadbeef0000");
check("voiding an unknown sitting is refused by name (N-2)",
      voidGhost.ok === false && voidGhost.error === "no_such_sitting");
for (const id of crowdIds.slice(1)) await core7.voidSitting(id);
const pushOpen = await core7.ingestBundle(bundle);
check("the bundle gate opens once every sitting is closed/voided (N-2)",
      pushOpen.ok === true, JSON.stringify(pushOpen));

// ------------------------------------------------- N-2 migration: legacy single-value layout
const store8 = new MemoryStore();
const legacySitting = {
  sitting_id: "legacydummy01", email: "dummy@test.example",
  closed: true, close_reason: "completed", accumulated_active_ms: 1000,
  last_hash: "a".repeat(64), close_head: null,
  events: [{ seq: 0, type: "sitting_started" }],
};
await store8.put("sittings", { legacydummy01: legacySitting });
const core8 = new EdgeCore(store8, () => nowMs);
const migratedList = await core8.listSittings();
check("legacy sittings migrate to per-sitting keys on first access (N-2)",
      migratedList.length === 1
      && migratedList[0].sitting_id === "legacydummy01"
      && (await store8.get("sittings")) === null
      && JSON.stringify(await store8.get("sitting:legacydummy01"))
         === JSON.stringify(legacySitting)
      && (await store8.get("sittings_index")).includes("legacydummy01"));

// ------------------------------------------------- W-1 fixture: break time is not active time
// Jordan's ruling: the 90 minutes are ACTIVE time and the timer runs
// only while the sitter is working. A between-domain break with the
// page open (heartbeats every 5 s) must charge nothing, and the break's
// duration must still be on the record as break time.
let now9 = 1_700_000_000_000;
const core9 = new EdgeCore(new MemoryStore(), () => now9);
const adv9 = ms => { now9 += ms; };
await core9.ingestBundle(bundle);
const BLABEL = "break-label", BCODE = "22224444", BSALT = "breaksalt";
await core9.issueCode(BLABEL, BSALT, await sha256hex(BSALT + ":" + BCODE));
await core9.login(BLABEL, BCODE);
let bView = await core9.startSitting(BLABEL, "break-device");
const bSid = bView.sitting_id;
adv9(HEARTBEAT_MS);
bView = await core9.heartbeat(bSid);  // 5 s of working time on D1-R1
check("W-1 fixture: working heartbeats accrue before the break",
      bView.accumulated_active_ms === HEARTBEAT_MS,
      "active=" + bView.accumulated_active_ms);
await core9.submit(bSid, "D1-R1", { selected_index: 0 });
await core9.idk(bSid, "D1-R2");
await core9.submit(bSid, "D1-R3", { text: "fixture answer" });
await core9.submit(bSid, "D1-R4", { fields: { A: "a", B: "b" } });
bView = await core9.submit(bSid, "D1-R5", { fields: { A: "a", B: "b" } });
bView = await core9.confidenceSubmit(bSid, {}, "D1");
check("W-1 fixture: D1 completes to domain_end at 5 s active",
      bView.screen === "domain_end"
      && bView.accumulated_active_ms === HEARTBEAT_MS, bView.screen);
bView = await core9.takeBreak(bSid);
check("W-1 fixture: the break opens", bView.screen === "break");
for (let i = 0; i < 120; i++) { adv9(HEARTBEAT_MS); bView = await core9.heartbeat(bSid); }
check("a 10-minute break with the page open charges no active time (W-1)",
      bView.screen === "break"
      && bView.accumulated_active_ms === HEARTBEAT_MS,
      "active=" + bView.accumulated_active_ms);
check("the deadline is untouched by break time (W-1)",
      bView.remaining_active_ms === DEADLINE_MS - HEARTBEAT_MS,
      "remaining=" + bView.remaining_active_ms);
bView = await core9.resumeBreak(bSid);
check("break resume returns to domain_end, active time unchanged (W-1)",
      bView.screen === "domain_end"
      && bView.accumulated_active_ms === HEARTBEAT_MS, bView.screen);
const bSt = await core9._loadSitting(bSid);
const breakEv = bSt.events.find(e => e.type === "break");
check("the break event records the full 600 s as break time (W-1)",
      Boolean(breakEv) && breakEv.duration_ms === 600_000
      && breakEv.seconds === 600,
      breakEv ? JSON.stringify(breakEv) : "no break event");
bView = await core9.continueNext(bSid);
check("continue after the break starts D2 (W-1)",
      bView.screen === "item" && bView.item.item_id === "D2-R1");
await core9.endSitting(bSid);
const bRecord = await core9.getRunRecord(bSid);
check("the run record carries break time apart from active time (W-1)",
      bRecord !== null && bRecord.break_count === 1
      && bRecord.break_ms_observed === 600_000
      && bRecord.accumulated_active_ms === HEARTBEAT_MS);
check("the break fixture's record verifies end to end (W-1)",
      bRecord !== null && await verifyChain(bRecord));

// ------------------------------------------------- labels: case-insensitive identity (Jordan 2026-12-02)
// The identity is a name or word the sitter chooses — never an email —
// and case does not matter: "Jordan", "jordan" and "JORDAN" are one
// identity, keyed by the normalized form.
let now10 = 1_700_000_000_000;
const store10 = new MemoryStore();
const core10 = new EdgeCore(store10, () => now10);
await core10.ingestBundle(bundle);
const CASE_IP = "198.51.100.40";
const caseIssue = await core10.selfIssue("Jordan", CASE_IP, "");
check("self-issue accepts a plain name as the label",
      caseIssue.ok === true && /^[0-9]{8}$/.test(caseIssue.code || ""),
      JSON.stringify(caseIssue));
check("the identity is stored under the normalized label",
      caseIssue.label === "jordan"
      && Boolean((await store10.get("identities"))["jordan"])
      && !("Jordan" in ((await store10.get("identities")) || {})));
const caseLoginUpper = await core10.login("JORDAN", caseIssue.code);
check("login with a different case variant resolves to the same identity",
      caseLoginUpper.ok === true);
const caseLoginPadded = await core10.login("  jordan  ", caseIssue.code);
check("login trims surrounding whitespace before resolving",
      caseLoginPadded.ok === true);
const caseReissue = await core10.selfIssue("JORDAN", CASE_IP, "");
check("a second self-issue under a different case hits the same cooldown",
      caseReissue.ok === false && caseReissue.error === "cooldown",
      JSON.stringify(caseReissue));
const CSALT = "casesalt", CCODE = "33334444";
await core10.issueCode("Test Person", CSALT, await sha256hex(CSALT + ":" + CCODE));
const caseAdminLogin = await core10.login("test person", CCODE);
check("an admin-issued label with a space signs in under any case",
      caseAdminLogin.ok === true);
const punct = await core10.selfIssue("O'Brien Jr.", CASE_IP, "");
check("apostrophes and periods are allowed in a label", punct.ok === true);
const punctLogin = await core10.login("o'brien jr.", punct.code);
check("a punctuation label signs in under its normalized form",
      punctLogin.ok === true);

// ------------------------------------------------- results + queue: post-submission status (Jordan 2026-12-02)
// A sitter who returns with their label + code after their sitting
// closed lands on a status screen: their place in the scoring queue,
// or their published results once scoring has been published.
let now11 = 1_700_000_000_000;
const store11 = new MemoryStore();
const core11 = new EdgeCore(store11, () => now11);
await core11.ingestBundle(bundle);
async function closedSitting(label, issueFn) {
  const issued = await issueFn(label);
  await core11.login(label, issued.code);
  const started = await core11.startSitting(label, "queue-device");
  await core11.submit(started.sitting_id, "D1-R1", { selected_index: 0 });
  await core11.endSitting(started.sitting_id);
  return started.sitting_id;
}
const qaIssue = await core11.selfIssue("queue-one", "198.51.100.50", "");
const qaSid = await closedSitting("queue-one", async () => qaIssue);
const QB_SALT = "queuesalt", QB_CODE = "44445555";
await core11.issueCode("queue-two", QB_SALT, await sha256hex(QB_SALT + ":" + QB_CODE));
const qbSid = await closedSitting("queue-two", async () => ({ code: QB_CODE }));
const qcIssue = await core11.selfIssue("queue-three", "198.51.100.50", "");
await core11.login("queue-three", qcIssue.code);
const qcStarted = await core11.startSitting("queue-three", "queue-device");
const qcSid = qcStarted.sitting_id;
await core11.voidSitting(qcSid);
const qaLogin = await core11.login("queue-one", qaIssue.code);
check("a closed sitting's owner signs in to the status screen (results feature)",
      qaLogin.ok === true && qaLogin.view.screen === "status",
      JSON.stringify(qaLogin.view && qaLogin.view.screen));
check("the first closed sitting is #1 in the scoring queue",
      qaLogin.view.queue_position === 1,
      "position=" + qaLogin.view.queue_position);
const qbLogin = await core11.login("queue-two", QB_CODE);
check("the second closed sitting is #2 in the scoring queue",
      qbLogin.view.screen === "status" && qbLogin.view.queue_position === 2,
      JSON.stringify(qbLogin.view));
const qcStatus = await core11.sittingStatus(qcSid);
check("a voided sitting never enters the queue",
      qcStatus !== null && qcStatus.screen === "status"
      && qcStatus.queue_position === null
      && qaLogin.view.queue_position === 1);
check("stateOrStatus serves the status view for a closed sitting",
      (await core11.stateOrStatus(qbSid)).screen === "status");
now11 += SELF_ISSUE_TTL_MS + 24 * 60 * 60 * 1000;  // 8 days pass
const qaLateLogin = await core11.login("queue-one", qaIssue.code);
check("a self-issued code older than 7 days still signs in when it owns a closed sitting",
      qaLateLogin.ok === true && qaLateLogin.view.screen === "status",
      JSON.stringify(qaLateLogin));
function fixtureSummary(sittingId, score) {
  return {
    sitting_id: sittingId, form_id: "battery-v1",
    domains: ["D1", "D2", "D3", "D6", "D7", "D8", "D10", "D11", "D12"]
      .map(d => ({ domain: d, title: "Domain " + d, status: "valid",
                   band: "R3", score, annotation: null,
                   interval: ["6.0", "8.5"] })),
    overall: { score: "7.1", interval: ["5.9", "8.2"] },
    practice: { advance_message: NOTICE,
                label: "PRACTICE TARGET — fixture.", probe_checks: "Fixture checks" },
  };
}
const pub1 = await core11.publishResult(qaSid, fixtureSummary(qaSid, "7.5"));
check("publishing a result for a closed sitting succeeds",
      pub1.ok === true && pub1.replaced === false, JSON.stringify(pub1));
const qaResults = await core11.login("queue-one", qaIssue.code);
check("after publishing, the owner signs in to the results view",
      qaResults.view.screen === "results", qaResults.view.screen);
check("the results view carries all 9 domain lines and the overall figure",
      qaResults.view.result.domains.length === 9
      && qaResults.view.result.domains.every(d => d.score === "7.5")
      && qaResults.view.result.overall.score === "7.1");
check("the results view carries the advance message verbatim",
      qaResults.view.result.practice.advance_message === NOTICE);
const qbAfter = await core11.login("queue-two", QB_CODE);
check("a published sitting leaves the queue (the second sitter is now #1)",
      qbAfter.view.screen === "status" && qbAfter.view.queue_position === 1,
      JSON.stringify(qbAfter.view));
const pubSame = await core11.publishResult(qaSid, fixtureSummary(qaSid, "7.5"));
check("re-publishing identical scores is accepted as already published",
      pubSame.ok === true && pubSame.already_published === true);
const pubDiff = await core11.publishResult(qaSid, fixtureSummary(qaSid, "7.6"));
check("re-publishing different scores without --replace is refused",
      pubDiff.ok === false && pubDiff.error === "result_conflict",
      JSON.stringify(pubDiff));
const pubRepl = await core11.publishResult(qaSid, fixtureSummary(qaSid, "7.6"), true);
check("re-publishing different scores with --replace succeeds, marked replaced",
      pubRepl.ok === true && pubRepl.replaced === true);
const qaReplaced = await core11.login("queue-one", qaIssue.code);
check("the replaced result is what the sitter now sees",
      qaReplaced.view.result.domains.every(d => d.score === "7.6"));
const pubVoided = await core11.publishResult(qcSid, fixtureSummary(qcSid, "7.5"));
check("publishing for a voided sitting is refused by name",
      pubVoided.ok === false && pubVoided.error === "voided_not_publishable");
const pubGhost = await core11.publishResult("deadbeef0000", fixtureSummary("deadbeef0000", "7.5"));
check("publishing for an unknown sitting is refused by name",
      pubGhost.ok === false && pubGhost.error === "no_such_sitting");
const QD_SALT = "queuedsalt", QD_CODE = "66667777";
await core11.issueCode("queue-four", QD_SALT, await sha256hex(QD_SALT + ":" + QD_CODE));
await core11.login("queue-four", QD_CODE);
const qdStarted = await core11.startSitting("queue-four", "queue-device");
const pubOpen = await core11.publishResult(qdStarted.sitting_id, fixtureSummary(qdStarted.sitting_id, "7.5"));
check("publishing for an open sitting is refused by name",
      pubOpen.ok === false && pubOpen.error === "sitting_not_closed");
await store11.put("sitting:legacyx1", {
  sitting_id: "legacyx1", label: "legacy", closed: true,
  close_reason: "completed", events: [], last_hash: "x",
});
const pubLegacy = await core11.publishResult("legacyx1", fixtureSummary("legacyx1", "7.5"));
check("publishing for a legacy (pre-binding) record is refused as legacy_unbound",
      pubLegacy.ok === false && pubLegacy.error.includes("legacy_unbound"),
      JSON.stringify(pubLegacy));

// ------------------------------------------------- registration gate (Jordan 2026-12-02)
// A watcher counts sitters every 10 minutes; at 20 the gate closes
// and NEW sitters are disallowed until Jordan reopens registration
// manually. Closing refuses self-issue and the start of a new sitting
// (admin codes included) — and nothing else.
let now13 = 1_700_000_000_000;
const core13 = new EdgeCore(new MemoryStore(), () => now13);
await core13.ingestBundle(bundle);
check("registration gate defaults to open",
      await core13.registrationOpen() === true);
const gateSelf = await core13.selfIssue("gate-one", "198.51.100.60", "");
check("gate open: self-issue works as before", gateSelf.ok === true);
await core13.login("gate-one", gateSelf.code);
const gateStart = await core13.startSitting("gate-one", "gate-device");
check("gate open: starting a sitting works as before",
      gateStart.screen === "item" && Boolean(gateStart.sitting_id));
const GSALT = "gatesalt", GCODE = "12121212";
await core13.issueCode("gate-two", GSALT, await sha256hex(GSALT + ":" + GCODE));
await core13.setRegistration(false);
check("the gate reports closed once set closed",
      await core13.registrationOpen() === false);
const gateSelfClosed = await core13.selfIssue("gate-three", "198.51.100.60", "");
check("gate closed: self-issue is refused registration_paused",
      gateSelfClosed.ok === false
      && gateSelfClosed.error === "registration_paused",
      JSON.stringify(gateSelfClosed));
const gateAdminLogin = await core13.login("gate-two", GCODE);
check("gate closed: a fresh admin code can still sign in",
      gateAdminLogin.ok === true);
const gateAdminStart = await core13.startSitting("gate-two", "gate-device");
check("gate closed: a fresh admin code cannot start a sitting (registration_paused)",
      gateAdminStart.screen === "registration_paused"
      && gateAdminStart.error === "registration_paused",
      JSON.stringify(gateAdminStart));
const gateResume = await core13.state(gateStart.sitting_id);
check("gate closed: an in-progress sitting still resumes (state serves its item)",
      gateResume.screen === "item", gateResume.screen);
const gateSubmit = await core13.submit(gateStart.sitting_id, "D1-R1", { selected_index: 1 });
check("gate closed: an in-progress sitting still accepts answers and finishes",
      gateSubmit.item && gateSubmit.item.item_id === "D1-R2");
await core13.endSitting(gateStart.sitting_id);
const gateStatus = await core13.sittingStatus(gateStart.sitting_id);
check("gate closed: a closed sitting's status screen still renders",
      gateStatus !== null && gateStatus.screen === "status"
      && gateStatus.queue_position === 1, JSON.stringify(gateStatus));
const gatePub = await core13.publishResult(
  gateStart.sitting_id, fixtureSummary(gateStart.sitting_id, "7.5"));
check("gate closed: publishing a result still works",
      gatePub.ok === true, JSON.stringify(gatePub));
const gateResults = await core13.sittingStatus(gateStart.sitting_id);
check("gate closed: a closed sitting's results screen still renders",
      gateResults !== null && gateResults.screen === "results");
await core13.setRegistration(true);
check("the gate reports open once reopened",
      await core13.registrationOpen() === true);
const gateSelfAgain = await core13.selfIssue("gate-three", "198.51.100.60", "");
check("gate reopened: self-issue works again", gateSelfAgain.ok === true);
await core13.login("gate-two", GCODE);
const gateStartAgain = await core13.startSitting("gate-two", "gate-device");
check("gate reopened: starting a sitting works again",
      gateStartAgain.screen === "item" && Boolean(gateStartAgain.sitting_id));
// The watcher script's count rule, exercised against the script
// itself: only FINISHED real sittings count (closed as completed,
// early_end, or timeout); dummies, open, and voided never count.
const watcherFixture = [
  { sitting_id: "d1", label: "dummy-inspection@wardenlog.org", closed: true, close_reason: "completed" },
  { sitting_id: "d2", label: "dummy-usability@wardenlog.org", closed: true, close_reason: "early_end" },
  { sitting_id: "r1", label: "sitter-one", closed: false, close_reason: null },
  { sitting_id: "r2", label: "friend-one", closed: true, close_reason: "completed" },
  { sitting_id: "r3", label: "friend-two", closed: true, close_reason: "early_end" },
  { sitting_id: "r4", label: "friend-three", closed: true, close_reason: "voided" },
];
const watcherCount = execFileSync("python3", ["-c",
  "import json, sys\n"
  + "sys.path.insert(0, sys.argv[1])\n"
  + "from sitter_watch import count_sittings\n"
  + "print(count_sittings(json.load(sys.stdin)))",
  join(HERE, "..", "local")],
  { input: JSON.stringify(watcherFixture), encoding: "utf8" }).trim();
check("watcher count = finished real sittings only (dummies/open/voided excluded)",
      watcherCount === "2", "count=" + watcherCount);

// ------------------------------------------------------------ mobile/static checks
const pub = join(HERE, "..", "worker", "public");
const html = readFileSync(join(pub, "index.html"), "utf8");
const css = readFileSync(join(pub, "style.css"), "utf8");
const js = readFileSync(join(pub, "app.js"), "utf8");
check("mobile: viewport meta present", html.includes('name="viewport"'));
check("mobile: pause button markup present", html.includes('id="pause-btn"'));
check("mobile: tap targets >= 44px in CSS", /min-height:\s*2\.75rem/.test(css));
check("mobile: small-viewport media query present", css.includes("@media (max-width: 480px)"));
check("mobile: inputs at 16px (no iOS focus zoom)",
      /input:not\(\[type="radio"\]\), textarea \{[^}]*font-size:\s*1rem/.test(css));
check("mobile: pause button wired in the client", js.includes('getElementById("pause-btn")'));
check("mobile: heartbeat polls every 5 seconds", js.includes("sincePoll >= 5000"));
check("mobile: two-field inputs render as textareas",
      js.includes('el("textarea")') && js.includes('"field-" + index'));
check("self-issue: the client offers a Get a code path",
      js.includes("Get a code") && js.includes('"issue-code"'));
check("self-issue: the issued code is shown once on screen",
      js.includes("issued-code") && css.includes(".issued-code"));
check("labels: the sign-in form asks for a Name, not an email",
      js.includes('labelFor(name, "Name")') && js.includes('"login-name"')
      && js.includes('api("login", { label:'));
check("labels: the get-a-code form asks for a Name with the case hint",
      js.includes('"issue-name"') && js.includes("not case sensitive")
      && js.includes('api("issue-code", { label:'));
check("labels: no email copy remains anywhere in the client",
      !/email/i.test(js) && !/email/i.test(html));
check("results: the client renders the queue position on a status screen",
      js.includes("renderStatus") && js.includes("in the scoring queue"));
check("results: the client renders a results screen with the advance message",
      js.includes("renderResults") && js.includes("advance_message")
      && js.includes("Your results"));
check("registration gate: the client shows the plain paused message on self-issue refusal",
      js.includes("registration_paused")
      && js.includes("Registration is paused while results are reviewed. If you already have a code, you can still sign in."));
check("registration gate: the client renders a paused screen for a refused start",
      js.includes("renderRegistrationPaused")
      && js.includes('"registration_paused"'));

// ------------------------------------------------- F-1/F-3: worker shell
// Security audit 2026-12-02, findings F-1 (non-constant-time
// credential comparison) and F-3 (no /api/* body cap). These fixtures
// drive the real CapTestDO (worker.js) over a Map-backed storage shim:
// the machine-token check and the body cap live in the shell, not the
// core, so the core-level fixtures above cannot reach them.
check("F-1: constantTimeEqual accepts equal digests",
      constantTimeEqual("a".repeat(64), "a".repeat(64)) === true);
check("F-1: constantTimeEqual refuses a differing digest",
      constantTimeEqual("a".repeat(64), "a".repeat(63) + "b") === false);
check("F-1: constantTimeEqual refuses a different-length value",
      constantTimeEqual("a".repeat(64), "a".repeat(63)) === false);

class DOStorageShim {
  constructor() { this.map = new Map(); }
  async get(k) { return this.map.has(k) ? structuredClone(this.map.get(k)) : undefined; }
  async put(k, v) {
    if (typeof k === "string") this.map.set(k, structuredClone(v));
    else for (const [name, entry] of Object.entries(k)) {
      this.map.set(name, structuredClone(entry));
    }
  }
  async delete(k) { this.map.delete(k); }
}
const WTOKEN = "harness-machine-token";
const wdo = new CapTestDO({ storage: new DOStorageShim() },
  { MACHINE_TOKEN: WTOKEN,
    MANIFEST_SHA256: await sha256hex(bundle.files["manifest.json"]) });
const wfetch = (path, { method = "GET", body, headers = {} } = {}) =>
  wdo.fetch(new Request("https://harness.invalid" + path, {
    method,
    headers: { "Content-Type": "application/json", ...headers },
    body: body === undefined ? undefined
      : typeof body === "string" ? body : JSON.stringify(body),
  }));

const sitOk = await wfetch("/admin/sittings",
  { headers: { "X-Machine-Token": WTOKEN } });
check("F-1: the correct machine token is still accepted",
      sitOk.status === 200, "status=" + sitOk.status);
const sitWrongHeader = await wfetch("/admin/sittings",
  { headers: { "X-Machine-Token": "wrong-token" } });
check("F-1: a wrong machine token (header) is still refused 401",
      sitWrongHeader.status === 401, "status=" + sitWrongHeader.status);
const sitWrongBearer = await wfetch("/admin/sittings",
  { headers: { Authorization: "Bearer wrong-token" } });
check("F-1: a wrong machine token (bearer) is still refused 401",
      sitWrongBearer.status === 401, "status=" + sitWrongBearer.status);
const sitNoToken = await wfetch("/admin/sittings");
check("F-1: a missing machine token is still refused 401",
      sitNoToken.status === 401, "status=" + sitNoToken.status);

const pushRes = await wfetch("/admin/bundle",
  { method: "POST", body: bundle, headers: { "X-Machine-Token": WTOKEN } });
const pushBody = await pushRes.json();
check("worker: bundle push through the DO succeeds end to end",
      pushRes.status === 200 && pushBody.ok === true,
      "status=" + pushRes.status + " " + JSON.stringify(pushBody));
const bigPushRes = await wfetch("/admin/bundle",
  { method: "POST", body: { ...bundle, pad: "x".repeat(70 * 1024) },
    headers: { "X-Machine-Token": WTOKEN } });
const bigPushBody = await bigPushRes.json();
check("F-3: an admin body over 64 KB still works (the cap is /api-only)",
      bigPushRes.status === 200 && bigPushBody.ok === true,
      "status=" + bigPushRes.status + " " + JSON.stringify(bigPushBody));

const RSALT = "routesalt", RCODE = "24681357";
await wdo.core.issueCode("Route-Test", RSALT, await sha256hex(RSALT + ":" + RCODE));
const loginRes = await wfetch("/api/login",
  { method: "POST", body: { label: "route-test", code: RCODE } });
const loginBody = await loginRes.json();
check("worker: a normal /api/login succeeds",
      loginRes.status === 200 && loginBody.ok === true && Boolean(loginBody.token),
      "status=" + loginRes.status + " " + JSON.stringify(loginBody));

await wdo.core.issueCode("Route-Lock", RSALT, await sha256hex(RSALT + ":" + RCODE));
for (let i = 0; i < 4; i++) {
  const r = await wfetch("/api/login",
    { method: "POST", body: { label: "route-lock", code: "00000000" } });
  const b = await r.json();
  check("F-1: wrong code via /api/login rejected (attempt " + (i + 1) + ")",
        r.status === 401 && b.error === "invalid_code",
        "status=" + r.status + " " + JSON.stringify(b));
}
const fifthRes = await wfetch("/api/login",
  { method: "POST", body: { label: "route-lock", code: "00000000" } });
const fifthBody = await fifthRes.json();
check("F-1: the fifth wrong code still locks the identity",
      fifthRes.status === 401 && fifthBody.error === "locked",
      "status=" + fifthRes.status + " " + JSON.stringify(fifthBody));

const bigLoginRes = await wfetch("/api/login",
  { method: "POST",
    body: JSON.stringify({ label: "route-test", code: RCODE,
                           pad: "x".repeat(70 * 1024) }) });
const bigLoginBody = await bigLoginRes.json();
check("F-3: a /api/login body over 64 KB is refused body_too_large (413)",
      bigLoginRes.status === 413 && bigLoginBody.error === "body_too_large",
      "status=" + bigLoginRes.status + " " + JSON.stringify(bigLoginBody));
const loginAfterRes = await wfetch("/api/login",
  { method: "POST", body: { label: "route-test", code: RCODE } });
const loginAfterBody = await loginAfterRes.json();
check("F-3: a normal login still succeeds after the oversized refusal",
      loginAfterRes.status === 200 && loginAfterBody.ok === true,
      "status=" + loginAfterRes.status);

console.log(failures === 0 ? "\nALL CHECKS PASSED" : "\n" + failures + " CHECK(S) FAILED");
process.exit(failures === 0 ? 0 : 1);
