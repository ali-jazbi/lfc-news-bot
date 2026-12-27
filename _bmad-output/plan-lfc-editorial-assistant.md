---
title: 'LiverpooliRani editorial assistant'
type: 'feature'
ticket: ''
created: '2026-12-27'
status: 'built'
baseline_revision: 'ba2549dd73fab510ce4ff4ee285dfa5667f80b59'
route: 'full'
route_source: 'auto'
risk: 'high'
review: 'quick'
review_source: 'pinned'
lenses_ran: ['quick']
review_loop_iteration: 0
context: ['docs/RELEASE_POLICY.md','docs/DESIGN_SYSTEM.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem** — Admins assemble updates, match coverage and visuals manually, and cumulative health counters obscure current failures.

**Approach** — Extend Telegram admin previews with items 1–7 and 10–11, all eight graphic templates, Stories and opt-in matchday coverage. Keep one independent plan as requested.

## Boundaries & Constraints

**Always** — Require admin identity and admin chat, active source policy, explicit approval for each channel action, safe handling of expired and duplicated actions and isolation of drafts. Respect dry-run, command-only and update pause. Use Tehran dates, Persian copy, existing fonts, channel logos and code rendering. Ground factual content in saved reports or admin-supplied verified data. Show uncertainty and attribution.

**Never** — Schedule publication, reserve stories, auto-publish new drafts, change Twitter collection or default translation behavior, generate photos, invent scores or leak credentials. No production sends or deployment during development.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|---|---|---|---|
| Updates | Earlier published story and newer evidence | Show delta, link and optional reply | No channel parent or ambiguous topic disables reply |
| Sources | Reposts or opposite assertions | Attribute originals, compare evidence side by side | Unknown credibility stays unknown |
| Draft | Wrong chat, stale version, missing data or double tap | Keep original intact | Explain refusal, never resend silently |
| Archive | Off-topic, unavailable or trimmed rows | Omit unsupported claims | Explicit empty state |
| Match | Unverified XI, conflicting score, missing stat | Ask for confirmed data | Never imply official status |
| Translation | Deferral, probe or partial retry | Exclude from failure streak | Scrub errors |

</frozen-after-approval>

## Code Map

- `main.py` handle_message, handle_callback, _apply_reply_edit, send_to_channel and _send_final_post. approve produces clean drafts. Only successful channel sends supply reply IDs.
- `db.py` digest_rows, source metadata and feedback. `discovery.same_story` groups duplicates. Use `digest_topics` for candidates, preserve existing grouping. `telegram_api.py` needs album reply propagation.
- `news_cards.py`, `news_digest.py`, `card_copy.source` provide typography, saved text and Telegram photos. `translate.py` provides router, parsing and QC. `health.alert` notifies admins.

## Tasks & Acceptance

**Execution**
- [x] `db.py`, `main.py`, `telegram_api.py`, `formatter.py` — add bounded draft storage, authorized callbacks, consistent channel guards, publication receipts and reply handling for media and text.
- [x] `cover_editor.py`, `news_cards.py`, `news_digest.py` — enable editing and true 1080×1920 alongside 1080×1350.
- [x] `editorial_reports.py` — detect related developments, manage reporter ratings independently from polling, compare claims and count distinct original confirmations.
- [x] `editorial_copy.py` — implement retrieval, selectable press sections, five rewrite styles and opt-in suggestions learned from distinct corrections.
- [x] `sports_cards.py`, `matchday.py` — render templates from sourced data, manage match phases and prioritize relevant updates while active.
- [x] `diagnostics.py`, `main.py` — bounded live probe and consecutive failure notification separate from provider cooldowns.
- [x] `tests/test_editorial*.py`, `tests/test_matchday*.py`, `tests/test_diagnostics.py` — cover matrix plus successful flows with fake Telegram, providers and temporary SQLite. Update help and `docs/EDITORIAL.md`.

**Acceptance Criteria**
- Given a cover, when changing title, subtitle, uploaded photo, font, theme or ratio, then the new preview retains other edits and can publish with the news. Single and digest Stories preserve legibility and the photo top.
- Given transfer reports, when admins adjust tiers, then original counts, stage, contradictions and progression inform the preview independently of Hermes.
- Given saved news, when using /press or Persian archive requests, then selected sections or topic, author, time and unpublished filters yield deduplicated drafts with real source links.
- Given a story, when choosing urgent, formal, fan, analytical or Instagram writing, then a reviewable draft preserves facts. Given repeated human corrections, when admins approve a suggestion, then subsequent editorial drafts can reuse it.
- Given verified data, when selecting a template, then quote, fixture with badges and local time, pitch XI, scorers with minutes, player comparison, injuries, official transfer and next five fixtures render with both fonts and themes.
- Given /matchday, when the match progresses, then admins get poster, predicted XI, verified lineup around T−60, prioritized goals, changes and key events, halftime stats, final result and post-match reactions for review.
- Given /diagnose, when the active process probes translation, then provider, response, Persian validation, QC and latency are visible. Given five consecutive failed news translations, when failures continue, then alert once until recovery.

## Implementation Notes

Implemented all execution groups. Verified original image callbacks, isolated previews, real file ID propagation, optional model copy, interview filtering, sourced admin match data and graphics. Matrix coverage in test_editorial (including stale/missing parents, direct replies, reposts, invalidated drafts, missing and irrelevant sources), test_matchday (XI, missing stats, conflicting scores) and test_diagnostics (waiting, probe, partial). 48 focused and 661 full tests green. Inspected Persian renderings in both fonts at both aspect ratios.

## Plan Change Log

Review patches retained the existing scope. Verified 74 focused and 687 full-suite tests after all 15 corrections. Public video publication uses the receipt-bearing Bot API. Admin preview downloads retain the existing UserBot. No live publication or paid model verification.

## Review Triage Log

Quick pass. 10 high, 5 medium, 0 low, 0 false, 0 maybe-false. All patch existing private checks or reuse standard paths, without new commands, public interface or schema.

1. Medium, patch. Queue details get an s2c button on a different message. Use a caption stamp to establish freshness.
2. High, patch. Both edit and retry persist before Telegram refresh. Verify a stamp on every approval and preserve old state if the edit fails.
3. High, patch. UserBot returns a bool even after partial delivery. Use the receipt-bearing Bot API path for public posts.
4. High, patch. Three multipart paths return None on 5xx. Propagate the existing uncertain-delivery exception.
5. High, patch. A definite rejection leaves a claim. Release only proven negative responses before first delivery.
6. High, patch. Aggregate source payloads are fingerprinted after composition. Stamp the input objects in selection order.
7. High, patch. Numeric sets lose score order. Require ordered numbers, units and grounded names, fall back when uncertain.
8. High, patch. A shared club token is weak evidence. Exclude generic terms and compare full amounts and currencies.
9. Medium, patch. Collector supplies secondary handles and display labels. Preserve both without inflating confirmations.
10. Medium, patch. Provider deferrals with error attempts are counted. Skip all deferrals.
11. Medium, patch. Machine-only configuration is supported in translate but absent in diagnose. Reuse machine validation.
12. High, patch. Before-kickoff events and first-goal jumps are accepted. Check time and zero baseline.
13. High, patch. Match drafts lack identity. Bind to active fixture and phase, reject stale approvals.
14. Medium, patch. Reactions start at kickoff. Filter at recorded final whistle.
15. High, patch. An isolated stat line is silently omitted. Respect literal subtitle edits or explain invalid text.

## Verification

- `python -m pytest -q tests/test_editorial*.py tests/test_matchday*.py tests/test_diagnostics.py` (expand file names on Windows) and `python -m pytest -q tests` pass offline.
- Inspect rendered Persian samples and verify no real Telegram or paid provider calls in tests.
