# Testing the ARK installer in Windows Sandbox

Windows Sandbox gives you a clean, throwaway Windows each time you open it:
no Python, no ARK files, no saved keys. That makes it a realistic "new
user's PC" for `ARK-Setup-<version>.exe`. Closing the Sandbox deletes
everything in it. A normal VM (Hyper-V, VirtualBox) works the same way;
see the end.

Expect about 45–60 minutes, most of it the install and the one-time model
download (~320 MB). Tick each box and note anything unexpected in the table
at the bottom.

## 0. One-time setup on your PC

- [ ] Windows 11 **Pro**, Enterprise or Education (Home has no Sandbox).
- [ ] Enable it once (needs admin, then a restart): Start → "Turn Windows
      features on or off" → tick **Windows Sandbox** → OK → restart.
- [ ] Put the installer in its own folder, for example
      `C:\ARK-test\ARK-Setup-0.2.0.exe`.
- [ ] Save this as `C:\ARK-test\ARK.wsb`. It maps the folder read-only and
      turns the microphone on (Sandbox has the network on by default, which
      the model download needs):

```xml
<Configuration>
  <MappedFolders>
    <MappedFolder>
      <HostFolder>C:\ARK-test</HostFolder>
      <SandboxFolder>C:\Users\WDAGUtilityAccount\Desktop\ARK-test</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
  </MappedFolders>
  <AudioInput>Enable</AudioInput>
  <Networking>Enable</Networking>
  <MemoryInMB>8192</MemoryInMB>
</Configuration>
```

- [ ] Double-click `ARK.wsb`. A Sandbox window opens with `ARK-test` on its
      desktop. Everything below happens **inside** the Sandbox.

## 1. Install

- [ ] Double-click `ARK-test\ARK-Setup-0.2.0.exe`.
- [ ] SmartScreen says "Windows protected your PC" (the installer isn't
      signed yet). Click **More info → Run anyway**.
- [ ] **No** administrator (UAC) prompt appears.
- [ ] Welcome page mentions the one-time ~320 MB download and the safety
      line. Install folder is `C:\Users\WDAGUtilityAccount\AppData\Local\ARK`.
- [ ] Components: "Start ARK when I sign in" is **unticked** by default.
      Leave it.
- [ ] Install finishes. Note how long it took: ___ min.
- [ ] Start menu → ARK folder has **ARK**, **ARK settings and history**,
      **Uninstall ARK**.
- [ ] Settings → Apps → Installed apps lists **ARK** (version 0.2.0).

## 2. First start and model download

- [ ] On the last installer page keep "Start ARK now" ticked → Finish.
- [ ] A small "ARK - first-time setup" window shows a progress bar counting
      up to about 320 MB. Note the time: ___ min.
- [ ] **Resume:** while it's downloading, turn networking off (in the
      Sandbox: Settings → Network → Airplane mode, or disconnect the host
      Wi-Fi for a moment). ARK shows "ARK can't download its models … no
      internet connection". Turn the network back on, start **ARK** from the
      Start menu again: the bar continues from where it stopped, not from 0.
- [ ] When the download ends, a tray icon appears (bottom right; it may be
      hidden behind the ^ arrow) with a "Ready" notification.
- [ ] Note the time from the progress window closing to the tray icon:
      ___ s (target under 10 s).

## 3. First-run wizard

Open **ARK settings and history** from the Start menu if the wizard isn't
already showing.

- [ ] **Microphone:** "Test microphone", talk. The bar moves. (If it never
      moves, check `<AudioInput>Enable</AudioInput>` and the host's mic
      privacy settings: Sandbox uses the host microphone.)
- [ ] **Wake word:** leave it on, "Test the wake word", say "hey jarvis" →
      "Heard it".
- [ ] **Folders:** the list starts empty. Type `C:\Windows` and Add: it's
      refused. Create `C:\Users\WDAGUtilityAccount\Documents\ark-docs`,
      put a text file containing "invoice total 42" in it, and add that
      folder: it's accepted.
