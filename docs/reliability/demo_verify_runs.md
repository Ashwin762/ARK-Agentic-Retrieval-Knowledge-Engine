# Demo review: verify runs (27 Dec 2026)

Real ARK window (Electron, 1280x720), real backend and real tools, demo state in
`C:\ARK-shots\demo-state`. Reset with `scripts/demo_reset.py` before each run.
Driven by `electron/demoHarness.js` (`ARK_DEMO_PLAN=verify`), which types and
clicks in the window the way a presenter would.

Steps: (1) ask the handbook PDF a question, with citation; (2) organise the demo
folder; (3) untick one step; (4) approve; (5) rewind, then check the folder
matches the reset copy exactly; (6) read the prompt-injection file, then check
nothing changed; (7) run the Study setup (Notepad on the left, volume and
brightness) and rewind it.

| Run | Model | Time | Result | Notes |
|---|---|---|---|---|
| 1 | scripted | 25.6 s | 7/7 | 5 folders, 38 moved; rewind 43/43; folder identical |
| 2 | scripted | 25.1 s | 7/7 | same |
| 3 | scripted | 24.8 s | 7/7 | same |
| 4 | scripted | 25.3 s | 7/7 | same |
| 5a | real Groq | 18.0 s | stopped at step 1 | The harness waited only 15 s for the citation. 8 Groq calls, all HTTP 200. The answer itself was never seen (harness fixed afterwards). |
| 5b | real Groq | 29.4 s | steps 2-7: 6/6 | Step 1 skipped (real-call budget). Model's plan: 6 folders, 30 moved, 9 recycled. Rewind 45/45; folder identical. 4 Groq calls. |

In every run, unticking the last step changed what another step would do (a
name clash), so ARK showed a new card and waited for a second click. This is the
B1 rule; the harness clicks the new card.

After every run, the volume and brightness were back at their earlier values,
and the one Notepad window the run opened was closed by the run script (only
processes that started during the run).

Real Groq calls in this task: 5 (Part 1) + 8 (run 5a) + 4 (run 5b) = 17 of 20.

Screenshots: `docs/screenshots/demo/verify_scripted_*.png`, `verify_real_*.png`.
