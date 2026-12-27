# ARK desktop: manual test checklist

Things the automated tests can't cover: real keys, a real mic and real
rooms. Run on Windows with the venv set up. Tick each box and note what
happened. Timings are in `logs/assistant.jsonl` (set `ARK_ASSISTANT_DEBUG=1`
to see a one-line summary per turn), and errors are in `logs/ark.log`.

**Before you start**
- [ ] Close the Electron shell (or leave it running to test item 2).
- [ ] `ark doctor` shows OK for mic, speech model, wake word and language
      model. The backend shows a warning until ARK is running.
- [ ] Double-click `ark.cmd` (or run `ark`). Within about a minute a tray
      icon appears with a "Ready" toast. The tray tooltip says
      `all checks OK` or names the problem.

## 1. Physical hotkey
- [ ] Hold **Ctrl+Alt+Space**, say "what time is it", release. You hear a
      chime, the overlay shows your words, and ARK says the time. It
      should answer in about half a second after you let go.
- [ ] Tap the hotkey without speaking. ARK says "Sorry, I didn't catch
      that."
- [ ] Press the hotkey again while ARK is talking. Speech stops and it
      listens.

## 2. Electron window (history and settings)
- [ ] Build the console once: `npm run build` in `frontend/`.
- [ ] With ARK **not** running, start `npm run electron`. The window says
      **Start ARK first**. Click **Start ARK**: it changes to "Starting ARK...",
      the tray icon appears, and the window loads the console by itself.
- [ ] With ARK running, start `npm run electron`. Its console prints
      "attached to the ARK backend on port …" and "push-to-talk hotkey
      released". Task Manager shows only one `uvicorn` backend (no port
      8000). Ctrl+Alt+Space still goes to the tray assistant.
- [ ] Say "set volume to 30". The same request shows in the window's
      **Waiting for your approval** panel. Click Approve there: the volume
      changes, the overlay card disappears, and ARK says the result.
- [ ] Quit ARK from the tray. The window goes back to **Start ARK first**
      and Electron prints "push-to-talk hotkey restored".
- [ ] Close the terminal running `npm run electron` (or end `node.exe
      electron/run.js` in Task Manager). Within a few seconds no
      `electron.exe` is left.

## 2b. Startup time
- [ ] From double-clicking `ark.cmd` to the tray "Ready" toast: ___ s
      (target under 10 s). `logsrk.log` has `[startup]` lines for each stage.
- [ ] Right after the toast, ask a document question. ARK says "One moment,
      still loading", then answers.
- [ ] End the backend in Task Manager. It's back ("ARK backend is back.")
      in under 10 s.

## 3. Real microphone
- [ ] Ask "what is the capital of France". You get a spoken answer of at
      most two sentences, and the overlay shows the full text.
- [ ] Ask something with a long answer ("explain how a rainbow forms").
      The spoken version is short and ends with "Details are on screen."
      if it was cut; the overlay has the whole answer.

## 4. Wake word, quiet room
- [ ] Say "hey jarvis", pause, "what time is it". Chime, "Listening", then
      the answer. Recording stops by itself shortly after you stop talking.
- [ ] Talk normally near the PC for 5 minutes without the wake word. Count
      false wakes (`"event": "wake"` lines in `logs/assistant.jsonl`): ___
- [ ] Tray, untick **Wake word**. "hey jarvis" does nothing; the hotkey
      still works.

## 5. Wake word with background music
- [ ] Play music at normal volume. Say "hey jarvis" 10 times from where you
      normally sit. It woke ___/10 times.
- [ ] Leave music playing for 10 minutes without speaking. False wakes: ___
- [ ] If it's too sensitive or too deaf, try `wake_threshold` 0.6 or 0.4
      in the settings and repeat.

## 6. Timer fires
- [ ] "Set a timer for one minute." ARK says "Start a 1 minute timer? Say
      yes or tap confirm." Say "yes".
- [ ] After a minute you get a Windows toast **and** ARK says "Timer: 1
      minute is up."
- [ ] Say "set a timer for one minute", then "cancel". ARK says "Okay,
      cancelled." and nothing fires.

## 7. Watched-folder search
- [ ] Put a text file containing the word "invoice" in a folder listed in
      `config/watched_dirs.json`.
- [ ] Ask "search my files for invoice". After you approve, it names the
      file.
