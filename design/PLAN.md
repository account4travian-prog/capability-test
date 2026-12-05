# Capability & Intelligence Test — Fleet Plan

**Ordered:** 2026-12-01 22:02 CST, Jordan
**Goal:** A solid intelligence-and-capability test for Jordan. Primary target is **capability / overall competence**, with intelligence as a large factor — not IQ for its own sake. Output: a score **1.0–10.0 (decimals)** overall and per domain, with weakest domains identified and tied to improvement.
**Size constraint (Jordan):** NOT hundreds of questions. A few items per domain, with items in each domain spanning differing capability levels (a difficulty ladder), so a short test still discriminates across a wide band.

## Authorizations and ceilings for this project
- **The independent reviewer** and **the second reviewer** (both reached over a private agent channel): verification seats for research/ideas, and checker/adversarial seats for the built test. The independent reviewer's verdicts count only from an as-delivered .md file or the raw message text; every brief to the independent reviewer carries a unique tag and asks for the .md. The second reviewer: channel message first (read-back verified, replies page-walked); email for file exchange.
- **The design consultant:** Jordan explicitly ordered the design consultant's input on test/scoring design for THIS project in the 2026-12-01 order above — a project-scoped authorization. Scope: design of testing and scoring only.
- **The site builder:** Jordan ordered the site builder's help developing the buildout guide, at the project's standing reasoning-effort ceiling, with the model selection verified in the tool before any send. Desktop session rules apply: an active-work check before any input, silent operation, no persistent connection or watcher left behind.
- PC sessions for Phases 3–4 happen only at those phases, not during research.
- **CLI route (Jordan, 2026-12-01 22:05 CST):** a command-line route is also an approved option for the design-consultant / site-builder phases if easier. Known limits, proven in the record, apply unchanged: the CLI may refuse a named model that the desktop tool accepts (so model access must be tested, not assumed — if the CLI refuses the named model, fall back to the desktop route); a non-interactive run over a remote shell blocks on stdin unless the prompt is fed explicitly from a file; success is a named output file with content or non-empty stdout — exit 0 with empty output is UNVERIFIED, never a completed run.
- **The third reviewer — additional auditor (Jordan, 2026-12-01 22:05 CST):** a third reviewer, reached through a browser session under the owner's account, is added as an additional audit seat alongside the independent reviewer and the second reviewer in Phases 2 and 6. The third reviewer is additional, not a replacement: the independent reviewer + the second reviewer remain the named verification/checker seats.

## Phases and gates
- **Phase 0 — Plan (the coordinator).** This file. DONE when filed.
- **Phase 1 — Wide-band research (3 workers, parallel).**
  - W1 Psychometrics: short-form validated assessment, IRT / difficulty laddering, reliability with few items per domain, confidence intervals, validity threats.
  - W2 Domain taxonomy: capability domains for a competent adult (drawing on PIAAC, ICAR, WAIS constructs, O*NET abilities, practical/financial/digital/mechanical competence), recommended domain list, levels within each domain.
  - W3 Scoring: raw → 1–10 decimal mapping anchored to population, composite construction, capability-vs-intelligence weighting, weakest-domain detection, anti-assistance controls, retest effects, false-precision guards.
  - Gate: all three files in `research/`, sourced.
- **Phase 1b — Internal checker + adversarial (the coordinator subagents, separate seats).** Checker verifies research claims against sources; adversarial attacks the emerging design (construct validity, gaming, item leakage, false precision). Gate: findings filed in `research/`, synthesis corrected.
- **Phase 2 — Outside auditor verification (the independent reviewer + the second reviewer + the third reviewer).** Research synthesis + design ideas sent to the independent reviewer and the second reviewer, **per section** (each domain/section gets its own auditor check, per Jordan's order), with the third reviewer (browser method) as an additional audit on the same sections. Gate: verdicts received and filed verbatim in `audits/` (the independent reviewer as-delivered .md; the second reviewer channel read-back; the third reviewer chat capture), dispositions recorded.
- **Phase 3 — the design consultant design input.** Testing + scoring design commission via the CLI route if the named model is actually accessible there (tested first), otherwise the desktop route with idle + model checks first. Gate: design input file captured file-first and filed in `design/`.
- **Phase 4 — the site builder buildout guide.** Commission via the CLI route (same access test) or the desktop route, effort ceiling verified either way. Gate: guide captured file-first, filed in `design/`.
- **Phase 5 — Build (the coordinator legwork, internal team: worker / checker / adversarial).** Item bank (original items only — no copyrighted test items reproduced), per-domain difficulty ladders, scoring engine producing 1.0–10.0 decimals per domain + overall with confidence bands, weakest-domain report. Gate: checker + adversarial passes filed.
- **Phase 6 — Outside checker/adversarial review of the built test (the independent reviewer + the second reviewer + the third reviewer).** Per-section review; the third reviewer (browser) as the additional auditor. Gate: verdicts filed in `audits/`, blocking findings fixed and re-verified.
- **Phase 7 — Delivery.** Test presented to Jordan ready to take, in this chat, with administration rules (unassisted, timed where relevant) stated up front.

## Standing design constraints (from the reconciled profile work, 2026-12-01)
- The Oct 11, 2026 math diagnostic is the only prior performance sample; the new test must not be built to confirm the existing 7.5 / 8.0 estimates — items and scoring are set from the research and outside design input, not from the expected result.
- No number from the prior IQ exchanges is canonized; this test's scores stand or fall on its own design and administration.
- Scores must carry uncertainty: a few items per domain means wide confidence bands, and the report must show them instead of pretending decimal precision is measurement precision. The decimal is a reporting scale, not a claim of 0.1 accuracy.
