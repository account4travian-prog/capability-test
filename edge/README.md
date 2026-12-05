# Capability test — Cloudflare edge hosting layer

Built 2026-12-02 under Jordan's ruled architecture. **Nothing here is
deployed.** The frozen v6 release, the scoring engine (`src/`), the
blueprint and the restricted records are untouched — verified after the
build: `release/v6` SHA256SUMS all OK; `src/score.py` / `report.py` /
`presenter.py` hashes match the v6 acceptance record exactly.

## Architecture — what runs where

```
sitter's browser ──► Cloudflare Worker + static page   intelligence.wardenlog.org
                        │  sign-in, sitting state machine, hash-chained event log
                        │  (one Durable Object, "main")
                        ▲
                        │  /admin/* only, MACHINE_TOKEN credential,
                        │  always initiated outbound by the local machine
local machine ──────────┘  push bundle before a sitting · issue codes ·
                           pull finished run record · score locally (frozen engine)
```

- **Sitters reach only the Worker.** The local machine is never publicly
  reachable: no tunnel, no inbound route. It pushes the signed release
  bundle up before a sitting and pulls the finished run record down
  after; scoring and reporting run locally on the frozen engine,
  unmodified.
- **Worker** (`worker/src/worker.js` + `worker/src/core.js`, plain JS,
  no build step): serves the static client, the sign-in endpoint, and
  the sitting API. All logic lives in `core.js` (`EdgeCore`), which is
  environment-agnostic — the Durable Object wraps it, and the test
  harness runs the identical code under Node.
- **Static client** (`worker/public/`): a mobile-first port of
  `src/web/presenter.js`'s rendering (same screens, same fixed strings)
  plus the sign-in screen, a 5-second heartbeat, and the Pause bar.
- **Local tool** (`local/captest_edge.py`, Python stdlib): `push`,
  `issue`, `pull` as described below.

### Storage decision: Durable Object, not KV

Sitting state lives in a single Durable Object. The state machine needs
serialized, strongly consistent writes: commit-once answer semantics,
the confidence lock, and the append-only hash chain all break if two
writes can interleave or a read can return a stale state. KV is
eventually consistent, so a KV build would carry exactly that caveat on
every guarantee the administration protocol makes. One DO named `main`
holds the bundle, identities, sessions and sittings; sittings are rare
and single-sitter, so a single instance is not a throughput concern.
If the account plan cannot provision Durable Objects, deployment stops
there — no KV fallback is implemented, deliberately.

## Sign-in (Jordan-ruled)

A sitter **label** — a name or word the sitter chooses, not case
sensitive — + an 8-digit code **issued per sitter**, no confirmation
step. No email is collected (Jordan ruling, 2026-12-02).
`captest_edge.py issue` generates the code with a CSPRNG, registers only
`salt + SHA-256(salt:code)` with the Worker, and prints the code once;
the code itself is stored nowhere. Sign-in attempts are throttled: 5
consecutive failures lock the identity for 15 minutes (edge addition —
the local presenter had no sign-in at all). A successful sign-in creates
a session token (stored hashed at rest); the token dies with a pause.

## Bundle format and ingest

`push` verifies the release locally (manifest + SHA256SUMS), recomputes
the advance screen-feasibility notice with the **frozen engine** exactly
as `src/presenter.py` does, and uploads
`{files: {presentation.json, manifest.json, SHA256SUMS.txt,
screen-feasibility.json}, advance_message}`. Scoring inputs (judge
tables) are **not** uploaded — judge data never goes to the edge. The
Worker re-verifies on ingest: every file against SHA256SUMS, the
presentation and feasibility files against the manifest's pins, purpose
must be `battery`, and the envelope's advance message must equal the
committed feasibility file's. Any mismatch → refusal. Bundle
replacement is refused while a sitting is unclosed. On every sign-in,
start and commit, the stored bundle is re-verified; a failure trips the
same fail-closed interruption as the local presenter
("Administration interrupted."), with the same verified technical-resume
conditions (hash verifies again, identical item, active time remaining).

## Run-record export and local conversion

Every sitting event is appended to a SHA-256 hash chain
(`hash = SHA256(prev_hash + canonical(event))`, genesis bound to the
sitting ID and manifest hash). On close, the Worker stores the run
record: sitting_id, identity (label), device, form and manifest hash,
wall start/finish, total wall ms, accumulated active ms, the pause
profile (pause count, observed gap ms), close reason, all answers in
presentation order, confidence ratings, and the full event log.
`GET /admin/runs/<id>` serves it to the **machine credential only** —
never to a sitter session.

`pull` downloads the record, verifies the chain (a second, independent
Python implementation), and writes the exact run-dir files
`src/score.py` consumes: `responses.json`, `confidence.json`,
`run-meta.json` (with `assumptions_endorsed: null` — never presumed,
the presenter R-2 rule carried over unchanged), `events.jsonl`, plus
`edge-run-record.json` (the full edge record) alongside.