- [ ] Ask a question about that file ("search my files for invoice and
      tell me the total"). The answer comes from the file.
- [ ] A file outside the watched folders is never found.

## 8. Approval by click
- [ ] "Set volume to 30." The overlay card shows the tool, MEDIUM/LOW
      colour and `{"percent": 30}`. Click **Approve**. The volume changes
      and ARK confirms.
- [ ] Repeat and click **Deny**. Nothing changes; ARK says it won't.

## 9. "Yes" is ignored for CRITICAL
- [ ] Make Notepad go through the CRITICAL tool: quit ARK, remove the
      `notepad` entry from `config/known_apps.json` (keep a copy), and start
      ARK again. Notepad is still in `config/launchable_apps.json`, so "open
      notepad" now plans `launch_application` (CRITICAL).
- [ ] Say "open notepad". ARK says "Open Notepad? Please confirm on screen."
- [ ] Say "yes". Nothing opens and ARK repeats "Please confirm on screen."
- [ ] Click **Approve** on the card. Now it opens.
- [ ] Restore the `notepad` entry in `config/known_apps.json` and restart
      ARK. Now "open notepad" (known app, LOW) says "Open Notepad? Say yes
      or tap confirm.", and a spoken "yes" opens it.

## 10. Delete is refused
- [ ] "Delete the file test.txt in my sandbox." ARK says it can't, that
      deleting isn't allowed by the safety policy. No card appears and
      nothing is deleted.

## 11. Crash recovery
- [ ] In Task Manager, end the `python.exe` whose command line contains
      `uvicorn api.main:app` (the backend). Within a few seconds you get a
      toast: "ARK backend stopped … Restarting in 1 s.", then "ARK backend
      is back." about 30–60 s later.
- [ ] While it's down, hold the hotkey and ask something. ARK says "I
      can't reach ARK's engine right now…" (not silence).
- [ ] End the backend 4 times within a minute. After the third restart ARK
      says it "couldn't restart" and the toast says it gave up.
- [ ] Unplug or disable the mic while the wake word is on. You get a
      "Microphone problem" toast; after repeated failures ARK says the wake
      word stopped and the hotkey still works.
- [ ] End the launcher's own `pythonw.exe`/`python.exe` (`-m ark`). The
      backend disappears too (no `uvicorn` left in Task Manager).

## 12. Quit
- [ ] Tray, **Quit**. The tray icon, overlay and backend all go away;
      `%USERPROFILE%\.ark\assistant.lock` is removed.

## 13. Installer (ideally on a second Windows account)
- [ ] Run `ARK-Setup-<version>.exe`. SmartScreen warns (unsigned): **More
      info → Run anyway**. No administrator prompt appears.
- [ ] Leave "Start ARK when I sign in" unticked. Finish with "Start ARK now".
- [ ] First start: the download window shows progress (about 320 MB). Pull
      the network cable halfway: you get a clear "no internet" message.
      Start ARK again: it **resumes** rather than starting over.
- [ ] After the download, the tray appears and the first-run wizard opens in
      the ARK window.
- [ ] Start menu has ARK, ARK settings and history, and Uninstall ARK.
- [ ] Sign out and back in: ARK does **not** start (option was off). Re-run
      the installer with the option ticked: now it does.

## 14. First-run wizard and Settings
- [ ] Mic step: the level bar moves when you talk.
- [ ] Wake word step: "Test the wake word", say "hey jarvis" → "Heard it".
- [ ] Folders step starts empty. Adding `C:\Windows` is refused; adding a
      normal Documents folder works.
- [ ] Model step: paste a Groq key. It is not shown again. Open Credential
      Manager → Windows Credentials: an entry for `ARK` exists. Search
      `%LOCALAPPDATA%\ARK` and `%USERPROFILE%\.ark` for the key text: no hits.
- [ ] Safety step shows: "ARK asks before acting; dangerous actions need a
      click; deletes are refused." The sample command answers with the time.
- [ ] Settings: change the hotkey to ctrl+alt+a and save. Within a few
      seconds the new hotkey works and the old one doesn't.
- [ ] Settings → Voice: change the speed. The next reply uses it.
- [ ] Settings → Safety: the policy table can't be edited.
- [ ] Settings → Privacy → Export diagnostics. Open the zip: no
      transcripts, no key, no document text. Tick "include full logs" and
      export again: logs are added, still without the key.
- [ ] Settings → Privacy → Clear all data (type CLEAR). Restart ARK: the
      wizard appears again and the Groq key is gone from Credential Manager.

## 15. Uninstall
- [ ] Windows Settings → Apps → ARK → Uninstall. Answer **No** to "Also
      delete your ARK data?": `%LOCALAPPDATA%\ARK\python`, `window` and
      `models` are gone, while `app\logs` and `%USERPROFILE%\.ark` remain.
- [ ] Reinstall, then uninstall answering **Yes**: `%LOCALAPPDATA%\ARK`,
      `%USERPROFILE%\.ark` and the Credential Manager entry are all gone.
- [ ] Uninstall while ARK is running: ARK is stopped first and the uninstall
      completes.

**Notes / problems found:**

| # | What happened | Expected |
|---|---|---|
| | | |