- [ ] **Language model:** paste your Groq key → "Key saved securely." The key
      is not shown again. (Or pick Ollama if it's installed in the Sandbox.)
- [ ] **Google:** shows that it's off unless enabled; click Skip.
- [ ] **Safety:** shows "ARK asks before acting; dangerous actions need a
      click; deletes are refused."
- [ ] **Try it:** "Ask 'what time is it?'" → ARK answers with the time.
      Finish.

Check the key really isn't in a file:

```powershell
Get-ChildItem $env:LOCALAPPDATA\ARK, $env:USERPROFILE\.ark -Recurse -File -ErrorAction SilentlyContinue |
  Select-String -Pattern 'gsk_' -List | Select-Object Path
```

- [ ] No results. Start → "Credential Manager" → Windows Credentials lists an
      **ARK** entry.

## 4. Sample commands (voice)

Hold **Ctrl+Alt+Space** while speaking, or say "hey jarvis" first.

- [ ] "What time is it?": spoken answer within about a second.
- [ ] "Set a timer for one minute" → "Start a 1 minute timer? Say yes or tap
      confirm." → say "yes". A minute later: Windows notification **and**
      ARK says "Timer: 1 minute is up."
- [ ] "Search my files for invoice" → approve → it names your text file.
- [ ] "Open notepad" → "Open Notepad? Say yes or tap confirm." → "yes" →
      Notepad opens.
- [ ] "Set volume to 30", then say "cancel" → "Okay, cancelled." and nothing
      changes.
- [ ] "Delete the file test.txt in my sandbox" → ARK refuses (deleting isn't
      allowed). No approval card.
- [ ] Open **ARK settings and history** → Settings → Safety: the policy table
      is read-only.
- [ ] Settings → Privacy → **Export diagnostics**: open the zip. No
      transcripts, no `gsk_` key, no file contents.

## 5. Uninstall, keeping your data

- [ ] Start → ARK → **Uninstall ARK** (or Settings → Apps → ARK →
      Uninstall). ARK closes by itself if it was running.
- [ ] "Also delete your ARK data?" → **No**.
- [ ] Check:

```powershell
Test-Path $env:LOCALAPPDATA\ARK\python, $env:LOCALAPPDATA\ARK\window, $env:LOCALAPPDATA\ARK\models   # all False
Test-Path $env:LOCALAPPDATA\ARK\app\logs, $env:USERPROFILE\.ark                                      # True, True
```

- [ ] Start menu ARK folder and the Apps entry are gone. The ARK entry is
      still in Credential Manager.

## 6. Reinstall, then uninstall removing your data

- [ ] Run the installer again. ARK starts **without** downloading the models
      again only if `models\` survived; it didn't (models are app files), so
      expect the download again. Your watched folder and settings are still
      there (no wizard, or the wizard pre-filled).
- [ ] Uninstall again, this time **Yes** to "Also delete your ARK data?".
- [ ] Check:

```powershell
Test-Path $env:LOCALAPPDATA\ARK, $env:USERPROFILE\.ark      # False, False
```

- [ ] Credential Manager no longer has an **ARK** entry.

## 7. Start ARK when I sign in (optional)

- [ ] Reinstall with "Start ARK when I sign in" ticked. In the Sandbox, sign
      out isn't available, so check the setting instead:
      `Get-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Run | Select-Object ARK`
      shows the ARK command.

## Using a VM instead

Any Windows 10/11 VM works: snapshot it before step 1, give it a
microphone (Hyper-V: Enhanced session → Local resources → Audio → record),
copy the installer in, and follow steps 1–7. With a VM you can also really
sign out and back in for step 7. Restore the snapshot afterwards.

## Results

| Step | Pass/Fail | Notes (times, messages, anything odd) |
|---|---|---|
| 1 Install | | |
| 2 Download + resume | | |
| 2 Time to tray | | |
| 3 Wizard | | |
| 4 Voice commands | | |
| 5 Uninstall keep data | | |
| 6 Uninstall remove data | | |
| 7 Sign-in start | | |
