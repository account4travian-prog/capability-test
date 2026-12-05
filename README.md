# Capability Test

A capability and intelligence test built to measure one person honestly:
45 items across 9 domains, scored 1.0–10.0 per domain with an overall
composite, designed to be taken unassisted in about 90 minutes.

The test exists because the owner did not trust the flattering estimates
that chatbots hand out. Every large language model he asked rated him
around 8.5 out of 9, and there was no way to tell whether that meant
anything. So instead of arguing with the estimates, he commissioned an
instrument: original items, a scoring model fixed before any sitting,
outside reviewers at every gate, and a sealed prediction of his profile
locked before he sat the test — so the result, whatever it is, cannot
have been graded kindly after the fact.

**Live site:** https://intelligence.wardenlog.org

## The test

- **45 items, 9 domains, 5 items per domain.** Items in each domain span
  a difficulty ladder, so a short test still discriminates across a wide
  band.
- **Judged-probability scoring.** Most items are not scored right/wrong
  against a key. Independent judges filed probability tables for each
  item in advance; a response earns credit in proportion to how probable
  the filed tables say it is, and the per-domain score is read off the
  resulting curve. Scores are reported to one decimal, always fenced by
  a descriptor band, the raw ticks (T/10), and a 95% judged-model
  placement interval — the decimal is a reporting scale, not a claim of
  0.1 measurement accuracy.
- **Confidence ratings.** After each domain, the sitter rates their
  confidence per item. Calibration is part of what is measured.
- **90 minutes of active time.** The clock runs only while the sitter is
  working. A Pause button (or closing the window) pauses both the test
  and the timer; signing back in resumes at the exact item state. A
  sitting can be completed in bursts across days; paused time never
  counts.
- **The form names a practice target, with its limit printed on it:**
  "This form can nominate practice targets but cannot resolve a unique
  weakest domain." That sentence is computed from the form's attainable
  scores and is shown to the sitter up front, not buried in a report.

## What is deliberately NOT in this repository

- **The live item bank.** The 45 items (and the reserve/probe items) are
  not published. Anyone who has read the questions has a spent test.
- **Scoring keys and rubrics.** The judge tables, accepted answers, and
  rubric material stay local. Only the scoring *machinery* is here.
- **All sitting data.** No responses, run records, real sitters'
  labels, or issued codes. (Two project-owned dummy labels from the
  build phase appear in the watcher's exclusion list and fixtures.)
- **The sealed prediction.** A prediction of the first target's
  nine-domain profile was made by an independent reviewer and is held
  by that reviewer as a dated SHA-256 receipt, outside this repository.
  It is revealed only after the sitting's scoring locks.

What IS here is the complete system around the items: the design and
the owner's rulings, the local presenter and scoring engine, the full
Cloudflare edge hosting layer, the test harness, and a synthetic
fixture release (45 dummy items that measure nothing) so the machinery
can be run end to end without touching the real bank.

## Architecture

- **Edge (Cloudflare).** Sitters reach only a Cloudflare Worker at
  intelligence.wardenlog.org: sign-in (a self-chosen label + an issued
  8-digit code, stored only as a salted hash), the sitting runtime, and
  run-record storage in a single Durable Object. The local machine is
  never publicly reachable — no tunnel, no inbound route. It pushes the
  signed release bundle up before sittings and pulls finished run
  records down after.
- **Hash-chained records.** Every sitting event is appended to a
  SHA-256 hash chain. Local scoring verifies the chain and refuses a
  record that does not verify; scoring, the report, the sealed
  prediction, and custody all stay local.
- **Results and queue.** After a sitting closes, the sitter can sign
  back in to see their position in the scoring queue, and their results
  once scoring is published. A result reaches the edge only through a
  machine-credential publish step that re-verifies the record first,
  and carries scores only — no item content, no judge detail.
- **Registration gate.** A watcher counts finished sittings every 15
  minutes; at 5 finished sittings it closes registration (no new codes,
  no new sittings; in-progress sittings and results access are
  unaffected) until the owner reopens it manually after reviewing
  results.

## Running the fixture version

The fixture release (`edge/fixtures/fixture-release/`) contains 45
synthetic items that measure nothing; it exists to exercise the
machinery.

```sh
# Validate the fixture release and the ingest path end to end
# (known issue: 8 of 9 suites pass; the ingest accept/refuse suite
# predates the production manifest-pin rule and fails against it —
# the same paths are covered by edge/tests/harness.mjs, which passes)
python3 edge/fixtures/validate_fixture.py

# Run the edge state machine's full test suite (Node)
node edge/tests/harness.mjs

# Serve the fixture battery locally
python3 -m src.presenter --release edge/fixtures/fixture-release --sittings /tmp/sittings
```

## Layout

- `src/` — local presenter, scoring engine, and report generator
  (Python, standard library only).
- `edge/worker/` — the Cloudflare Worker (sitting runtime, sign-in,
  admin endpoints) and its static client.
- `edge/local/` — the machine-side tools: bundle push, code issuance,
  run-record pull, result publishing, and the sitter watcher.
- `edge/tests/` — the edge test harness and the Python cross-checker.
- `edge/fixtures/` — the synthetic fixture release and its validators.
- `blueprint/form-spec.json` — the battery's structural specification.
- `design/` — the project plan and the owner's rulings.
- `edge/README.md` — the edge layer's own documentation, including the
  delta list against the frozen local presenter.

## License

MIT — see `LICENSE`.
