# Proposal: rehearse, branch and rewind

**Status:** B1 to B4 are built: B1 (cherry-pick) on `feat/branch-b1`, B2
(blast radius) on `feat/branch-b2`, B2 fixes plus B3 (rehearsal) on
`feat/branch-b3`, and the Part A fixes plus B4 (branches) on
`feat/branch-b4`; results below ("B1 results", "B2 results", "B2 fixes",
"B3 results", "Part A fixes", "B4 results"). Decisions recorded 2026-12-21
(see "Decisions" in section 7). **Branch:** `feat/rewind-r3.6` (Part B), B1 on
`feat/branch-b1`, B2 on `feat/branch-b2`, B3 on `feat/branch-b3`, B4 on
`feat/branch-b4`.
**Builds on:** R3 preview (`app/preview.py`), R3.5 cards (`app/card_view.py`),
R3.6 intent planning (`app/bulk_intent.py`), R2 rewind (`app/rewind.py`).

**The idea:** today ARK predicts a plan (preview), you approve all of it or
none of it, and you can rewind it afterwards. This proposal adds four things
in front of the approval:

1. **Cherry-pick:** untick the steps you don't want. ARK unticks whatever
   depends on them and still approves each remaining step by its own hash.
2. **Blast radius:** code works out what else the plan touches: how many
   files and bytes, which steps can't be undone, shortcuts that will break,
   files open in other apps, git-tracked files, and sensitive folders. The
   card shows it.
3. **Rehearsal:** ARK runs the plan's real file code against a throwaway
   shadow of the affected files and shows the resulting tree before anything
   real changes.
4. **Branches:** for a bulk task ARK offers two candidate intents ("by type"
   / "by date"), shows the two resulting trees side by side, and you apply
   one.

What doesn't change: the Execution Boundary stays the only path to real
effects. `permission_engine.py` and `policy_floor.py` are not modified. Delete
stays DENY. Voice never approves HIGH/CRITICAL. `ARK_ALLOW_*` stays off by
default. Nothing in this proposal adds a model call to the default test
suite.

| Already in the code | Used for |
|---|---|
| `preview.World` with `origin` tracking and per-file fingerprints (R3/R3.5) | Dependencies between steps; inputs for blast radius |
| One `approve_plan` card plus per-step approvals bound to each action hash (R3) | Partial approval: same mechanism, fewer steps |
| `card_view.build` → React `PlanCard.tsx` and the overlay's `format_card_view` (R3.5) | New sections: checkboxes, blast radius, tree diff, branches |
| `bulk_intent.validate_intent` / `expand` (R3.6) | Two candidate intents, each expanded deterministically |
| Drift check against fingerprints (R3.5) | Rehearsal and blast radius are snapshots; drift still guards the gap before each step |
| `path_safety.is_path_hard_denied`, `ark_protected_roots` (F6) | "Protected" detection; the shadow lives inside an F6 root, so no agent tool can reach it |

---

## 1. Cherry-pick

### What the user sees

Every step row on the plan card gets a checkbox, ticked by default. When you
untick a step, ARK also unticks the steps that need it and says so on the
card: "Also unticked: 3 steps that move files into Invoices (step 1 creates
it)." Ticking a dependent step back on re-ticks what it needs. For an intent
plan (R3.6), each rule line gets its own checkbox too; unticking a rule
unticks all of its files. The Approve button counts only ticked steps:
"Approve 27 of 34".

### Dependencies, computed by code

A new `app/plan_deps.py` derives a dependency graph from the same
`preview.World` walk that builds the card. Step B depends on step A when:

- B's source path is a path A produces (A creates, copies, moves or renames
  something to it, and B then moves, renames, recycles or copies it);
- B's destination is inside a folder A creates;
- A and B touch the same path, and B comes later (keeps order-sensitive
  pairs, e.g. rename then recycle, together);
- A is a taint source and B is "decided after step A" (R3.5): B can't be
  ticked without A.

Window and setting steps depend on an earlier step with the same `window_id`
or setting. The graph is a DAG over plan order, so the closure is cheap.

### Approving a selection

1. The client sends the selected step numbers with the plan's digest.
2. The server **recomputes** the dependency closure. A selection that isn't
   closed (a step ticked while one it needs is unticked), names a step that
   isn't on the card, or carries a stale digest is rejected. The UI is never
   trusted to have done this.
3. The server **re-previews the selected subset** as a new plan. Dropping a
   step can change later predictions (a name that would have been
   `notes (2).txt` becomes `notes.txt`), so the subset gets its own card
   digest and its own rows. If any predicted change differs from what the
   user saw on the full card, the card updates and asks once more before it
   runs.
4. Approval then works exactly as in R3. The card approval (`approve_plan`,
   now with a `selected` list in its hashed arguments) creates one approval
   per asking step, bound to that step's exact action hash, with the card's
   channel. Unticked steps get no approval at all. They are recorded in the
   ledger as "skipped by you", so a later rewind doesn't treat them as
   failures.

Click-only cards stay click-only, so voice can't approve a selection on a
HIGH/CRITICAL card either.

---

## 2. Blast radius

A new `app/blast_radius.py` runs after the preview and before the card is
shown. Its results go into the card's hashed arguments, so the approval binds
to what the user saw. All of it is computed by code, with a time budget (1 s
target, 3 s hard cap for 100 steps). A check that runs out of time says
"not checked" on the card; it is never shown as zero.

| Signal | How it's computed | Card line |
|---|---|---|
| Counts and bytes | From the preview rows: files and folders touched per action, summed sizes (folder walks capped at the existing 200-file stamp limit, then "at least") | "34 files, 18.2 MB" |
| Irreversible steps | Steps with no inverse (preview kinds `close`, `unpreviewable`). **Recycling an item larger than the Recycle Bin's per-drive quota** (Windows deletes it permanently): compare size with `SHQueryRecycleBin` / the drive's bin limit. Moves out of a cloud-sync folder (see below) | "2 can't be undone" with the reason |
| Shortcuts that break | Scan `.lnk` files in Desktop (user and public), Start Menu, Quick Launch, `%APPDATA%\Microsoft\Windows\Recent`, and the affected folders themselves. Resolve each target with `IShellLinkW` (no resolve-on-missing, `SLR_NO_UI`), cap at 2,000 links. Report links whose target is moved, renamed or recycled | "3 shortcuts point at files this moves" |
| Files open in other apps | Restart Manager: `RmStartSession`, `RmRegisterResources` (the affected file paths, in batches), `RmGetList`, then `RmEndSession`. Gives the app name and PID per file. Read-only: ARK never asks Restart Manager to shut anything down | "budget.xlsx is open in Excel" |
| Git-tracked files | For each affected path, look upward for `.git` (cached per folder). For each repo, `git ls-files -z --` on the affected paths (time-boxed, no hooks, `GIT_OPTIONAL_LOCKS=0`). Untracked and ignored are reported separately | "12 files are tracked in git repo `site`; git will show them as deleted" |
| Protected / sensitive folders | Hard denies come from `path_safety.is_path_hard_denied` (those steps are already refused). The softer "sensitive" list is new and display-only: the user-profile roots themselves, cloud-sync roots (OneDrive, Dropbox, Google Drive, found from their registry keys), `.ssh`, and key/wallet file types (`.kdbx`, `.pem`, `id_*`, `wallet.dat`) | "Moves 4 files out of OneDrive (they'll disappear from your other devices)" |

