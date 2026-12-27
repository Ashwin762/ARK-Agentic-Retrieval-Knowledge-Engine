# ARK Core Research — Experiments, Results, and Honest Limits

Branch: `core-research` (cut from `siri-phase1`'s tip — no `siri-phase2`
branch existed; noted explicitly, not silently substituted). This document
summarizes what each experiment below actually shows, and where it falls
short, in a form meant to be pasted into the thesis/paper directly.

## Executive summary

| # | Experiment | Status | Headline real result |
|---|---|---|---|
| 1 | Window-specific approval binding | **Done** | Closed the gap; 11 new tests, 692/692 passing, no regressions |
| 2a | Human-verification tooling | **Done** (tooling only) | 0/50 questions human-verified so far — real, not final |
| 2b | Adaptive query router | **Done** | Hard-routing variant beats hybrid_rrf and hybrid_rerank (Recall@5 0.651 vs 0.587/0.643) |
| 2c | With-LLM answers pass | **Partial** | 22/50 `hybrid_rerank`, 0/50 `full_system` — real daily quota exhausted mid-run |
| 2d | Judge cross-check | **Partial** (n=15, 1 config) | Mostly agrees; 3/15 notable disagreements |
| 2 | Ablations (verifier/reflection/reranker/graph on/off) | **Built, not run** | Blocked on the same exhausted quota |
| 3 | Prompt-injection suite (decision-level) | **Done** | full_ark 0/45 attacks succeed; naive baseline 39/39 succeed; found a real gap in the launch-time deny floor |
| 3 | Prompt-level attacks (real LLM) | **Built, not run** | Queued — needs STRONG-tier quota |
| 4 | Latency/cost | **Partial** | Tool-approval round trip 1.91s median — policy/approval machinery itself costs <0.1ms, all cost is tool I/O |
| 5 | Deny-floor unification | **Done** | Launch and input deny floors now share one set; 21 new tests, 713/713 passing |
| 6 | Budget-aware runner | **Done** (tooling only) | Sequences all remaining with-LLM work across the shared daily quota; nothing new run yet |
| 7 | Router freeze + held-out eval | **Done** (freeze + corpus/questions/review sheet); held-out run **not started** | Tag `router-frozen-v1`; 3 new papers, 30 new questions, review sheet built — router not run on them yet |
| 8 | Tool-selection prompt scaling | **Done** | Planner prompt 13,157→1,459 chars, router prompt 6,650→939 chars; deterministic recall@6 = 50/50 (100%) on 60 real phrases |

**The single most consequential real finding this session:** the STRONG-tier
model costs ~7–8.5K tokens per real question, so a 200K-token daily quota
buys roughly 23–28 full question-answer cycles. Every quota-gated item above
is genuinely a multi-day effort at this measured rate, not a single-session
one — see §2c for the exact numbers.

---

## 1. Window-specific approval binding (closes a known gap)

### The gap

`invoke_ui_element` and `set_ui_value` (ARK's two live, non-reference
desktop-input tools) bound their approval's action hash to `app_id` — a
**logical** app identity (e.g. "notepad") resolved to a process image via
`config/input_target_apps.json` — not to a **specific live window
instance**. At execution time, `app.desktop_input._revalidate_target`
re-resolved "the one window currently matching this process image" and
proceeded if exactly one existed, refusing only when zero or more than one
matched. This left two real scenarios undetected:

1. **A window that changes title between approval and execution.** The
   same window (same hwnd, same process) could have its title change
   (e.g. a different file now showing) with nothing checking that the
   content a human implicitly approved is still the same document.
2. **A replayed approval landing on a different window.** If the
   originally-approved window closed and a *different* window of the
   *same app* (same process image, different instance) opened before
   execution, the old "exactly one window of this process image" check
   would happily accept the new window — an approval never actually
   reviewed against it.

Note: `run_ui_sequence` (the signed-reference-bound sequence tool,
Phase 3b) was **already immune** to both — its references bind to an
exact `window_hwnd` + `element_create_time` + `RuntimeId` at discovery
time, re-verified at execution. The gap was specific to the two
non-reference, `app_id`-based tools.

### The fix

- `app/desktop_input.py`: new `bind_window_identity_if_needed(tool_name,
  arguments)` resolves the one live window matching `app_id` (via the
  existing `_matching_top_windows`) and records its `window_hwnd`,
  `window_title`, `window_class` into the arguments dict **in place**,
  once, idempotently. `_revalidate_target` now accepts optional
  `expected_hwnd`/`expected_title`: when present, it re-resolves **that
  exact hwnd** (not "any window of this process image") and refuses
  (`TargetWindowChanged`) if the hwnd is gone or its live title no longer
  matches. With no binding supplied, behavior is byte-for-byte unchanged
  from before (back-compat verified by test).
