# Edge hosting — Jordan's rulings, 2026-12-02 ~18:29–18:34 CST

## Architecture (Jordan, correcting the coordinator's tunnel proposal)

Sitters must NOT have a direct tunnel to the local machine. The path is:

    sitter → Cloudflare interface / worker / page → local machine

- The public face (pages, sign-in, sitting runtime, run-record storage) lives
  on Cloudflare at intelligence.wardenlog.org.
- The local machine is never publicly reachable. It initiates both transfers:
  pushes the signed release bundle up before a sitting, pulls the finished
  run record down after.
- The run record carries a SHA-256 hash chain over its events; local scoring
  verifies the chain and refuses a record that does not verify (fail-closed,
  same rule as the local presenter).
- Scoring, the report, the sealed prediction, and custody stay local and
  unchanged: src/ and release/v6 remain byte-identical.

## Sign-in (Jordan)

- Email + 8-digit code, no confirmation step (the pair is the account; the
  email is a label, not a verified identity).
- Codes are ISSUED per sitter (Jordan's widget ruling, 18:34 CST) — generated,
  handed to the sitter, stored only as a hash. Not self-chosen.
- Attempts throttled, lockout after repeated misses.
- Re-login resumes the same sitting; the 90:00 deadline stays anchored to the
  first start and never resets.

## Process consequences

- The edge sitting layer is new code in the presenter layer → delta review
  before any real sitting (the third reviewer presenter seat; the independent reviewer copied on the
  record-transfer custody). Scoring needs no re-review (untouched).
- Deployment needs write access to the wardenlog.org zone (Worker + DNS).
  The Cloudflare connector on hand is read-only analytics for
  reader.wardenlog.org; zone write access is a deployment-time gate, route
  TBD (the coordinator's own Cloudflare account if it holds the zone, else Jordan's).

## Amendment — pause + mobile (Jordan, 2026-12-02 18:35 CST)

- **Time model clarified (Jordan, 18:38 CST):** Jordan's own sitting will be
  continuous. The active-time model exists because the people he knows who
  could pilot cannot commit 90 continuous minutes — the alternatives were
  active time or a shorter test; active time is the route (the frozen
  45-item battery is unchanged). His sitting's record will show continuous
  administration; pilot records will show their pause profiles.

- **Pause:** a sitter can pause the test AND the timer via a Pause button
  (returns them to the login interface) or by closing the window. Resume is
  by logging in again with the issued code, returning to the exact item
  state. Consequence, recorded plainly: the 90:00 deadline becomes
  accumulated ACTIVE time, not wall-clock — a deliberate departure from the
  frozen local presenter's clock model, made on Jordan's ruling. Every
  pause/resume is an event in the hash-chained log; the run record shows
  count, gaps, total wall time vs total active time, and the report's
  administration log carries the pause profile. No expiry on a paused
  sitting unless Jordan sets one.
- **Mobile:** the full sitting must be completable on a mobile browser —
  responsive to ~360px, tap targets, no hover dependence, phone-keyboard
  friendly inputs, Pause always reachable. Harness verifies at a small
  viewport; the pilot is the real-device check.

## Deployment — DONE 2026-12-02 ~19:10 CST (via Jordan's PC, his ruling)

- Route: Jordan ruled "deploy via my PC" instead of creating an API token.
  The stored analytics credential is read-only (recon VERIFIED), but the PC
  already held a wrangler OAuth login for the account4travian account
  (Node v24.18.0 present; config at %APPDATA%\xdg.config\.wrangler).
  No credential passed through chat or the coordinator's hands.
- Steps run over silent SSH (no desktop interaction): edge/worker zipped
  (16 KB) → PC Documents\CapabilityTest\edge-deploy → wrangler.toml pinned
  account_id YOUR_CLOUDFLARE_ACCOUNT_ID + custom-domain route →
  `wrangler deploy` SUCCESS (Worker captest-edge, version
  a6d01601-4b2d-42d7-b492-c7319ff72651; DO binding CAPTEST live;
  intelligence.wardenlog.org custom domain attached).
- MACHINE_TOKEN: generated locally, stored 600-perm at
  ~/.config/captest-edge/machine-token; set on the Worker via
  `wrangler secret bulk` from a one-entry file that was deleted from the
  PC immediately after. The zip was also removed from the PC.
- Live verification (from the VM): GET https://intelligence.wardenlog.org/
  → HTTP 200 login page; bundle push of release v6 via the local tool →
  ok, manifest_hash d960fa0f… (matches v6 exactly; Worker verified all
  bundle hashes on ingest); POST /api/login with a wrong code →
  401 invalid_code.
- The secure-entry card for a deploy token (sent 18:47 CST) is MOOT —
  superseded by the PC route; Jordan never needed to create the token.

## Build

Edge implementation commissioned 2026-12-02 (local build + tests only, no
deployment): the `edge/` tree in this repository.