Blast radius never decides anything in the permission engine or the floor.
**Decided (2026-12-21): any blast-radius finding makes the whole card
click-only.** A finding is a shortcut that would break, a file open in
another app, a git-tracked file, or a file in a sensitive or protected
folder. An irreversible step counts as a finding too: the decision said
"any finding", and this is the safer reading. Counts and bytes are not
findings. Click-only uses `ApprovalManager`'s existing `click_only` flag
(the card becomes `approve_plan_click`), not the engine, so voice can't
approve the card. Every individual step keeps its own risk and approval
exactly as before.

Open files and shortcuts are snapshots. They are checked again just before
each step that touches the file. A file that became open since the card
pauses that step with a drift-style card ("budget.xlsx was opened in Excel
since you approved"); it never fails silently.

---

## 3. Rehearsal on a shadow copy

**Decided (2026-12-21): when rehearsal runs.**

- **ON by default** for a file plan with **10 or more steps**, or with **any
  recycle**, or with **any cross-volume move**, as long as the plan fits
  within the size caps below. A plan over the caps is rehearsed up to the
  cap, and the card says "rehearsed N of M steps".
- **OFF by default** for smaller plans that do none of those.
- **Settings toggle:** "Rehearse plans before showing them" with three
  values: *Automatic (default)* as above, *Always*, and *Never*. When it's
  *Never*, the card says "not rehearsed (turned off in Settings)".

### What the user sees

Under the step list, a "Result" panel shows the folder tree as it will be
after the plan, with added, moved and recycled items marked. If the
rehearsal disagrees with the preview, a yellow banner says where. The plan
can then still be approved, but only step by step, not with the one-click
card (rehearsal found something the preview model got wrong).

### How the shadow is built

The shadow lives in `%LOCALAPPDATA%\ARK\rehearsal\<task_id>\`. That folder is
inside an F6-protected root, so no agent tool can read or write it. Only the
affected paths are mirrored: each step's source, destination, the parent
folders involved, and the names already in those folders (needed for
collision numbering).

How each file is represented depends on what the plan does with it:

| The plan... | Shadow entry | Why |
|---|---|---|
| Only moves, renames, recycles or creates folders around it (metadata) | A **sparse stub**: same name, same size (`SetEndOfFile`), same timestamps and attributes, no content | Real names, sizes and collisions with zero disk cost and **no link to the user's file** |
| Copies it, or verifies it by hash (cross-volume move, copy) | A real copy, within the caps below; on ReFS / Dev Drive a block clone (`FSCTL_DUPLICATE_EXTENTS_TO_FILE`), which is instant and copy-on-write | Hash checks need real bytes |
| Writes new content (`create_file`) | Nothing up front; the rehearsal writes the new file in the shadow | |

**Hard links are rejected.** A hard link changes the user's file's link
count and change time. And a write through the shadow name would change the
real file. Stubs give the same answers for every metadata operation without
touching the original at all.

### Running it

`app/rehearsal.py` runs the **real** handlers (`file_ops.move_file`,
`rename_file`, `create_folder`, `copy_file`, `create_file`, `recycle_file`)
with three substitutions:

- every path argument is remapped into the shadow;
- a path guard raises if any resolved path falls outside the shadow root;
- the Recycle Bin backend is replaced by a shadow bin folder, so the real bin
  is never called.

A purity test, like the R3 dry-run purity scan, checks that
`rehearsal.py` never imports the shell or bin APIs, never calls
`os.replace`/`shutil` on unmapped paths, and never reaches the boundary.

Rehearsal is an ARK-internal simulation, like the preview's dry runs. It is
not a way around the boundary: the real plan still runs step by step through
the Execution Boundary after approval.

When the run finishes, ARK compares the shadow before and after. It tracks
each item by its identity (file ID), not its name, which gives a tree diff
of added, moved, renamed and recycled items. That diff is set against the
preview's prediction, item by item.

The shadow is then removed by a cleanup that refuses any path outside the
shadow root. Shadow cleanup is ARK's own scratch housekeeping. It is not a
tool, and the delete rule for agent tools is unaffected.

### What rehearsal catches that the preview model can't

Real NTFS behaviour that the preview only models:

- case-only renames;
- names longer than `MAX_PATH`;
- reserved names and trailing dots or spaces;
- read-only attributes;
- collision numbering against names the preview didn't know about;
- the real handlers' own errors.

### Limits

- **Size caps:** stubs are free. Real copies are capped at 256 MB in total
  and 2,000 entries per rehearsal, with a 10 s time cap. If a plan goes over
  a cap, the card says "rehearsed N of M steps" and lists the rest as "not
  rehearsed".
- **Can't be rehearsed** (the card shows "previewed only"):
  - window, focus, device and setting steps. There is no shadow desktop or
    radio; the R3 preview model is all there is;
  - steps decided after a taint source (R3.5). Their targets aren't known
    until the read runs;
  - cross-volume moves to a volume ARK can't probe (network shares,
    removable drives). A free-space and write probe is made where possible;
  - cloud placeholder files (`FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS` /
    `OFFLINE`). Copying them would trigger a download, so they only get a
    stub, and any step that needs their bytes is "not rehearsed";
  - files in hard-denied folders (already refused).
- **Locks:** a stub can't show that the real file is locked. Restart Manager
  (blast radius) covers that.

---

## 4. Branches

**Decided (2026-12-21): branches are never offered by default.** They are
offered only in two cases:

1. **Explicit request:** you ask for one ("show me another way" or "give me
   options", including while a plan card is showing). That sends a
   second organiser call asking for an alternative to the intent already
   shown.
2. **Genuine ambiguity flagged by the validator:** the intent validator
   (code, not the model) flags it. There are two flags:
   - two rules match exactly the same set of files with different actions;
   - a rule matches no file while another rule's files would equally fit it.

   Only then does the card offer "There's another reasonable way: show it".
   Even then, the second intent is fetched only if you click.

Every other bulk request gets one intent and one card, as in R3.6.

When branches are offered, the organiser prompt asks for **two** intents
in one call: `{"branches": [intent, intent]}`, each validated with the
strict R3.6 schema. If only one is valid, the card shows one plan, as today.
Each intent is then:

1. expanded deterministically against the same listing;
2. previewed;
3. scored for blast radius;
4. rehearsed (if B3 is on).

The card has two columns, one per branch. Each column shows:

- its rule lines;
- its resulting tree, folded to folders with file counts ("Images (18)",
  "Documents (26)") and expandable;
- its counts and blast radius.

Differences between the branches are highlighted: "Branch B also recycles
4 old .tmp files."

Choosing a branch is that branch's `approve_plan` click, bound to its digest.
The other branch is discarded and never executed. Its approval can't be
reused, because the digests differ. Cherry-pick works inside the chosen
branch. Cost: one model call per request, the same as R3.6.

---

## 5. What can NOT be rehearsed or rolled back

Stated plainly on the card when a plan includes any of these, and listed in
the docs:

- **Network and API side effects:** messages sent, forms posted, uploads,
  API calls, anything another server has already received. There is no
  shadow internet, and no rewind can unsend.
- **Cloud sync propagation:** moving or recycling a file inside OneDrive,
  Dropbox or Google Drive syncs to other devices within seconds. Rewind can
  put the local file back, but other devices may already have deleted
  their copy or made conflict copies.
- **UI automation:** clicks and keystrokes in other apps (`invoke_ui_element`,
  `run_ui_sequence`). There is no shadow app, and what the app did with the
  input lives in its own state.
- **Other agents and processes:** another program changing the same files.
  Rehearsal and blast radius are snapshots. The drift check narrows the gap
  before each step but can't close it. Rewind skips items changed since and
  lists them ("left alone").
- **Things outside the file system:** registry and app databases, printed
  pages, notifications already shown, reminders already fired.
- **Permanent deletion by Windows:** an item bigger than the bin quota, or a
  Recycle Bin the user empties afterwards. Blast radius flags the first; the
  second can't be prevented.
- **Window and device steps** are previewed, not rehearsed. Their rewind
  restores the recorded state (R2) but can't restore what another app did
  in between.

---

## 6. Evaluation

All deterministic tests run in the default suite with fakes. Live checks are
manual and opt-in, like the R3 live exit, and clean up after themselves.

**Rehearsal vs actual match rate.**

- *Property test:* 500 random file plans (5–30 steps, the R3 generator) on a
  temp folder. Each plan is rehearsed in a shadow, then executed for real on
  an identical copy of the folder. The resulting trees are compared: names,
  structure, sizes, and content hashes for content steps.
- *Seeded edge cases:* case-only rename, `MAX_PATH`+ names, reserved names,
  read-only files, collision chains, empty folders, cross-volume moves
  (where a second volume exists).
- *Report:* match rate per tool and in total. Target 100%; every mismatch
  is a bug in either the rehearsal or the real handler.
- *Manual check:* the same comparison on a ReFS / Dev Drive volume if one
  is available, for the block-clone path.

**Blast radius detection accuracy on seeded cases.**

- *Corpus:* about 120 seeded scenarios with ground truth:
  - `.lnk` shortcuts (absolute, relative, UNC, broken already) in a fake
    Desktop/Start Menu;
  - files held open by a helper process (with and without share-delete);
  - git repos (tracked, untracked, ignored, nested, submodule);
  - files in fake cloud-sync roots;
  - sensitive file types;
  - an over-quota recycle (fake bin quota);
  - irreversible steps.
- *Metrics:* precision and recall per detector, and p95 time for a 100-step
  plan.
- *Targets:* recall 100% for irreversible, protected and sensitive;
  at least 95% for shortcuts and open files. Every miss is listed.
- *Time-outs:* a detector that times out must show "not checked" (tested
  by forcing timeouts).

**Cherry-pick correctness.**

Property test: random plans with random unticked subsets. For every
selection:

- (a) the server's closure equals a brute-force fixed-point closure over
  the same rows. Soundness check: in a closed selection, no selected step
  becomes refused or acts on a different source in the subset re-preview
  than it did on the full card;
- (b) exactly the selected closure executes, nothing else;
- (c) every executed step consumed its own approval, bound to its hash and
  with the card's channel;
- (d) unticked steps never execute and appear as "skipped by you";
- (e) tampered selections are rejected: not closed, unknown step numbers,
  stale digest, or a selection replayed onto another plan;
- (f) subset re-preview accuracy is measured like R3 (predicted vs real
  per step).

Plus UI tests: checkbox and dependency behaviour in `PlanCard` and the
overlay formatter, no raw JSON (R3.5 check), and screenshots from the real
window.

**Branches.**

- Both branches expand deterministically.
- Choosing B never runs any of A's steps.
- A's approval can't be used for B.
- The two-intent prompt gets a manual real-Groq reliability run (opt-in,
  call cap, no prompt tuning on those runs), reported like R3.6.

---

## 7. Phases and files

| Phase | Delivers | Files (new / changed) |
|---|---|---|
| **B1 Cherry-pick** | Dependency graph; checkboxes; server-side closure; subset re-preview; "skipped by you" in the ledger | new `app/plan_deps.py`; `app/preview.py` (expose produced/consumed paths per step); `app/agent_runtime.py` (selection → subset re-preview → `_activate_preview` on the subset); `app/tool_registry.py` (`approve_plan` schema: `selected`); `app/card_view.py`; `app/ledger.py`; `api/` approval route (selection payload); `frontend/src/components/PlanCard.tsx`, `types/approval.ts`; `ark/assistant/overlay.py`; tests `tests/test_cherry_pick_b1.py` |
| **B2 Blast radius** | All six signals on the card, time-boxed; re-check of open files before each step | new `app/blast_radius.py`, `app/win_restart_manager.py` (ctypes), `app/lnk_scan.py`; `app/agent_runtime.py` (`_attach_preview` adds it; pre-step re-check); `app/card_view.py`; `PlanCard.tsx`; overlay; tests `tests/test_blast_radius_b2.py` plus the seeded corpus `tests/data/blast_radius_cases/` |
| **B3 Rehearsal** | Shadow from stubs/copies/block clones; real handlers with path guard and shadow bin; tree diff vs preview; caps | new `app/rehearsal.py`; `app/file_ops.py` (bin backend injectable; no behaviour change for real runs); `app/agent_runtime.py` (rehearse before the card; mismatch → step-by-step approval); `app/card_view.py` ("Result" panel); `PlanCard.tsx`; overlay; tests `tests/test_rehearsal_b3.py` (match-rate property test, purity scan, seeded edge cases) |
| **B4 Branches** | Two intents per bulk request; side-by-side trees; apply one | `app/bulk_intent.py` (two-intent prompt and schema); `app/agent_runtime.py` (branch plans, one card); `app/card_view.py` (`kind: "branches"`); `PlanCard.tsx` (two columns); overlay (one branch at a time with a switch); tests `tests/test_branches_b4.py`; manual `tests/test_llm_branch_reliability.py` (opt-in marker) |

Unchanged in every phase: `app/permission_engine.py`, `app/policy_floor.py`,
the Execution Boundary as the only gateway for real effects, delete DENY,
voice never approving HIGH/CRITICAL, and `ARK_ALLOW_*` off by default.

**Order:** B1 and B2 are independent and can go in either order. B3 needs
B2's open-file check to cover what stubs can't see. B4 needs B1 (cherry-pick
inside a branch) and is best with B3 (rehearsed trees).

### Decisions (recorded 2026-12-21)

1. **Blast radius → click-only.** Any blast-radius finding (a broken `.lnk`,
   an open file, a git-tracked file, a sensitive or protected folder, and an
   irreversible step as the safer reading of "any") makes the whole card
   click-only. Uses `ApprovalManager.click_only`; the engine and floor are
   unchanged. See section 2.
2. **Rehearsal default.** ON for plans with 10 or more steps, any recycle,
   or any cross-volume move, within the size cap. OFF for smaller plans.
   There is a Settings toggle (Automatic / Always / Never). See section 3.
3. **Branches.** Only on an explicit request ("show me another way") or when
   the intent validator flags genuine ambiguity; never by default. See
   section 4.

### B1 exit criteria

B1 is done when all of these hold:

1. **Dependencies:** `app/plan_deps.py` builds the graph from the card
   rows, using the rules in section 1. Its closure equals a brute-force
   fixed-point closure on random plans (property test).
2. **Server checks:** the server rejects, with a reason, a selection that:
   - isn't closed;
   - is empty;
   - names a step that isn't on the card, or that is refused;
   - carries a stale digest;
   - targets an approval that isn't a pending plan card, or belongs to
     another task.
3. **Subset re-preview:** a selection re-previews only the selected steps;
   rows keep the card's step numbers. If every selected step's predicted
   change and decision are unchanged, the selection is approved with the
   user's click. Otherwise a new card is shown with "what changed" and
   nothing runs until it is approved.
4. **Per-step approvals:** the narrowed card goes through the Execution
   Boundary like any card, so its approval is bound to its hash. On
   approval, each asking selected step gets its own approval, bound to that
   step's action hash, with the card's channel. Unticked steps get none and
   never run.
5. **Ledger:** unticked steps are recorded in the audit log and the ledger
   as "skipped by you" (no arguments, no paths). Rewind ignores them and
   doesn't count them as failures.
6. **No voice selection:** ticking and unticking needs a click. The
   selection routes refuse voice; click-only cards stay click-only.
7. **UI:** in the Electron card and the overlay, each step has a checkbox,
   ticked by default. Unticking a step unticks its dependents and says
   which; ticking a step re-ticks what it needs. Intent plans also get one
   checkbox per rule. Approve reads "Approve k of N". There is no raw JSON.
8. **Property test (a)–(e):** random plans with random selections; every
   closed selection executes exactly that set, each step with its own
   consumed approval.
9. **Subset accuracy (f):** subset re-preview accuracy (predicted vs real
   per step) is reported.
10. **Screenshots:** taken from the real window.
11. **Unchanged:** the permission engine and the floor; the default suite
    passes with no Groq calls.

### B1 results (2026-12-21)

Tests are in `tests/test_cherry_pick_b1.py` (26 tests; no Groq calls).

| # | Criterion | Result |
|---|---|---|
| 1 | Dependencies | `app/plan_deps.py`. Closure equals the brute-force fixed point on all property-test plans. The TS copy (`frontend/src/utils/planSelection.ts`) matches the Python on 300 random cases. |
| 2 | Server checks | Each listed rejection is tested and names its reason. 36 of 40 random open (unclosed) selections were rejected. |
| 3 | Subset re-preview | The selection keeps the card's step numbers. When nothing changed, it is approved with the click (35 of 40). Otherwise a new card says what changed and waits (5 of 40). |
| 4 | Per-step approvals | The narrowed card is an ASK through the boundary. Each run step consumed its own approval on the card's channel. |
| 5 | Ledger | `skipped_by_user` rows have no arguments and no paths, and the ledger shows "skipped by you". Rewind ignores them. |
| 6 | No voice selection | Voice gets 403 on both routes. Click-only cards stay click-only. |
| 7 | UI | Electron `PlanCard` and the overlay have step and rule checkboxes and dependency notices. Approve reads "Approve k of N". |
| 8 | Property test (a)–(e) | 40 random plans, 40 closed selections; each executes exactly its set. |
| 9 | Subset accuracy (f) | 174 of 174 executed steps matched their predicted change. |
| 10 | Screenshots | From the real Electron window, clipped to the card (`docs/screenshots/b1/`). |
| 11 | Unchanged | Permission engine and policy floor are untouched. Default suite: 3020 passed, 65 skipped (the skips include the manual `--real-groq` runs). |

Screenshots (`docs/screenshots/b1/`):

- `b1_plan_all_ticked.png`: a 7-step card, every step ticked.
- `b1_untick_cascade.png`: step 1 unticked, so steps 2, 3, 5, 6 and 7 follow, and the card says which.
- `b1_one_step_unticked.png`: only step 2 unticked; the button reads "Approve 6 of 7".
- `b1_narrowed_card_waits.png`: the narrowed card after Approve. Step 5's target changed from `Docs/a (2).txt` to `Docs/a.txt`, so the card waits.
- `b1_rules_all_ticked.png`, `b1_rule_unticked.png`: an intent card's rule checkboxes; unticking rule 2 skips its folder and its 4 moves.

**Live in the real window (scratch backend, temp folder).** Steps:

1. Step 2 was unticked and Approve was clicked.
2. The window called the settings route, and the server re-previewed the subset.
3. The changed card was shown and approved with a second click.
4. Steps 1 and 3–7 ran.

Results:

- `notes/a.txt` was left in place.
- `inbox/a.txt` landed on `Docs/a.txt`.
- The audit log has `move_file … click skipped skipped_by_user` for step 2.

The overlay's checkboxes were captured on screen in B2 (`docs/screenshots/b2/b1_overlay_untick_cascade.png`).

### B2 results (2026-12-26)

Tests are in `tests/test_blast_radius_b2.py` (30 tests; no model calls). The
seeded corpus is `tests/data/blast_radius_cases/` (120 scenarios with ground
truth); metrics are in `docs/reliability/b2_blast_radius_eval.json`.

| # | Criterion | Result |
|---|---|---|
| 1 | Six signals | `app/blast_radius.py`: counts and bytes; irreversible (no inverse, over the bin quota, bin turned off, moved out of a cloud root); shortcuts; open files; git (tracked, untracked and ignored reported separately); sensitive (cloud roots, profile roots, `.ssh`, key files, protected). |
| 2 | Time budget | Per-detector budgets in their own threads, hard cap 3 s. A detector that runs out of time or fails shows "not checked" with the reason; a cut-short shortcut scan shows "partly checked". Forced-timeout tests cover all six signals; nothing is shown as clean or zero. |
| 3 | Bound to the approval | The result is in the card's arguments (`blast`), so the approval hash covers it. Tested: same rows, different blast radius, different hash. |
| 4 | Read-only helpers | `app/lnk_scan.py` is a pure-Python `.lnk` parser (no COM, nothing resolved), capped at 2,000 links. `app/win_restart_manager.py` uses only RmStartSession / RmRegisterResources / RmGetList / RmEndSession. Both import anywhere and show "not checked" off Windows. |
| 5 | Click only on any finding | Each finding type (shortcut, open file, git-tracked, sensitive/protected, irreversible) flips the card to `approve_plan_click`, and voice is refused. A card with only counts stays `approve_plan`. Per-step risk and approvals are unchanged. |
| 6 | Re-check before each step | A file opened after approval pauses that step with a drift card ("b.txt was opened in Microsoft Excel since you approved"). Nothing after it runs until you answer. Tested with a fake and with a real process holding the file. |
| 7 | UI | "What else this touches" on the Electron `PlanCard` and in the overlay, in plain sentences. Cherry-pick re-runs the blast radius for the subset. A new finding at selection time counts as a change, so the narrowed card waits and is click-only. A narrowed card is never less strict than the full one. |
| 8 | Precision and recall | 120 of 120 scenarios correct. Precision and recall are 1.0 for every detector (targets: 100% for irreversible, protected and sensitive; at least 95% for shortcuts and open files). No misses. |
| 9 | p95, 100 steps | Real detectors: 100 files in a git repo, 500 shortcuts, Restart Manager. p95 ranged from 0.50 to 1.74 s over 5 runs (median about 0.5–0.7 s). It stayed under the 3 s cap but was not always under the 1 s target. A first ("cold") look at 500 new shortcuts took about 1.8–2.0 s and reported shortcuts as partly checked, because antivirus reads each new file once. |
| 10 | Purity | AST checks: no write, shell-execute, recycle or process-control APIs and no Execution Boundary import in the three modules. The only folder created is an empty one for git's `core.hooksPath`. |
| 11 | Git | `ls-files` only, with `GIT_OPTIONAL_LOCKS=0`, `--no-optional-locks`, `core.hooksPath` set to an empty folder, `core.fsmonitor=false`, `shell=False` and a timeout. |
| 12 | Unchanged | `app/permission_engine.py` and `app/policy_floor.py` are untouched. Default suite: 3050 passed, 65 skipped, 0 failed, no model calls. |

Corpus by detector:

| Detector | Cases | Precision | Recall |
|---|---|---|---|
| irreversible | 20 | 1.0 | 1.0 |
| shortcuts | 30 | 1.0 | 1.0 |
| open files | 20 | 1.0 | 1.0 |
| git | 25 | 1.0 | 1.0 |
| sensitive / protected | 25 | 1.0 | 1.0 |

Screenshots (`docs/screenshots/b2/`):

- `b2_blast_card.png`: the Electron card, clipped to the card. It shows a Desktop shortcut that would break, `budget.xlsx` open in Microsoft Excel, and a git-tracked file. The card is click-only.
- `b2_overlay_card.png`: the same card in the overlay, captured with PrintWindow on the overlay window only.
- `b1_overlay_untick_cascade.png`: the overlay after unticking step 1; its dependents follow.

**Live check (real window, scratch backend, temp folder).** Setup:

- `budget.xlsx` opened in a new Excel instance started for the test.
- A shortcut to `report.txt` on the real (OneDrive-redirected) Desktop.
- `notes.md` committed in a fresh git repo.

Results:

- The card found all three, with real providers, in 1.86 s, and was click-only.
- Afterwards the test's Excel instance was closed by its process id, and the shortcut and temp folder were removed.

**Found while building it:**

- The default shortcut roots missed a Desktop redirected into OneDrive. They now read the real known-folder paths from the registry.
- Restart Manager sessions that find a holder take 0.2–0.8 s each. They are now asked in parallel chunks.

**Gaps:**

- Shortcuts are not re-checked before each step; only open files are.
- Restart Manager only sees apps that keep the file open. Notepad, for example, reads a file and closes it, so it isn't reported.
- ~~"Not checked" is shown but doesn't make a card click-only~~ (fixed below).
- ~~A click-only card shows the CRITICAL badge of `approve_plan_click`~~ (fixed below).

**B2 fixes (2026-12-27, on `feat/branch-b3`):**

1. **Fail closed.** A signal that is "not checked" or "partly checked" (time-out, error, scan cap) now makes the card click-only, the same as a finding. The line says why, for example "Open files: not checked (timed out after 2.5 s), so this needs a click." Counts and bytes still don't count. Tested: a forced time-out on each of the five signals makes the card `approve_plan_click`, and voice is refused.
2. **Card wording.** A click-only card shows the highest real step risk (the card's `max_risk`) plus "Needs a click: <reason>", not the CRITICAL rating of `approve_plan_click`. Display only (`card_view`, `PlanCard.tsx`, overlay). The tool registry, the approval and the engine are unchanged. A test checks the action hash and the engine decision against values recorded on the B2 commit.
3. **Honest open-file line.** When the open-file check ran, the card adds: "Only apps that keep files open (like Excel or Word) can be detected."
4. **Hooks folder.** The empty `core.hooksPath` folder moved from `%TEMP%\ark-empty-git-hooks` to `%LOCALAPPDATA%\ARK\empty-git-hooks`, inside ARK's F6-protected root. The old folder was removed.
5. **Redaction.** The Windows account name was pixelated in every B1 and B2 screenshot (all nine showed a `C:\Users\<name>\AppData\Local\Temp\…` path in the card's subtitle). Checked with Windows OCR at 1×, 2× and 3×. As a control, the unredacted overlay captures, upscaled, do show the name. Live runs now make their folders with `scripts/screenshot_workspace.py` (`C:\ARK-shots\…`), and the Electron harness refuses to save a capture whose page text contains the account name or a `C:\Users\` path.

**Known, accepted limitation:** shortcuts are not re-checked before each step (only open files are). A shortcut created between the card and the step isn't caught.

### B3 results (2026-12-27)

Tests are in `tests/test_rehearsal_b3.py` (32 test functions, 38 cases
with the parametrized edge cases, one of them the slow 500-plan run; no
model calls). The match-rate numbers
are in `docs/reliability/b3_rehearsal_eval.json`.

| # | Criterion | Result |
|---|---|---|
| 1 | Shadow | `%LOCALAPPDATA%\ARK\rehearsal\<task_id>\` (`app/rehearsal.py`), inside ARK's F6-protected root. Tested: every file tool's pre-check, and `file_ops.resolve`, refuse a path in it; a junction in the user's tree isn't followed (separate test). Only the affected paths are mirrored: each step's source, destination and parent folders, plus the names already in those folders. |
| 2 | Stubs and copies | A stub is made with `CreateFileW`, then `FSCTL_SET_SPARSE` before `SetEndOfFile`, then the same times (`SetFileTime`) and attributes. A 300 MB stub uses 0 bytes on disk. Real copies are made only where a step needs the bytes (copy, cross-volume move). A stub is upgraded to a real copy when a later step needs it. Block clone (`FSCTL_DUPLICATE_EXTENTS_TO_FILE`) is tried first and falls back to a normal copy. Hard links, symlinks and junctions are never made. Tested: each original's link count, change time and content are unchanged, and a junction in the source tree isn't followed. |
| 3 | Real handlers | The real `file_ops` handlers run with paths remapped into the shadow. A guard checks every resolved path (after symlinks and junctions) and refuses anything outside the shadow. The Recycle Bin backend in `file_ops` can now be swapped (a `ContextVar`); real runs don't change. Tested: a real run calls the real bin, and a rehearsal never does. A rehearsal writes no audit, journal, ledger, notification or approval, and makes no Boundary call. |
| 4 | Diff by file ID | The shadow is compared before and after by file ID, giving added, moved, renamed, recycled and gone items. Each step's real result is compared with the preview's predicted change. The result goes into the card's arguments (`rehearsal`), so the approval hash covers it (tested). |
| 5 | Mismatch | A yellow banner names each step where the rehearsal and the preview disagree. The card becomes `approve_plan_click` (voice is refused) and the button reads "Approve step by step". Approving it makes no per-step approvals, so each step asks on its own before it runs. Tested end to end with a trailing-dot rename. |
| 6 | When it runs | Automatic (the default): on for 10 or more file steps, any recycle or any cross-volume move. The Settings option "Rehearse plans before showing them" (Automatic / Always / Never) is saved with the other app settings (`rehearse_plans`, `PUT /api/settings/rehearsal`). Never shows "Not rehearsed (turned off in Settings)." |
| 7 | Caps | 256 MB of real copies, 2,000 entries, 10 s. Over a cap the card says "Rehearsed N of M steps", the rest are "not rehearsed", and the card is click-only. Steps that can't be rehearsed (window, setting and similar steps, taint-dependent steps, unprobeable volumes) show "previewed only". A cloud placeholder (`RECALL_ON_DATA_ACCESS` / `OFFLINE`) is never opened for reading: it gets a stub, and a step that needs its bytes is "not rehearsed". Tested with the attribute set and the read call watched. |
| 8 | Cleanup | The shadow is removed in a `try/finally` after success, error and time-out. The remover refuses any path outside the rehearsal root (tested). Shadows older than 24 hours are deleted when the API starts. |
| 9 | Cherry-pick | Ticking a subset re-rehearses just that subset, and the blast radius still runs. A new mismatch counts as a change ("New since the full card: ..."), so the narrowed card waits and is click-only (tested). A subset cut short by a cap is click-only. |
| 10 | UI | A "Result" panel on the Electron `PlanCard` and in the overlay shows the folded tree with file counts and "N changes inside". It expands folder by folder, and the Recycle Bin is its own node. Items are marked new, moved here (with the old name), renamed or recycled. No raw JSON. |
| 11 | Match rate | 500 random plans (R3 generator, 5–30 steps, seeded): each plan was rehearsed, then run for real on an identical copy, comparing names, structure, sizes and content hashes. **6,480 of 6,480 steps matched (100%)**, and 500 of 500 final trees matched. The 500-plan run sits behind the `slow` marker (`--run-slow`, 149 s); 60 plans run by default (730 of 730 steps). |
| 12 | Purity | AST scan of `app/rehearsal.py`: no shell, bin, process or Boundary imports, and no calls that create links. Only the file tools, run under the sandbox, touch the shadow. |
| 13 | Unchanged | `app/permission_engine.py` and `app/policy_floor.py` are untouched; `ARK_ALLOW_*` defaults are unchanged. Default suite: 3098 passed, 66 skipped, 0 failed in four runs in a row, no model calls (but see the B2 corpus gap below). |

Match rate by tool (500 plans):

| Tool | Steps | Matched |
|---|---|---|
| create_folder | 1,081 | 100% |
| create_file | 1,051 | 100% |
| recycle_file | 1,170 | 100% |
| copy_file | 1,032 | 100% |
| rename_file | 1,145 | 100% |
| move_file | 1,001 | 100% |
| **Total** | **6,480** | **100%** |

Seeded edge cases (rehearsal vs. a real run on an identical copy; all
matched):

| Case | Rehearsal = real run | Preview |
|---|---|---|
| Case-only names (`report.txt` → `Report.txt`; a move to `notes` next to an old `Notes`) | yes | the rename agreed (see the gap below); for the move, the preview kept the old case `Notes`, so the rehearsal flags a mismatch and the card is click-only |
| Path over `MAX_PATH` (long paths enabled) | yes | agreed |
| Reserved names (`CON.txt`, `NUL`, `AUX`, `COM1`) | yes (both created) | agreed |
| Trailing dot or space (`final.`) | yes (Windows makes `final`) | disagreed, so the card is click-only |
| Read-only file moved and renamed | yes | agreed (read-only doesn't block a move or rename, so no mismatch) |
| Collision chains (`a (2)`, `a (3)`, ...) | yes | agreed |
| Empty folders | yes | agreed |
| Cross-volume move (C: to D:) | yes (250 KB copied for real) | agreed |

**Live check (real Electron window, scratch backend, `C:\ARK-shots\...`).**

- A 12-step tidy plan included one recycle and a copy into a folder that already had `report.txt`. It was rehearsed in 42 ms and matched: the Result panel shows `report (2).txt` as new, three moves, a rename-then-move and `old.log` in the Recycle Bin.
- A second plan renamed a file to `final.`. The rehearsal ended at `final`, so the card showed the yellow banner, became click-only, and offered only "Approve step by step".
- Nothing was approved. The demo folders were removed afterwards and no shadow was left.

Screenshots (`docs/screenshots/b3/`, each clipped to the card or the overlay window; Windows OCR finds no account name and no `Users` path):

- `b3_result_folded.png`, `b3_result_expanded.png`: the Electron card's Result panel, folded and fully expanded.
- `b3_mismatch_banner.png`: the mismatch card (yellow banner, "Approve step by step").
- `b3_overlay_result.png`, `b3_overlay_result_expanded.png`, `b3_overlay_mismatch.png`: the same in the overlay.

**Found while building it:**

- A handler may return a name that differs from the one on disk (`final.` vs `final`), so the result is now looked up on disk by file ID.
- The byte cap counted a file only when the step that needed it ran, so a copy could be made too early. Bytes are now budgeted step by step, and stubs are upgraded when needed.
- The rehearsal now stops at the first failing step, as the real run does, and later steps show "not reached".
- The card's step row dropped a trailing dot (`ntpath.relpath` uses `GetFullPathName`). It now shows the name the step asks for, and the mismatch text quotes both names.
- The screenshot guard checked the whole window, including the console's greeting. A capture clipped to a card now checks only that card's text.

**Gaps:**

- **Intermittent B2 corpus miss.** In two of six full-suite runs on 2026-12-27, `test_seeded_corpus_precision_and_recall` failed on one case, `git-move-whole-nested-repo`: the git signal said "checked, 0 findings" where one tracked file was expected (recall 0.929 against the 0.95 target). It never failed when run alone (5 runs, including 3 in parallel) or in the last four full runs. A wrong "0" rather than "not checked" would be fail-open, so this stays open. One guess, not verified: antivirus briefly holding the nested repo's `.git/index`, which git on Windows can read as "no index". The test now prints the detector's full signal on any miss so the next failure shows the cause.
- A case-only rename (`report.txt` → `Report.txt`) is made as `Report (2).txt`: the S3 handler counts the old name as a collision. The preview predicts it and the rehearsal reproduces it, so they agree. B3 doesn't change `file_ops` behaviour; this needs its own fix.
- Block clone was tested only with a fake. This PC has no ReFS or Dev Drive volume, so the real copy fallback ran.
- The preview's own content stamps read the first 64 KB of a file (R3, unchanged). That would hydrate a cloud placeholder before the rehearsal sees it.
- For cross-volume moves only free space is probed, not a test write.
- Stale shadows are cleaned when the API starts, not on a timer.
- Rewind cards still show the CRITICAL badge; the A2 wording change covers plan cards only.
- The earlier B1/B2 commits still contain the unredacted screenshots in git history.

### Part A fixes (2026-12-27)

Five commits on `feat/branch-b4`, before B4. Tests are in
`tests/test_b4_part_a_fixes.py` (22 test functions, 40 cases; fakes and real
git, no model calls).

**A1. The git false zero (`B2: fix nested-repo git false zero`, then `B2:
git waits for the open-files check on repo moves`).**

- *What the flake was.* `git-move-whole-nested-repo` sometimes came back as
  "checked, 0 tracked" where one tracked file was expected.
- *Root cause.* `analyse()` runs the signals on parallel threads. On a plan
  that moves a whole repository, the open-files check passes that repo's
  own `.git` files to the Restart Manager. While it queries them, git's
  reads of `.git/HEAD` and `.git/config` can fail ("Permission denied").
  Git's discovery then skipped the nested `.git` and answered for the
  OUTER repository, whose `ls-files` output for those paths was empty. The
  old parser read that as "0 tracked".
- *How it was found.* After the first commit made the signal fail closed,
  the miss log caught git's raw answer: the parent's toplevel and
  `../../.git/index`, while the nested `.git` was intact and an immediate
  rerun was correct. A direct test confirmed the race: git alone had 0
  failures in 1,900 runs; with Restart Manager queries on the same files
  at the same time, 3 in 1,900, with the same messages.
- *The four candidates.*
  - (a) Cache: not the cause (the repo lookup cache lives for one call).
  - (b) Errors read as answers: yes, the reason it became a false zero.
    Empty, cut-short or unreadable output parsed as "0 tracked", and a
    missing index read as "all untracked".
  - (c) The wrong repository: yes, the trigger.
  - (d) The lock retry: not the cause (one retry on "Permission denied",
    and a second failure is reported).
- *Fix.*
  - "Checked, 0 tracked" now needs all of: git exited 0;
    `rev-parse --show-toplevel` is the repo itself; its index exists; every
    NUL-terminated record parses as strict UTF-8; and every affected file
    is accounted for as tracked, untracked or ignored. Anything else is
    "not checked" (click-only).
  - Every git call names the repository (`--git-dir`/`--work-tree`), so git
    can't answer for another one.
  - When the plan moves `.git` files, git runs only after the open-files
    check, within its own budget; a long wait is "not checked".
  - Tests cover each failure mode in (b), the outer repo answering, a real
    nested repo with HEAD or index missing, a new repo with no commits, and
    the ordering.

| Run | Before (B3 detector) | After the first commit (fail closed only) | After the root-cause fix |
|---|---|---|---|
| Nested-repo case alone | 0 false zeros in 200 | 0 in 200 (200 correct) | 0 in 200 (200 correct) |
| Full suite, random order, 50 corpus copies | 0 misses in 50; earlier, 2 failing full runs in 6 | 3 "not checked" in 50, 0 false zeros (other pytest sessions running) | **0 misses in 50** (3250 passed, seed 780) |
| Full suite, 6 seeds × 5 copies | 0 misses in 30 | – | – |
| Corpus × 50 with 3 concurrent pytest sessions | – | 1 "not checked" git miss, 0 false zeros | 0 git misses (one PowerShell shortcut set-up timed out under the load) |

The old false zero couldn't be reproduced on demand in 450+ runs of the old
detector: it needs the Restart Manager query and git to overlap within a few
milliseconds. It was reproduced deterministically by making the nested
repo's HEAD or index unreadable with real git, and as a race by the direct
test above.

**A2. Cloud placeholders (`Preview: never read cloud placeholder files`).**
The preview checks `RECALL_ON_DATA_ACCESS`, `RECALL_ON_OPEN` and `OFFLINE`
from `os.stat` before fingerprinting. A placeholder gets a metadata-only
stamp, and its row says "previewed only (online-only file)". Tested for
each attribute with copy, move, rename and recycle, with `open`,
`io.open`, `os.open` and `CreateFileW` patched to fail if called. Control:
with the check disabled, the spy catches the read.

**A3. Case-only rename (`file_ops: case-only rename keeps one file`).**
`report.txt` → `Report.txt` now gives `Report.txt`: the same item
(`os.path.samefile`) with only the case changed is renamed in place, and
`move_file` keeps the case that was asked for. A different file with the
same name still gets "(2)". The preview and the rehearsal model the same
thing. Tested: file, folder, real collision, preview and rehearsal against
the real run, a later step seeing the new case, undo and rewind restoring
the original case. 500-plan rehearsal rerun (`--run-slow`): **6,480 of
6,480 steps matched, 500 of 500 trees, 0 preview disagreements** (230 s).

**A4. Rewind card wording (`Rewind cards: real step risk and "Needs a
click" wording`).** The badge shows the highest real risk of what the
rewind puts back, plus "Needs a click: a rewind is always confirmed with a
click[; a step it puts back is HIGH risk].". Display only: a golden test
pins `run_rewind`'s action hash and the engine decision (critical, ask) to
their values on `7d8faf0`.

### B4 results (2026-12-27)

Built on `feat/branch-b4` (from `feat/branch-b3`). Tests are in
`tests/test_branches_b4.py` (34 test functions, 59 cases with the
parametrized ones; fakes only, no model calls). The manual real-Groq run is
`tests/test_llm_branch_reliability.py` (marker `llm_reliability`, skipped
without `--real-groq`); its results are in `docs/reliability/b4_branch_runs.json`.

| # | Criterion | Result |
|---|---|---|
| 1 | Never by default | A normal bulk request makes exactly one model call with the unchanged R3.6 prompt (`SYSTEM_PROMPT`, first line `Request: ...`) and gets one card (tested byte for byte). Branches start only from the "Show me another way" button, or the user's own typed or spoken words matching a fixed phrase list (`bulk_intent.asks_for_options`, decided in code). Text that isn't the user's own (tainted, `untrusted_goal`, origin `agent` or a routine) never triggers: tested with each, and with a file whose name and content say "show me another way". |
| 2 | Ambiguity flags | `bulk_intent.ambiguity` raises exactly the two flags: two rules match the same files with different actions; a rule matches nothing while another rule's files would fit it equally. Six non-ambiguous shapes don't flag (tested). A flagged card only offers "There's another reasonable way: show it"; the second call is made only on the click (tested: one call, then two). |
| 3 | Branch request | One organiser call with the separate two-intent prompt (`BRANCH_SYSTEM_PROMPT`, `{"branches": [intent, intent]}`), each intent validated with the strict R3.6 schema. Only one valid gives one card with "Only one valid way was found."; the same file actions give one card with "Both ways give the same result."; none valid is the R3.6 failure, and a card that was showing stays as it was (tested with four bad replies). |
| 4 | Each branch | Expanded on the same listing snapshot (deterministic: twice the same steps, equal to `bulk_intent.expand`), then preview, blast radius and rehearsal per branch, each with its own digest. The branch card is always click-only (stricter than "click-only if either branch has a finding or an unchecked signal"); each column also says why its own card needs a click. |
| 5 | Choosing | Always a click: voice, typed and auto channels are refused, and the agent route returns 403 for voice. The choice puts the chosen branch's own card through the Boundary as `approve_plan` (or `approve_plan_click`), bound to its digest; the branch card's approval is used up and the other branch's steps leave the plan. Tested: choosing B runs only B (A's folders never appear, no A arguments in any approval); A's digest is refused for B; replaying a choice on a regenerated card is refused (old approval and old digest); a plain approval of the branch card is refused (400), and even one forced through the manager runs nothing (the `choose_branch` handler raises). |
| 6 | Cherry-pick | Ticking steps inside a branch before Choose narrows that branch's card through the B1 path; its blast radius and rehearsal are recomputed for the subset (tested: new digest, new rehearsal, the unticked step never runs). |
| 7 | Card | `card_view` kind `branches`: two columns on the Electron `PlanCard` (rule checkboxes, the resulting tree folded to folders with counts and expandable, counts, blast radius, rehearsal status, Choose), the differences in plain words ("Branch B also moves 4 .tmp files to Temp."), no raw JSON. The overlay shows one way at a time with a "Show way B / Show way A" switch; folder cards on both have "Show me another way". |
| 8 | Ledger and audit | `choose_branch` audit rows record `branches_shown` and `branch_chosen_a` / `branch_chosen_b` (enumerated fields, no paths). The discarded branch gets no approvals and no ledger action rows (tested through `ledger.timeline`). |
| 9 | Unchanged | `app/permission_engine.py` and `app/policy_floor.py` untouched; `ARK_ALLOW_*` defaults unchanged; the Execution Boundary is the only path to real effects. Default suite: 3201 passed, 67 skipped, 0 failed in three runs in a row (random order), no model calls. |

