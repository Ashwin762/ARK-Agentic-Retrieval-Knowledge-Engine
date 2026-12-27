# Proposal: packaging ARK as a Windows installer (P2)

**Goal:** one `ARK-Setup.exe` a normal user double-clicks. Per-user install,
no admin rights, installed to `%LOCALAPPDATA%\ARK`, Start-menu shortcut,
optional "Start ARK when I sign in", clean uninstall that asks before
deleting user data. Models are downloaded on first run, not bundled.
Unsigned for now.

## What has to ship

| Part | Uncompressed | Notes |
|---|---|---|
| Python 3.14 runtime (incl. tkinter for the tray overlay) | ~180 MB | |
| Python packages for `requirements.txt` | ~1.8 GB in P2; **964 MB since P2.5** | P2.5 removed torch/transformers: embeddings and re-ranking run on ONNX Runtime |
| Electron runtime (settings/history window) | ~270 MB | |
| ARK code + built console | ~20 MB | |
| **Models** (first run, not bundled) | ~335 MB download | Whisper base.en, MiniLM embeddings, MiniLM cross-encoder, openWakeWord |

## Options

### Python side

| | PyInstaller (one-folder) | **Bundled runtime + site-packages (recommended)** | Embeddable Python zip |
|---|---|---|---|
| How | freezes `python -m ark` + backend into an exe + `_internal/` | copies a normal CPython install and only the packages `requirements.txt` needs | python.org embeddable zip + pip install into it |
| torch / ctranslate2 / onnxruntime / faiss | needs per-package hooks; torch is the classic breakage source | works as in dev: same files, same layout | works |
| tkinter (tray overlay) | bundled by hook | included (it's part of the install) | **not included** in the embeddable zip; would need copying by hand |
| Size | about the same (it still ships torch) | about the same | about the same |
| Debuggability | harder (frozen imports) | identical to dev; `python -m ark doctor` works in place | identical |
| Risk | high with this dependency set | low | medium (tkinter, `._pth` paths) |

PyInstaller doesn't save space here, because torch dominates either way, and it
adds the most failure modes. The bundled runtime runs exactly the code we test.

### Window (Electron)

- **electron-builder:** full-featured, but it's another large toolchain,
  downloads its own NSIS, and would want to own the whole installer.
- **Recommended: ship the Electron runtime already in `node_modules/electron/dist`**
  with ARK's window code in `resources\app` (Electron's standard app
  layout). No extra tool needed. The exe stays named `electron.exe` with
  Electron's icon until a signing/branding step runs (rcedit) — cosmetic only.

### Installer

| | **NSIS (recommended)** | Inno Setup | MSIX |
|---|---|---|---|
| Per-user, no admin | `RequestExecutionLevel user` | yes | yes |
| Toolchain | one portable `makensis.exe`, no install | needs its installer (admin) | needs signing to install at all |
| Custom "ask before deleting data" | easy | easy | limited |
| Unsigned | works, with a SmartScreen warning | same | **won't install unsigned** |

## Recommendation

Bundled CPython runtime plus the exact package closure of `requirements.txt`,
plus the Electron runtime, in one NSIS installer with LZMA compression.
`installer/build_installer.py` stages everything and calls `makensis`.
`--ci` builds a small installer from a stub payload (no Python packages, no
Electron), to prove the build script and installer script work in CI.

**Measured staged size:** 2,021 MB in P2, **1,325 MB in P2.5** (torch,
transformers, sentence-transformers and sympy gone; 128 packages and 13,905
files instead of 144 and 31,632). The installer size is in the build report.

**Ways to shrink it further** (not done):
- ~~Swap sentence-transformers/torch for ONNX~~: done in P2.5
  (`app/onnx_models.py`, retrieval metrics unchanged on the benchmark).
- Make Playwright (browser automation, opt-in) and Google client libraries
  optional components.

## Layout on disk

```
%LOCALAPPDATA%\ARK\
  python\          CPython runtime + Lib\site-packages        (app files)
  app\             api\, app\, ark\, config defaults, frontend\dist  (app files)
  app\logs\, app\vector_store\, app\data\, app\uploads\, app\config\*.json edits  (user data)
  window\          Electron runtime; resources\app = window code (app files)
  models\          downloaded on first run                    (app files, re-downloadable)
  ARK.cmd, uninstall.exe
%USERPROFILE%\.ark\  settings, assistant.json, runtime files    (user data)
Windows Credential Manager: Groq key, Google token              (user data)
```

Uninstall always removes app files and shortcuts. It asks once ("Also
delete your ARK data?") before removing user data: `%USERPROFILE%\.ark`,
logs, document indexes, notes and reminders, and ARK's saved credentials.

## First run: models

On first start the launcher checks `models\` against a manifest of
(URL at a pinned revision, size, SHA-256):

- shows a small progress window;
- resumes partial downloads (`.part` + HTTP Range);
- verifies each checksum, deletes and retries a bad file once, then stops
  with a clear message;
- with no internet: "ARK needs to download its speech and search models once
  (~335 MB). Connect to the internet and start ARK again." Nothing half-works.

Once downloaded, ARK runs fully offline (`HF_HUB_OFFLINE=1`, explicit local
model paths).

## Code signing (not done yet)

Unsigned, Windows SmartScreen shows **"Windows protected your PC —
Microsoft Defender SmartScreen prevented an unrecognized app from
starting."** Users must click **More info → Run anyway**. Some antivirus
products may also flag an unsigned installer that unpacks a Python runtime.

To sign:
1. A code-signing certificate:
   - **OV** (cheaper; SmartScreen trust builds up over downloads), or
   - **EV**, or **Azure Trusted Signing**, which builds reputation fastest.
   Since 2023 private keys must live in an HSM or token, or in Azure
   Trusted Signing.
2. Sign the binaries ARK ships with `signtool sign /fd SHA256 /tr <timestamp
   URL> /td SHA256` before packaging: `window\electron.exe` (after
   renaming and re-iconing it with rcedit), the installer, and the
   uninstaller (NSIS `!uninstfinalize`).
3. Python's own `python.exe`/`pythonw.exe` are already signed by the PSF.
4. Add the signing step to `installer/build_installer.py` behind
   `--sign <cert>` and keep the unsigned `--ci` path for CI.