**Fields the edge cannot supply:** none for the frozen run-dir contract.
`device` is captured from the sitter's browser at start, as the local
presenter does; `invalid_domains` is written `{}` exactly as the local
presenter's export writes it (invalidation is a scoring-side act, not
an administration one). Marks files are not part of the run export on
either presenter — scorers add locked marks afterwards, unchanged.

## Results and the scoring queue (Jordan ruling, 2026-12-02)

After a sitting closes, signing in with the same label + code no
longer dead-ends: the sitter lands on a **status screen** — either
their published results, or "You are #N in the scoring queue" with a
note that results appear there when scoring completes. The queue is
computed edge-side from closed sittings in the current payload-bound
record format only (legacy records and voided sittings never enter
it), ordered by close time; a position counts only the earlier-closed
sittings still unpublished, so a published sitting leaves the queue.
The 7-day self-issue expiry never cuts this off — it applies only to
codes that never started a sitting.

Results reach the edge through exactly one new flow:
`captest_edge.py publish-result` takes a scored run dir (the pulled
run dir + the frozen engine's `scores.json`), re-verifies the pulled
record against the named release **before uploading anything**, builds
the sitter-facing summary with the frozen report module's own display
helpers — per-domain one-decimal score + band + interval, the overall
figure, and the practice-target lines including the advance message
verbatim (scores only: no item content, no judge detail) — and posts
it to `POST /admin/publish-result` under the machine credential. A
second publish that disagrees with the first on any score is refused
(`result_conflict`) unless `--replace` is passed, which the response
records. Status and results are reachable only through the owning
sitting's own session — there is no list endpoint and no cross-sitter
position data.

## Registration gate (Jordan ruling, 2026-12-02)

A watcher counts finished sitters every 15 minutes; at **5 finished
sitters** new sitters are disallowed until Jordan reopens registration manually.
The gate is a single Durable Object value, default **open**, readable
and settable only under the machine credential
(`GET`/`POST /admin/registration`). While closed, the Worker refuses
self-issue (`registration_paused`, with a plain on-screen message)
and the starting of any **new** sitting — admin-issued codes
included — and nothing else changes: in-progress sittings resume and
finish, closed sittings keep their status/results screens, sign-in
works, and every admin path (issue, pull, void, publish) keeps
working. The counting half is `local/sitter_watch.py`: it counts
finished sittings only (closed as completed, early_end, or timeout),
excluding the two legacy dummy records and the project's own
audit-probe sittings, trips the gate at 5,
and verifies the trip by re-reading both endpoints before reporting;
`--reopen` is the manual reopen Jordan uses after reviewing results.

## Pause profile in the pulled record

The event log shows the whole administration: `pause` events carry the
accumulated active time at pause; `resume` events (sign-in) and
`checkin_gap` events (a heartbeat that arrives after a long gap — a
closed tab, a slept phone) carry the observed wall-clock gap, of which
only one heartbeat interval was folded into active time. The record's
summary fields give pause count, total observed gap, total wall time
vs total active time directly.

## Mobile

The sitting is designed to be completable on a phone (Android Chrome /
mobile Safari class): responsive layout to ~360px, no hover-dependent
interactions, buttons ≥48px and radio rows ≥44px, 16px input text (no
iOS focus zoom), full-width stacked actions under 480px, two-field R5
inputs and confidence radios as large tap targets, and the Pause button
in a fixed bar reachable on every sitting screen.

**Verified by the harness (DOM/static level):** viewport meta, pause-bar
markup and wiring, ≥44px targets in CSS, the ≤480px media query, 16px
input rule, 5-second heartbeat, two-field rendering. **Only a real
device can confirm:** actual rendering and keyboard behaviour on
Android Chrome and mobile Safari, heartbeat behaviour under mobile
browser timer throttling and screen sleep (throttling reads as a pause
— active time simply stops accruing, which is the safe direction), and
safe-area layout. The pilot sitting is the real-device check.

## Tests

`tests/harness.mjs` (Node, in-memory store, injected clock) runs the
identical `EdgeCore` the Durable Object wraps: bundle accept/refuse,
sign-in success/failure/lockout, the full sitting flow, confidence
auto-lock, break mechanics, pause + resume without clock reset, gap
folding, the 90:00 active-time deadline, hash-chain verify + tamper
detection, and the mobile static checks — 47 checks. `tests/
convert_check.py` cross-verifies the chain in Python, converts the
record with the real tool code, and feeds the result to the frozen
`src.score.load_run`. **All passing**; output in
`tests/TEST-RESULTS.txt`, including a push-path check against the real
v6 release (computed notice == committed notice; presentation hash
`075482c6…`).

## Deploy steps still needed (not done here)

1. Cloudflare account access for the account holding the
   **wardenlog.org** zone (Jordan's production account — the coordinator's own
   Cloudflare account is a different one).
2. `cd worker && npx wrangler deploy` (creates the Worker + DO).
3. `npx wrangler secret put MACHINE_TOKEN` — generate a long random
   value; store it only in the local tool's environment.
4. DNS: route `intelligence.wardenlog.org` to the Worker (Workers
   custom domain in the dashboard or `routes` in wrangler.toml).
5. Smoke test with a fixture bundle + fixture code before any real
   bundle push. **No real sitter codes exist yet** — the harness used
   fixture identities only.

## Delta list — every place the edge differs from the frozen local presenter

For the outside delta review. D-1 is first by design: it is the
deliberate, ruled departure.

- **D-1 — Clock model change (Jordan's ruling, 2026-12-02).** The
  frozen presenter enforces a 90:00 **wall-clock** deadline from first
  start ("The clock keeps running", breaks included, day-change close).
  The edge enforces 90:00 of **accumulated active time**: state stores
  `accumulated_active_ms` plus a last-check-in timestamp; the client
  heartbeats every 5 s and only checked-in time accrues. A sitter can
  pause two ways — the **Pause button** (logs a `pause` event, revokes
  the session, returns to the login interface) or **closing the
  tab/window** (implicit pause: accrual stops at the last heartbeat
  plus at most one heartbeat interval; the next sign-in logs a `resume`
  event with the observed gap). Resume returns to the exact item/screen
  left off, including mid-item; the deadline never resets and
  accumulated active time never decreases. Consequences taken with the
  ruling: (a) the confidence screen's 30-second auto-lock also runs on
  active time, so pausing on the confidence screen does not auto-lock
  it; (b) break durations are recorded in active ms, not wall seconds;
  (c) the local presenter's **different-calendar-day close is dropped**
  — under a pause model it would be an expiry, and no expiry was ruled.
  A paused sitting **does not expire** on any schedule of ours; no bound
  was invented. (Flag, not a choice: Durable Object storage is durable,
  so an abandoned sitting simply sits there until closed by the sitter
  or by an administrator pulling/voiding it manually — if Jordan ever
  wants a bound, it needs his ruling, not an implementer's.)
- **D-2 — Advance notice: cross-checked, not recomputed at the edge.**
  The local presenter recomputes the screen-feasibility notice from
  hash-verified scoring inputs on every start. The Worker cannot run
  the frozen Python engine, and judge data is not uploaded. Instead the
  machine recomputes the notice with the frozen engine at push time and
  the Worker requires it to equal the notice in the committed,
  hash-verified `screen-feasibility.json`. The notice string itself is
  byte-identical; what differs is where the recomputation happens.
- **D-3 — Sign-in exists.** The local presenter has no identity layer
  (single local sitting, an already-active sitting is simply resumed).
  The edge adds label + issued code, session tokens, throttling and
  lockout (5 failures / 15 minutes — new numbers, implementer's choice,
  flagged here for review), and one sitting per issued identity.
- **D-4 — Event timestamps are UTC.** The local presenter stamps events
  with local-time ISO strings; edge events carry UTC ISO plus epoch ms
  (the pull conversion writes them through unchanged). The hash chain
  itself is an edge addition — the local `events.jsonl` is unchained.
- **D-5 — Interruption surface.** Locally, corruption means the release
  files on disk changed; at the edge the bundle is immutable once
  ingested and bundle replacement is refused mid-sitting, so the
  interruption path can realistically trip only on a storage fault.
  The behaviour when tripped (message, conditions for technical
  resume) mirrors the local presenter, minus the day-change condition
  (see D-1).
- **D-6 — Client deltas.** Same rendering and fixed strings; the clock
  displays remaining **active** time; a fixed Pause bar is added; the
  layout is rebuilt mobile-first (the local CSS was desktop-only). The
  "Show item again" draft preservation, clarification banner behaviour
  and calculator are carried over as-is.

### Semantics that could not be mirrored exactly

- The start instructions originally said "The clock keeps running"
  and "You have 90 minutes, including breaks" — frozen fixed strings,
  reproduced verbatim. Under D-1 they were imprecise (the clock
  pauses when the page closes; breaks count only while the break
  page is open and checking in). Jordan ruled the corrected wording
  on 2026-12-02, and the edge START_INSTRUCTIONS now reads "You have
  90 minutes of active time." … "The timer runs only while you are
  working; you may pause and resume, and paused time does not
  count." — every other sentence verbatim. The frozen local
  presenter's strings are unchanged.
- Wall-clock administration facts the local presenter produces for
  free — total elapsed sitting time as the deadline's measure — exist
  at the edge only as record fields (`total_wall_ms`, gap events),
  not as enforcement.