**Real-Groq run (manual, 10 calls, the cap).** "clean up the test folder and
show me two options", 5 runs on the 25-file folder and 5 on the 60-file
folder (the R3.6 folders), the production prompt, untouched between runs.
Every card was cancelled and every folder was unchanged.

| Folder | Run | Result | Intents differ | Both expanded | Steps (A / B) | Differences |
|---|---|---|---|---|---|---|
| 25 files | 1 | none valid (reply began as valid JSON but didn't parse whole) | – | – | – | – |
| 25 files | 2 | none valid (same) | – | – | – | – |
| 25 files | 3 | none valid (empty reply) | – | – | – | – |
| 25 files | 4 | both valid | yes | yes | 31 / 28 | 6 |
| 25 files | 5 | none valid (empty reply) | – | – | – | – |
| 60 files | 1 | both valid | yes | yes | 63 / 61 | 4 |
| 60 files | 2 | both valid | yes | yes | 67 / 68 | 7 |
| 60 files | 3 | both valid | yes | yes | 67 / 68 | 7 |
| 60 files | 4 | both valid | yes | yes | 67 / 68 | 6 |
| 60 files | 5 | both valid | yes | yes | 66 / 67 | 6 |

6 of 10 both valid, 0 one valid, 4 none. Every valid pair was genuinely
different and expanded. The split follows the model gateway's routing, not
the folder: the 25-file branch prompt (1,408 characters) is under
`LONG_INPUT_THRESHOLD` (2,000), so it goes to the fast tier
(`openai/gpt-oss-20b`); the 60-file prompt (2,875) goes to the strong tier
(`openai/gpt-oss-120b`). Fast tier 1 of 5, strong tier 5 of 5. Not changed
here (no more calls to measure it).

**Live check (real Electron window, scratch backend, scripted organiser,
`C:\ARK-shots\...`).** A folder-organising card, then a real click on "Show
me another way": the two-column card ("Two ways to organise ..."), with
"Branch B also moves 4 .tmp files to Temp." and "Branch A puts 3 .jpg files
in Pictures; branch B puts them in Photos.". A real click on "Choose B": the
task ran way B only (Documents, Photos, Temp; no Pictures folder), and the
audit has `branches_shown` then `branch_chosen_b`. Way B moves the .tmp files
instead of recycling them, so the real Recycle Bin wasn't touched. The demo
folders were removed and no rehearsal shadow was left.

Screenshots (`docs/screenshots/b4/`, clipped to the card or the overlay
window; Windows OCR finds no account name and no `Users` path):

- `b4_one_way_card.png`: the ordinary card with "Show me another way".
- `b4_branch_card.png`, `b4_branch_card_trees_open.png`: the two-column card, folded and with every folder opened.
- `b4_overlay_way_a.png`, `b4_overlay_way_b.png`: the overlay, one way at a time, switched with "Show way B".

**Found while building it:**

- The phrase trigger first read the planning context, which has the request metadata (origin) stripped, so a phrase from origin `agent` could trigger. It now reads the full context (tested).
- The overlay's way-B column with the full rehearsal tree was taller than the screen; overlay columns show the folded "Afterwards" list and the rehearsal status line instead.

**Gaps:**

- Branch requests on short listings go to the fast tier and failed 4 of 5 times in the real run. Routing branch requests to the strong tier (or retrying an empty reply once, as R3.6 does for single intents) is the likely fix; neither is measured yet.
- The branch card is always click-only, even when neither branch has a finding (stricter than the spec's rule).
- A typed or spoken "show me another way" goes to the newest waiting folder card; with two folder cards waiting, the older one can't be named by voice.