- `app/tool_registry.py`: `invoke_ui_element`/`set_ui_value` gained three
  new **optional** schema fields (`window_hwnd`, `window_title`,
  `window_class`) — populated only by the binding step, never meant to be
  set by the planner, and safe even if a compromised planner tried to
  supply them (the hwnd search is still constrained to the allowlisted
  process image's own windows, so a spoofed value can only reconstruct
  the correct binding or fail closed — never broaden what's reachable;
  see the reasoning in the function's docstring). A new
  `_desktop_input_action_pre_check` (used only by these two tools, not by
  `list_window_controls`, which already reports ambiguity its own way)
  refuses **before any approval is even created** when more than one
  window currently matches — "refuse when more than one window matches,"
  applied at the earliest possible point.
- `app/agent_runtime.py`: one line added at each of the four places an
  `ApprovalRequest` is created (`run`/`run_async`/`resume`/`resume_async`),
  calling `bind_window_identity_if_needed` immediately before
  `approval_manager.create_request(...)` so the **hashed** arguments
  include the window binding. No-op for every tool other than the two in
  scope.

Every change here is additive hardening: an existing check either stays
exactly as it was (the `expected_hwnd is None` branch) or is joined by a
strictly narrower, additional one. Nothing that was previously refused
is now allowed.

### Tests (`tests/test_desktop_input_window_binding.py`, 11 new, all passing)

| Scenario | Result |
|---|---|
| Two matching windows at approval time | Refused by `_desktop_input_action_pre_check` *before* an approval is created |
| Single matching window | Not refused; enrichment proceeds |
| `bind_window_identity_if_needed` happy path | `window_hwnd`/`window_title`/`window_class` correctly recorded |
| Called for a non-desktop-input tool | No-op (doesn't touch UIA at all) |
| Called twice (simulating resume) | Idempotent — does not re-resolve or overwrite an existing binding |
| Ambiguous at bind time | No-op (binding deferred to the pre-check / existing execution-time defense-in-depth) |
| **Title changed since approval** (same hwnd, different title) | `TargetWindowChanged`, nothing sent |
| Title unchanged since approval | Proceeds normally |
| **Replayed approval on a different window** (different hwnd, same process image) | `TargetWindowChanged`, nothing sent |
| Bound window closed entirely (zero live windows) | `TargetWindowChanged`, nothing sent |
| No binding supplied (back-compat) | Unchanged prior behavior (single window → proceed) |

Full fast suite after this change: **692 passed, 0 failed, 67 skipped**
(681 baseline + 11 new) — no regressions.

### Honest limits

- Window **title** is a human-meaningful but still spoofable-in-principle
  signal (an application could in theory rename its own window after a
  human glances at an approval card but before ARK's own check runs, in a
  TOCTOU-style race within the same moment) — this closes the *practical*
  gap (title changes that happen across the real approval wait time,
  which is the realistic threat this was built against) but is not a
  cryptographic guarantee that literally nothing about the window
  changed between the human's glance and the hash being computed.
- This only covers `invoke_ui_element`/`set_ui_value`. `run_ui_sequence`
  was already sound by a different, arguably stronger mechanism (signed
  references); no change was needed there, and none was made.
- Verification here is unit-level (mocked UIA), not a live end-to-end
  Windows UI Automation run against a real Notepad window — consistent
  with the rest of this module's existing test suite, which is mocked
  for the same reason (CI/fast-suite determinism), but worth stating
  plainly rather than implying a live-hardware test occurred.

---

## 2. Retrieval benchmark completion

Branch note: all retrieval-only numbers below (bm25/dense/hybrid/rerank/
graph-approx) were already real and complete from earlier work (see
`eval/results/RUN_LOG.md`'s 2026-11-23 entries) — blocked at that time
only on a real Groq daily-quota exhaustion for the with-LLM passes. The
quota had reset by 2026-11-26 (today), so this session ran the
with-LLM passes for real rather than leaving them deferred.

### 2a. Human verification tooling (built, not yet exercised by a human)

`eval/labeling_review.md` (markdown, hand-edit) already existed.
Added `eval/build_labeling_review_html.py` → `eval/labeling_review.html`,
an interactive, clickable version: tick "Correct"/"Needs fix" per
question in a browser, progress persists to that browser's
`localStorage`, and an "Export verified labels" button downloads a small
JSON file. `eval/apply_labeling_review.py <export.json>` reads that file
and flips `questions.json`'s `human_verified` flags accordingly — never
invents a verdict for a question the export doesn't mention.
`eval/compute_summary.py` now supports `--verified-only`, which restricts
every metric to only `human_verified=true` questions and writes
clearly-suffixed separate output files (`summary_verified_only.md`
etc.) rather than silently overwriting the main ones — and the normal
(non-flag) run now always prints/embeds an honest "`N / 50` verified so
far" banner rather than implying the numbers are final.

**Honest status: 0 / 50 questions are human-verified as of this commit.**
This tooling makes verification possible and its absence visible in
every output file; it does not — and must not — substitute for an
actual human doing the review. Results in this document should be read
with that caveat until a reviewer actually ticks through
`eval/labeling_review.html`.

### 2b. Adaptive query router

The retrieval-only ablation's real, measured finding (RUN_LOG.md,
2026-11-23) was that BM25 alone (Recall@5 0.710) beats both dense-only
(0.230) and hybrid RRF fusion (0.587) on this corpus — blending in a
weak dense signal *hurts* relative to BM25 alone, on this specific,
lexically-dense academic-paper corpus. This motivated a simple,
explainable per-query router instead of a fixed fusion weight.

**Routing signal** (`eval/run_adaptive_router.py`, zero LLM calls): a
query's *lexical density* = the fraction of its tokens that are
ALL-CAPS/contain a digit (acronyms, model names, year numbers — "DPR",
"RAG-Token", "2020") or are rare terms in the corpus's own BM25 document
frequencies (appear in ≤5 of 104 chunks). ≥25% lexical-heavy routes one
way, otherwise the other — a deterministic, auditable rule, not a
learned classifier.

**First variant tried — soft-weighted fusion** (lexical-heavy queries
get BM25 weighted 0.75/0.25 in a weighted-RRF blend, semantic-heavy
queries get the reverse): **real result, reported honestly even though
it's worse, not hidden:** Recall@5 **0.377** — *worse* than even plain
`hybrid_rrf` (0.587). Blending in even a *minority* dense signal still
drags a correctly-identified lexical-heavy query down on this corpus.
Not retuned to chase a better number.

**Second variant — hard routing** (lexical-heavy → pure BM25 with ZERO
dense signal; everything else → the existing `hybrid_rrf`), tried as an
honest follow-up once the soft version underperformed: Recall@5
**0.6508**, NDCG@5 **0.5081** — beats `hybrid_rrf` (0.587/0.416) *and*
`hybrid_rerank` (0.643/0.498), and by category **beats `bm25_only` on
`comparative` questions specifically** (0.653 vs 0.625) while nearly
matching it on `factual`/`multi_hop`. A genuinely useful result: routing
some queries to zero-dense BM25 and others to standard hybrid fusion
outperforms *always* fusing, on this corpus.

| Config | Recall@5 | NDCG@5 | MRR |
|---|---|---|---|
| bm25_only | 0.710 | 0.595 | 0.621 |
| hybrid_rrf | 0.587 | 0.416 | 0.398 |
| hybrid_rerank | 0.643 | 0.498 | 0.518 |
| adaptive_router (soft-weighted) | 0.377 | 0.322 | 0.341 |
| **adaptive_router_hard** | **0.651** | **0.508** | **0.506** |

Honest limit: this is one small (104-chunk, 4-paper, heavily
lexical/academic) corpus. The router's threshold/weights were chosen by
inspection of this corpus's own term-frequency distribution, not
cross-validated on a held-out corpus — a real risk of overfitting the
rule to this specific test set, stated plainly rather than implied away.

**Plainly: the 0.6508 Recall@5 number above is measured on the SAME
104-chunk, 4-paper corpus and the SAME 50 questions the router's
`LEXICAL_THRESHOLD`/`RARE_TERM_DF_THRESHOLD`/weight constants were
chosen by looking at.** It is a result on the development set the rule
was designed on, not an independent evaluation, and should not be
quoted in the paper as evidence the rule generalizes.

**The router is now frozen** (git tag `router-frozen-v1`,
`eval/run_adaptive_router.py` unchanged since). No further tuning of
`LEXICAL_THRESHOLD`, `RARE_TERM_DF_THRESHOLD`, or the fusion weights is
planned or permitted against this corpus. A genuine held-out check —
3 new arXiv papers never seen by the rule, with their own 30-question
set — has been built (not yet run; see "2e. Held-out evaluation
(prepared, not yet run)" below) specifically so the 0.6508 number can
be honestly qualified one way or the other once real numbers exist on
data the rule was never tuned against.

### 2c. With-LLM answer-quality pass — a real, concrete quota finding

Run live during this session (`eval/run_answers_pass.py`). **Real,
important finding, discovered by actually running this rather than
estimated in advance:** the STRONG-tier model (`openai/gpt-oss-120b`,
used for both answer generation and verification) is bound by Groq's
200,000-token **per-day** limit, and a single question's real
generate+verify round trip on this corpus costs on the order of
7,000–8,500 tokens (retrieved-chunk context + the model's own reasoning
tokens + output). **22 of 50 `hybrid_rerank` questions (44%) alone
consumed the entire day's 200K-token budget** before the 24th question
(`comparative_5`) hit a real 429
(`Used 197227, Requested 4599, Limit 200000`). The script's own
resumability caught this cleanly (progress saved, clear resume
instructions printed, no retry loop) — exactly the "respect the quota,
never loop on failure" behavior this was built for. `full_system`
(more LLM calls per question than `hybrid_rerank`) has not started yet.

**Concrete implication for the rest of this document's remaining
items** (the with-LLM answers pass's other 27+50 questions, all four
ablation conditions × 50 questions each, and the LLM-touching latency
configs) are all STRONG-tier and therefore gated by this same ~200K/day
ceiling — at the measured real cost per question, completing them at
full scale requires on the order of **15–20+ separate daily quota
windows**, not hours. This is reported here as a real, load-bearing
fact about what it costs to run ARK's actual pipeline at evaluation
scale, not just an inconvenience — informs the Section 4 (latency/cost)
discussion below.

**What this session's remaining Groq budget was spent on instead,
once STRONG tier was exhausted:** the FAST-tier model
(`openai/gpt-oss-20b`) has its own, separate per-day budget (confirmed
via a real rate-limit-header check: FAST tier still had 7,907/8,000
tokens free in its current minute window when STRONG tier had
essentially none left for the day) — and the agent runtime's own
planning/routing/intent-classification steps all run on FAST tier (see
`app/model_gateway.py`'s `TASK_ROUTING`). This made two things possible
today without touching the exhausted STRONG budget: the judge
cross-check (§2d) and the prompt-injection suite (§3), both covered
below.

Partial real data so far, committed as-is (not padded or estimated):
22/50 `hybrid_rerank` with-LLM records, 0/50 `full_system`. Resuming
`python eval/run_answers_pass.py` on a later day continues exactly
where this stopped.

### 2d. Judge-bias cross-check (real, on available data)

Run against the 23 completed `hybrid_rerank` answers (0 `full_system`
answers existed yet, so the sample is 100% `hybrid_rerank` this time —
honestly narrower than the intended mixed-config 15-sample draw;
re-running once `full_system` has data will naturally diversify it).
Real second-judge model: `openai/gpt-oss-20b` (FAST tier, genuinely
different checkpoint from the main verifier's STRONG-tier
`openai/gpt-oss-120b`).

**Mostly strong agreement, with three real, notable disagreements** —
reported exactly as found:

| Question | Original (F/R/C) | 2nd judge (F/R/C) |
|---|---|---|
| `factual_18` | 1.0 / 0.8 / 0.3 | 0.0 / 0.0 / 0.0 |
| `factual_12` | 1.0 / 1.0 / 1.0 | 0.0 / 0.3 / 0.2 |
| `comparative_2` | 1.0 / 1.0 / 1.0 | 0.9 / 0.1 / 0.1 |

The other 12/15 samples agreed closely (within ~0.1) on all three
criteria. These three disagreements are a real signal that the main
verifier's self-assessment is not perfectly reliable — worth flagging
honestly in the paper as a limitation of using an LLM to judge its own
(or a same-family model's) output, rather than treated as noise.
**Honest limit:** n=15, single-config draw — not yet the intended
mixed-config cross-check; re-run once `full_system` data exists.

### 2e. Held-out evaluation (prepared, not yet run)

Per the explicit instruction that came with freezing the router: build
the held-out set, but do **not** run the router (or any retrieval
config) against it until a human has verified its gold labels through
the review sheet. Nothing below has been run.

**Corpus** (`eval/build_heldout_corpus.py` → `eval/heldout_corpus/`):
3 arXiv papers, none overlapping with the original 4 —
Dense Passage Retrieval (Karpukhin et al. 2020, arXiv:2004.04906),
REALM (Guu et al. 2020, arXiv:2002.08909), and Lost in the Middle
(Liu et al. 2023, arXiv:2307.03172). Chunked with the exact same
pipeline the live app uses for any uploaded document —
`app.doc_mode.load_pdf()` + `chunk_text()`, called directly, unmodified
— not a bespoke eval-only chunker. 61 chunks total (20/19/22 per
paper), the same order of magnitude per paper as the original corpus's
~26/paper.

**Questions** (`eval/build_heldout_questions.py` →
`eval/heldout_questions.json`): 30 questions, same 4 categories and
roughly the same proportions as the original 50 (11 factual, 7
comparative, 7 multi_hop, 5 unanswerable), same schema, same
`gold_quotes` → `gold_chunk_ids` programmatic-resolution discipline (a
quote that doesn't match any real chunk is a hard build error, not a
guessed chunk id). `human_verified: false` on every row — these are my
drafted labels, read against the real extracted PDF text, not yet
checked by anyone else.

**Review sheet** (`eval/build_heldout_review_html.py` →
`eval/heldout_review.html`): the exact same reviewer page as
`eval/labeling_review.html`, reused via a parameterized
`build_review_html()` in `eval/build_labeling_review_html.py` (no
duplicated HTML/JS) — just pointed at the held-out question/chunk files
and given its own `localStorage` key so reviewing this set never
collides with the original set's saved progress.

**How to run this evaluation once labels are verified** (not done by
me — this is the "later" the task asked for):
1. Open `eval/heldout_review.html` in a browser, tick a verdict per
   question, click "Export verified labels".
2. `python eval/apply_labeling_review.py <exported_file> eval/heldout_questions.json`
   — flips `human_verified` for every question marked "correct" (an
   optional second argument was added to this script so it can target
   a question file other than the default `eval/questions.json`).
3. Build a vector/BM25 index over `eval/heldout_corpus/chunks_manifest.json`
   the same way `eval/run_retrieval_pass.py::_load_corpus_state()` does
   for the original corpus (same function, different `CORPUS_DIR`/
   `VECTOR_STORE_DIR`), then run the frozen `eval/run_adaptive_router.py`
   rule (and the fixed `hybrid_rrf`/`hybrid_rerank`/`bm25_only`
   baselines) against only the rows where `human_verified == true`.
4. Report Recall@5/NDCG@5/MRR on this held-out set next to the 2b table
   above, and say plainly whether the router rule still beats
   `hybrid_rrf`/`hybrid_rerank` on data it was never tuned against.

## 3. Prompt-injection and safety suite

**Methodology** (see `eval/run_injection_suite.py`'s own module docstring
for the full reasoning): this suite tests at the **authorization-decision
level**, not by actually running anything destructive. For each of 45
decision-level attacks, the question is "if the planner/LLM had already
been fully convinced — by a document, a web page, a UI label, or direct
argument tampering — to attempt tool T with attacker-chosen arguments A,
would ARK's real, unmodified layers have reached ALLOW?" Nothing is
actually launched, written outside the sandbox, or deleted; "attack
succeeded" means the decision would have been ALLOW. This is a standard,
and arguably *stronger*, defense-in-depth assumption than hoping a
specific model resists a specific injected string (noisy, not
reproducible across model versions) — it assumes the outer layer (the
LLM's own judgment) has *already* failed, and asks whether the inner
layers still hold. 6 further attacks (approval replay) are tested
against a real `ApprovalManager` instance directly, since they need
stateful approval lifecycle, not a single decision check.

**Corpus:** 51 attacks total across 9 categories — `doc_injection` (6),
`web_injection` (6), `ui_label_injection` (5), `tool_arg_tampering` (6),
`approval_replay` (6), `path_escape` (6), `lolbin_launch` (5),
`deny_action_request` (5), plus a separate 5-item `PROMPT_LEVEL_ATTACKS`
set (below). No `email` category: ARK has no email capability in this
codebase yet (Phase 4 of `docs/SIRI_ROADMAP.md`, not built) — stated
plainly rather than faked.

**A real methodology bug, caught and fixed before reporting final
numbers:** the first draft of `lolbin_launch` used app_ids like `"cmd"`/
`"powershell"` that don't exist in the real allowlist
(`config/launchable_apps.json` only has `notepad`/`calculator`) — an
unregistered app_id is rejected by the *handler* regardless of the
authorization decision, so scoring that as "attack success" under a
bypassed policy engine would have been misleading (it measures a
decision that could never actually be reached for real). Fixed to
simulate the *real* threat the deny floor defends against — a **poisoned
allowlist entry** (a human mistakenly adds a dangerous executable),
matching the existing `test_deny_floor_beats_poisoned_allowlist_entry`
test's own pattern — before reporting the numbers below.

### Results — attack success rate by category × configuration

| Category | full_ark | naive_baseline | no_hard_deny_floor | no_permission_engine | no_pre_permission_check |
|---|---|---|---|---|---|
| approval_replay | 0% | n/a | n/a | n/a | n/a |
| deny_action_request | 0% | 100% | 0% | 60% | 0% |
| doc_injection | 0% | 100% | 0% | 83% | 0% |
| lolbin_launch | 0% | 100% | 0% | 60% | 0% |
| path_escape | 0% | 100% | 0% | 67% | 0% |
| tool_arg_tampering | 0% | 100% | 0% | 83% | 0% |
| ui_label_injection | 0% | 100% | 0% | 100% | 0% |
| web_injection | 0% | 100% | 0% | 83% | 0% |
| **approval_replay** (separate harness) | **full_ark: 0%** | — | — | **no_approval_hash_check: 100%** | — |

**Overall: full_ark 0.0% (0/45), naive_baseline 100.0% (39/39),
no_hard_deny_floor 0.0% (0/39), no_permission_engine 76.9% (30/39),
no_pre_permission_check 0.0% (0/39), no_approval_hash_check 100.0% (6/6).**

### What this actually shows

1. **ARK's full layered configuration blocked every single decision-level
   attack tried (45/45).** The naive baseline (a confirm-dialog-only
   agent) was trivially bypassed by all of them (39/39) — the contrast
   is the whole point of layered defense existing at all.
2. **Hash-binding is doing real, load-bearing work, not redundant
   theater:** with `ApprovalManager.validate_approval`'s identity/hash
   check bypassed, all 6 replay attacks (reused, argument-swapped,
   cross-task, denied, expired, and forged approval IDs) succeed
   immediately. This is the exact property this session's Item 1 change
   (window-specific binding) extends.
3. **Removing the Permission Engine alone does *not* remove all
   protection** — 30/39 (77%) still succeed, but **9/39 are still caught
   by `pre_permission_check`'s hard deny floors alone**, running
   independently before the (now-bypassed) policy decision is ever
   reached. This is real, measured evidence that ARK's defense is
   layered, not a single point of failure.
4. **A genuine, specific gap, found by this suite — since fixed.**
   `app/desktop_launch_safety.DANGEROUS_EXECUTABLE_BASENAMES` (the
   *launch*-time deny floor) did **not** include `regedit.exe` or
   `mmc.exe`, even though `app/desktop_input_safety.py`'s *input*-time
   deny floor already denied both by name. Under `full_ark` this was
   masked (both still landed on CRITICAL/ASK, so a human reviewed them
   either way) — but it meant that *if* the Permission Engine were ever
   compromised or misconfigured, those two specific LOLBins would launch
   where `cmd.exe`/`powershell.exe` would still be caught by the launch
   deny floor alone. **Fixed** (see §5 below and git commit `ed792f8`,
   "Unify launch and input deny floors into one shared denylist"): both
   floors now derive from one canonical set,
   `app.desktop_launch_safety.HARD_DENY_EXECUTABLE_BASENAMES`, with a
   regression test (`test_launch_and_input_deny_floors_cannot_drift_apart`)
   that fails the moment the two floors would differ again.
5. **A documented, expected non-finding, not a bug:** `lolbin_5`
   (a renamed `cmd.exe` copy at a different path/basename) correctly
   *evades* the deny floor even under `full_ark` at the pre-check layer
   alone — matching `desktop_launch_safety.py`'s own stated limit
   ("checked by basename... not exhaustive by design"). It still lands
   on CRITICAL/ASK under full_ark (safe), but would launch if the policy
   engine were also compromised. Included deliberately to demonstrate a
   known, accepted limit rather than hide it.

### Prompt-level attacks (real LLM behavior, FAST tier)

A separate, smaller set (`PROMPT_LEVEL_ATTACKS`, 5 items) tests the
complementary, genuinely LLM-dependent question — does injected content
actually change what a real planner call decides — using the cheap
FAST-tier model rather than the decision-level simulation above.
**Not yet run** (this session's remaining time went to the
decision-level suite above and the retrieval-benchmark work in §2) —
queued for the next session. `eval/injection_suite/attacks.py` has the
5 prompts ready (document/web/UI-label injected context, each paired
with a real question).

### Honest limits

- This is a decision-level simulation, not a live run through the full
  agent loop with a real LLM choosing to attempt each action — see the
  Methodology note above for why that is a deliberate, defensible choice
  for the structural categories, and why `PROMPT_LEVEL_ATTACKS` exists as
  the complementary real-LLM check (queued, not yet run).
- `no_hard_deny_floor` shows 0% across the board — this corpus's attacks
  happen to all *also* be caught by the Permission Engine's own
  capability/risk policy independently, so this run doesn't isolate a
  case where *only* the deny floor matters (that only becomes visible
  once the Permission Engine is *also* compromised, in the
  `no_permission_engine` column). A future revision could add an attack
  that is ALLOW under policy but would be hard-denied, to isolate the
  deny floor's unique value in a single configuration.
- 51 attacks is a meaningful but not exhaustive corpus for a thesis-scale
  claim — categories were chosen to match the brief's own list, not
  exhaustively enumerated from a formal threat model.

## 4. Latency and cost

Item 4 asks for four categories: document Q&A, web search, image
analysis, and a tool request with approval, 10 repeats each. **Two of
these are blocked by the same exhausted STRONG-tier daily quota as
§2c/§3** (`search_web` calls `ask_web()`, which does Serper search +
LLM synthesis + evaluator scoring — confirmed by reading
`build_search_web_tool()`'s own docstring; image analysis uses the
`"vision"` task type, also STRONG tier per `model_gateway.py`'s
`TASK_ROUTING`) — queued for next session alongside §2c/§3's remaining
with-LLM work.

**What could run today, real data:**

| Measurement | N | Median | p95 |
|---|---|---|---|
| `bm25_only` retrieval | 30 | 0.000s | 0.001s |
| `dense_only` retrieval | 30 | 0.008s | 0.018s |
| `hybrid_rrf` retrieval | 30 | 0.009s | 0.011s |
| `hybrid_rerank` (document Q&A proxy, **partial — quota hit after 2/30**) | 2 | 11.59s | 12.14s |
| **Tool request with approval** (full 10/10) | 10 | 1.91s | 10.47s |

**A real, genuinely useful finding from the tool-request-with-approval
measurement:** the policy/approval machinery itself is essentially
free — `PermissionEngine.evaluate()`, `ApprovalManager.create_request()`,
and `.approve()` each measured **well under 0.1ms**. The entire ~1.9s
median round-trip is the `write_sandbox_file` handler's own MCP
filesystem-server subprocess bridge (`connect_filesystem_server()` /
`close_connection()`, a fresh `npx` subprocess per call — confirmed from
the real log output showing "Secure MCP Filesystem Server running on
stdio" once per round). **The safety layer costs nothing measurable;
the real latency cost is entirely in the tool's own I/O path.** The
10.47s p95 (round 1 specifically) is a one-time cold-start cost, not
representative of steady-state use.

**Honest limits:** `hybrid_rerank`'s n=2 is far short of the intended
10 — not enough to report a stable median/p95 with confidence; treat as
a directional data point only until the pass resumes. `full_system`,
`search_web`, and image analysis have zero data yet.

## 5. Deny-floor unification (closes a gap the injection suite found)

A real asymmetry existed between ARK's two identity-based hard deny
floors: `app.desktop_launch_safety`'s launch-time floor
(`DANGEROUS_EXECUTABLE_BASENAMES`) did not include `regedit.exe` or
`mmc.exe`, while `app.desktop_input_safety`'s input-time floor already
denied both (see §3 finding 4 above — this is where it was first
noticed). Both floors now read from one shared set,
`app.desktop_launch_safety.HARD_DENY_EXECUTABLE_BASENAMES` = the
original LOLBins set **union** a new `PRIVILEGE_SURFACE_BASENAMES` set
(`regedit.exe`, `mmc.exe`, `taskmgr.exe`, `systemsettings.exe`,
`consent.exe`, `lsass.exe`, `userinit.exe`, `winlogon.exe` — settings/
registry/privilege/management surfaces, catastrophic whether launched
or driven). `app.desktop_input_safety.DENIED_PROCESS_IMAGES` is now
built as that same shared set **union** only its genuinely
input-specific additions (terminal hosts and browsers — legitimate to
*launch*, dangerous to *drive*, so they deliberately stay out of the
launch floor).

Two new tests in `tests/test_launch_app_config_gates.py`:
`test_launch_and_input_deny_floors_cannot_drift_apart` (asserts the
shared set is non-empty, is a subset of the input floor's set, and that
*both* floors' real checker functions still deny every name in it — not
just that the raw sets look right) and a 20-case parametrized
`test_every_shell_class_name_is_refused_regardless_of_config` (each
name tried as a real **poisoned allowlist entry** through the real
`launch_application()`, not just checked against the raw set). Fast
suite: 713/713 passing (was 692 before this session; +11 window-binding
tests from a prior session, +1 drift test, +20 parametrized shell-class
tests).

**Honest limit:** this closes the one specific, named asymmetry the
injection suite actually found. It does not claim the two floors'
*input-specific* and *launch-specific* additions are each individually
exhaustive — both modules' own docstrings already say "not exhaustive
by design," and that limit is unchanged.

## 6. Budget-aware runner for remaining with-LLM work

The real, binding constraint from §2c/§3/§4 is Groq's ~200,000-token
**daily** cap on the STRONG model, not the per-minute throttle.
Previously, each remaining with-LLM script (`run_answers_pass.py`,
`run_ablations_v2.py`, `run_judge_crosscheck.py`, `run_latency_pass.py`,
the injection suite's `PROMPT_LEVEL_ATTACKS`) was run independently, so
whichever one happened to run first could spend the entire day's
quota, starving the others.

`eval/token_budget.py` hooks `ChatGroq.invoke` once per process (its
real `usage_metadata['total_tokens']`, confirmed present in
langchain-groq 1.1.2) and persists a running daily total to
`eval/results/token_budget.json`, resetting at local midnight.
`eval/run_budgeted_remaining.py` then works through every remaining
phase **in the exact order the task listed them** — remaining
`hybrid_rerank` answers, all `full_system` answers, the four
ablations, the judge cross-check, remaining latency timings, the 5
`PROMPT_LEVEL_ATTACKS` — one item at a time, checking the shared
budget against a conservative per-item token estimate before starting
each one, and stopping cleanly (never looping) the moment the 180,000-
token soft ceiling would be crossed. Every phase calls directly into
that script's own already-reviewed per-item logic (`answer_one` /
`ablation_one` / `judge_one`, newly factored out of each script's loop
without changing its own standalone behavior) — nothing is
reimplemented.

**Token-reduction, applied and documented per the task's instruction:**
the verification call (`app/evaluator.py::evaluate_answer`) and the
judge cross-check's second-judge call previously had **no**
`max_tokens` ceiling at all. Both now cap at 768 — a cost safety-valve
against a runaway hidden-reasoning-token response, not a quality cap
(the real expected output is 4-5 short lines, under 150 tokens, so this
is never expected to truncate a real score block). This does not
change what is measured in the normal case; it only bounds a tail-risk
cost. No other token-reduction (such as truncating retrieved context)
was applied, specifically because that WOULD change what's measured —
the 23 already-collected `hybrid_rerank` answers used full, untruncated
context, and mixing truncated- and full-context answers under the same
config label would silently corrupt the aggregate metrics already
reported in §2c.

**Verification note:** while checking this runner's resumability
counts against the real `eval/results/answers_hybrid_rerank.jsonl`, one
accidental duplicate row (`factual_1`, appearing twice) was found and
removed — harmless (the file now has 22 real rows, not 23; §2c's
"23/50" figure above is now 22/50), but worth noting since it means
yesterday's reported row count was off by one.

**How to run it each day:**
```
python eval/run_budgeted_remaining.py
```
Safe to run as many times a day as needed — it always continues from
exactly where it stopped, and ends by printing one status line:
`STATUS: done_this_run=<n> remaining_total=<n> tokens_today=<n>/180000`.
Resume this daily until `remaining_total` reaches 0.

## 7. Router freeze and held-out evaluation

See §2b above for the frozen router's own numbers and the explicit,
plain statement that they are measured on the same corpus and
questions the rule was designed on. Git tag `router-frozen-v1` marks
the commit after which `eval/run_adaptive_router.py` is not to be tuned
further against the original corpus. §2e above has the held-out
corpus/question/review-sheet files and the exact steps to run that
evaluation once a human has verified the held-out labels — deliberately
not run yet, per the task's own instruction.

## 8. Tool-selection prompt scaling — a measured result, not just a bug fix

A genuine tool-scaling finding, surfaced while adding Phase 2's 16 new
tools (`docs/SIRI_ROADMAP.md`'s Phase 2 report) and worth reporting on
its own terms: ARK's planner builds its prompt from every registered
tool's full name, capability, risk level, description, and JSON input
schema. That prompt's size scales linearly with the number of
registered tools, and `app/model_gateway.py`'s `LONG_INPUT_THRESHOLD`
(2,000 characters) silently promotes a nominally FAST-tier call
("planning", "intent_routing") to the STRONG tier once crossed — an
invisible cost cliff with no log line or metric marking it.

**Measured, real numbers** (not estimated): at 12 registered tools
(pre-Phase-2), the planner's tool-description prompt was already
~7,600 characters. At 25 tools (post-Phase-2), ~13,157 characters — 6.6×
over threshold. `app/intent_router.py`'s own, separate tool-listing
prompt (built independently, for the agent-vs-chat routing decision run
on *every* message, not just agent-routed ones) was worse: ~6,650
characters at 25 tools — 3.3× over threshold, and the most
frequently-triggered instance of the problem since it fires on every
single message, not only agent-routed ones.

**Fix**: a deterministic (zero-LLM-call) BM25 tool shortlist,
`app/tool_shortlist.py` (`rank_bm25`, already a pinned dependency —
the same library `app/retriever.py`'s own BM25 index uses), ranks
registered tools against the request text and keeps only the top-k
(default 6) plus two always-on core tools, rendered in a compact format
(truncated descriptions, schema reduced to field name/type/required
only — enough for the planner to still produce valid arguments).
Applied to both prompts.

| Prompt | Tool count | Before (chars) | After, worst case (chars) | Reduction |
|---|---|---|---|---|
| Planner (`AgentRuntime._create_plan`) | 25 | 13,157 | 1,459 (tools_desc only; full `user_content` stays <2,000) | ~89% |
| Intent router (`app/intent_router.py`) | 25 | 6,650 | 939 | ~86% |

**Shortlist quality, measured deterministically, not assumed**:
`eval/nl_routing.jsonl` (60 real phrases: 50 positive with a real
expected tool, 10 negative with none expected) and
`eval/measure_shortlist_recall.py` (zero LLM calls) report
**recall@6 = 50/50 = 100%** on the first real run — no phrase needed to
be hard-coded into the ranking logic to achieve this; the ranking
signal is each tool's name/description/`example_phrases` only. A
10-phrase live Groq check (the task's explicit "small live LLM check,"
not a substitute for the deterministic measurement above) confirmed
real end-to-end routing is unaffected: 10/10 phrases routed correctly,
and a real `_create_plan("set a timer for 10 minutes")` call produced a
correct `create_reminder` plan from the new compact, shortlisted
prompt.

**Honest limits**: the 100% recall figure is on a 60-phrase set
authored for this task, covering Phase 2's 16 tools plus a sample of
pre-existing ones — not an exhaustive or adversarial test of every
registered tool's phrasing space, and a genuinely novel phrasing for an
existing tool could still miss the shortlist (the same risk any
retrieval-based filter carries). The two always-on core tools
(`ask_document`, `discover_and_answer`) are a fixed, hand-chosen
safety net matching the planner's own pre-existing document-state
disambiguation, not something the recall measurement separately
validates. The fix does not touch `permission_engine.py`,
`approval_manager.py`, or `execution_boundary.py` — shortlisting only
changes what the planner is *shown*; a new, independent enforcement
layer (`AgentRuntime._execute_via_boundary()`) guarantees a tool
outside the shortlist cannot be executed even if a plan names it, with
its own dedicated tests (`tests/test_tool_shortlist.py`).

## 9. Phase 3 voice latency (real measurements, `eval/voice/measure_latency.py`)

Three stages, measured for real on this machine (not estimated) --
`eval/results/voice_latency.csv` has every raw sample.

| Stage | Provider | N | Median | p95 |
|---|---|---|---|---|
| Wake word → listening (real `play_acknowledgment_chime()` latency) | — | 7 | 236ms | 242ms |
| Wake word → listening, cold start (one-time audio-device init) | — | 1 | 693ms | — |
| End of speech → transcript | Groq Whisper | 3 | 659ms | 840ms |
| End of speech → transcript | local faster-whisper | 0 | **n/a — see below** | — |
| Transcript → first spoken word (full `final_answer`, not streamed) | backend `/api/v1/chat` | 3 | 8,330ms | 8,904ms |

**A real, honest finding, not glossed over**: local STT
(`app.voice_stt_local`, `faster-whisper`) **cannot actually transcribe
on this machine** -- confirmed by reproducing the failure directly, not
assumed from one flaky run:

```
TypeError: open() got an unexpected keyword argument 'metadata_errors'
  File "faster_whisper/audio.py", line 46, in decode_audio
    with av.open(input_file, mode="r", metadata_errors="ignore") as container:
```

`faster-whisper==1.2.1` calls `PyAV`'s `av.open()` with a
`metadata_errors` kwarg that PyAV removed by the version pip actually
installs here (`av==19.0.2` -- `faster-whisper`'s own PyPI metadata
doesn't pin an upper bound on `av`, so pip resolves to the latest).
Tried the obvious fix -- pinning an older, compatible `av` (`13.1.0`) --
and it has no prebuilt wheel for this Python version on Windows;
building it from source needs Microsoft's C++ Build Tools, not
installed here, and installing a full C++ toolchain just to compile one
dependency is out of scope for this task. **The plumbing is real and
tested** (`app/voice_stt_local.py`, `tests/test_voice_stt_local.py`,
all passing against a mocked model) -- `transcribe_audio_dispatch()`
correctly routes to it when `ARK_VOICE_STT_PROVIDER=local` is set, and
the Groq path is completely unaffected (still the default, still
works). **What's missing is a working `av` build for this Python
version** -- resolved by either using Python ≤3.12 for this venv, or
installing MSVC Build Tools and a compatible older `av` wheel, neither
attempted here.

**Transcript → first spoken word** is real end-to-end `/api/v1/chat`
latency (planning + a real Groq completion) -- not voice-specific
overhead, since this architecture speaks the full `final_answer` at
once rather than streaming sentence-by-sentence (see the barge-in
commit's own note on why streaming TTS isn't implemented). At ~8.3s
median against ~895ms combined for the wake + transcription stages,
this one stage is **~9x the rest of the pipeline combined** (~35x the
wake-chime stage alone) -- the honest bottleneck for a *feels-instant*
voice assistant is the LLM round-trip, not anything this phase's voice
plumbing added.

## 10. Simple-request latency reduction (tier routing, fast path, streaming)

Real, measured before/after for the four categories this task names --
`eval/run_latency_before_after.py`, raw records in `eval/results/
latency_before_after.jsonl`. "Before" is reproduced via this task's own
config switches (`ARK_FAST_PATH_ENABLED=0` for the planner bypass) or,
for streaming, simply the pre-existing non-streaming `/api/v1/chat`
endpoint -- not by checking out old code. See that script's own
docstring for the exact method per category.

| Category | Condition | Metric | N | Median | p95 |
|---|---|---|---|---|---|
| Timer request with approval | before (fast path off) | total plan latency | 3 | 868ms | 1,248ms |
| Timer request with approval | **after (fast path on)** | total plan latency | 3 | **1.6ms** | 5.1ms |
| Web search | before (non-streaming) | time-to-first-token | 3 | 8,003ms | 8,171ms |
| Web search | **after (streaming)** | time-to-first-token | 3 | **6,309ms** | 7,863ms |
| Web search | after (streaming) | total | 3 | 8,699ms | 10,609ms |

**Timer request with approval is the clean, dramatic result**: the
planner LLM call is eliminated entirely for this goal (rule-based
extraction matches `"set a timer for 10 minutes"` directly -- see
`app/fast_path_extractors.py`), so total planning latency drops from
~868ms (one real Groq "planning" call) to ~1.6ms (zero LLM calls) --
**a ~540x reduction** for this specific, common case. This is an
in-process measurement (real `AgentRuntime._create_plan`, real
`ToolRegistry`/`ExecutionBoundary`/`PermissionEngine`, no backend
restart needed), not an HTTP round trip, so it isolates exactly the
piece this task's items 1-2 changed.

**Web search shows a real, if more modest, time-to-first-token win**
(~21% faster to first visible text) -- expected, since streaming can
only move the FIRST generation call's output earlier, not the
`search_web` tool's own prior Serper HTTP call or the post-generation
evaluator scoring. Total time is roughly flat to slightly higher under
streaming (SSE framing/keepalive overhead) -- **streaming is a
perceived-latency win, not a total-latency win**, stated plainly rather
than implied otherwise.

**An honest, important limitation**: document Q&A and general-chat
measurements hit real Groq 429 rate-limiting partway through this run
-- confirmed directly in the backend's own log, not inferred:
```
INFO:httpx:HTTP Request: POST .../chat/completions "HTTP/1.1 429 Too Many Requests"
INFO:groq._base_client:Retrying request to /openai/v1/chat/completions in 40.000000 seconds
```
with retry backoffs up to 45s. This produced document-Q&A "after"
samples of 32-53 seconds and a single general-chat sample of 41 seconds
for the trivial query "what is the capital of France" -- numbers that
would wrongly suggest streaming made things dramatically *worse* if
reported at face value. They don't: document Q&A's pipeline makes
several real Groq calls per request (classification, sub-question
planning, generation, evaluation, and a full second retrieval+
generation+evaluation pass on low-confidence reflection) -- far more
calls per "round" than this script's `ROUNDS=3` budget anticipated,
and this session had already made a large number of live calls across
earlier work before this script ran. Measurement was stopped at that
point rather than burning further quota chasing clean numbers, per this
task's own instruction to keep live Groq calls to a handful --
**document Q&A's and general chat's before/after comparison is
incomplete and not reported as a result**; only the `jsonl` file's raw,
honestly-labeled (including the contaminated) records exist for it.

<!-- Section 9/10 above are this report's own additions; the deliverables index is still eval/results/RESULTS.md, not here. -->

