# Blast radius seeded corpus (branch B2)

`cases.json` holds 120 scenarios with ground truth for the five finding
detectors in `app/blast_radius.py`. `tests/test_blast_radius_b2.py` builds
each one for real in a temp folder and runs the real detector on it:

- real `.lnk` files, written in the documented Shell Link format (local,
  relative-only, UNC and environment-variable forms), one corrupt file, and
  real shortcuts made by Windows itself (`WScript.Shell`; Windows only);
- real files held open by helper processes, with and without
  `FILE_SHARE_DELETE` (Windows only; Restart Manager);
- real git repos: tracked, staged, untracked and ignored files, a nested
  repo and a submodule (needs `git`);
- fake cloud-sync roots (`OneDrive`, `Dropbox`) and profile roots inside
  the case's folder, real protected paths (`C:\Windows`, `~\.ark`,
  `C:\Program Files`; only their names are checked, nothing is touched);
- a fake Recycle Bin quota per case.

| Detector | Cases |
|---|---|
| shortcuts | 30 |
| open_files | 20 |
| git | 25 |
| irreversible | 20 |
| sensitive | 25 |

## Case format

- `plan`: the steps, as card rows would show them: `move`, `rename`,
  `recycle`, `copy`, `create_file`, `create_dir`, `close`, `unpreviewable`,
  `window`; `refused: true` marks a step the preview refused.
- Paths are relative to the case's own folder. `@held/` is the folder of
  files held open by the helpers, `@git/` the shared repos, `@sys/` a real
  system path (never touched), and `\\server\share\...` a literal UNC path.
- `files`: files to create (path: size). `links`: shortcuts to write
  (`at`, `target`, `form`). `quota`: the Recycle Bin quota for the case.
- Ground truth: `expect` (does this detector report a finding), plus
  `expect_steps`, `expect_count`, `expect_apps` (holding processes),
  `expect_git` (tracked / untracked / ignored counts) and `expect_kinds`.
