# Installing and updating components

Use PowerShell from the checkout with other jobs stopped. Follow [Start on Windows](../README.md#start-on-windows) to create the private workspace. Keep the existing settings when updating.

| Task | Command |
| --- | --- |
| New install or repeat full setup | `.\scripts\setup.ps1` |
| Update after `git pull --ff-only` | `.\scripts\upgrade.ps1` |
| Python environment only | `.\scripts\setup.ps1 -Core` |
| Python plus selected features | `.\scripts\setup.ps1 -Audio -Graphics` |
| Managed Windows camera tools only, plus Python | `.\scripts\setup.ps1 -Native` |
| Optional [SAM 2.1 Large masks](GRAPHICS.md#behind-one-person-experimental) and graphics | `.\scripts\setup.ps1 -Masks` |
| Offline inventory | `.\.venv\Scripts\sisucutai.exe doctor` |
| Local browser and 3D rendering proof | `.\.venv\Scripts\sisucutai.exe doctor --deep` |
| Online release comparison | `.\.venv\Scripts\sisucutai.exe doctor --updates` |

With no feature switches, setup includes audio, graphics and native tools. `-All` requests the same set. Use `-Masks` explicitly to install or refresh the separate, multi-GB segmentation environment. A narrower setup preserves other installed features. The upgrade wrapper runs full setup and then performs the [backed-up catalogue migration](DATABASE.md#update-an-existing-installation). Use `-Core` on the wrapper to skip optional installations or the CLI `upgrade` command for just the migration. A pull alone only updates tracked files.

Both scripts accept `-Config PATH`, `-Offline` and `-ReframeArchive PATH`. Offline mode skips release checks and uses locally cached packages, installed models and a supplied or previously installed native bundle. Missing inputs can still prevent installation. Stop and resolve installation errors before migrating. Setup never changes camera originals, service accounts or global settings.

## When an agent cannot run setup

The agent should first try the authorised installation in its own session. If its sandbox blocks the local package cache, network, browser or signed-in GitHub CLI, it should explain which step failed and give the editor the exact command to run. Use a normal PowerShell window under the account that owns the workspace. Keep sign-in prompts and tokens there. No administrator session or global permissions change is required for a normal workspace installation.

For example, for a checkout in `D:\pp\sisucutai` with its existing settings pointer, run the following command.

```powershell
& 'D:\pp\sisucutai\scripts\setup.ps1'
```

For a pending upgrade use `upgrade.ps1` instead. For a single feature use its setup flag. Include `-Config 'D:\video-work\settings.local.toml'` when the selected installation needs that configuration. An agent should substitute the actual checkout and configuration paths before providing the command. If the upgrade already created the catalogue backup and finished, retry only the failed component.

Tell the agent when the command completes. It should verify the same workspace with `doctor` and, for graphics, `doctor --deep`. If browser launch is still restricted, run that local check in the same terminal. Share just the failed step or status fields needed to diagnose it.

## What setup manages

- Python uses the checkout's [uv.lock](../uv.lock), including the audio extra on full installs. The audio model revisions and weight checksums are in [dependencies.toml](../dependencies.toml). Existing matching weights are reused. New model revisions use their own folders. Custom model locations remain explicit.
- Graphics uses [npm ci](https://docs.npmjs.com/cli/v11/commands/npm-ci/) with lifecycle scripts disabled and the [committed lock](../tools/hyperframes/package-lock.json). Each lock gets a separate folder under `tools/hyperframes/managed` in the data root. A failed install leaves existing folders intact. Matching legacy packages can still render older compositions. Node.js, npm and the local Chrome or Edge installation are prerequisites. For a private Windows runtime, extract the official Node.js 24 ZIP and set `node` under `[tools]` to the path of `node.exe` relative to the settings file. Setup uses the adjacent `npm.cmd`. Leave the setting unset to use `PATH`.
- On Windows x64, setup manages the native camera bundle when `tools.reframe360` is unset. The bundle contains reframe360, FFmpeg and FFprobe. Keep explicit tool paths only for tools you want to manage yourself. To opt in from a manual installation, keep the old directory and remove the three explicit paths from your private configuration. Run setup again.
- GPU drivers, service sign-ins, optional Ollama, fonts, [InQik LUTs](FINISHING.md#install-the-inqik-luts) and DaVinci Resolve stay under the editor's control. See [third-party notices](../THIRD_PARTY.md).

## Native updates and recovery

The [native pin](../dependencies.toml) identifies one tested commit of [the preferred fork](https://github.com/rippe77/reframe360/tree/local-render-speed), its build run, artifact ID and SHA-256. Full upgrade changes the managed build only when that pin changes. A different branch tip is a review candidate. The same version string can identify different builds.

Install [GitHub CLI](https://cli.github.com/) and sign in to github.com, or supply the complete outer `reframe360-windows-x86_64` ZIP from the exact Actions run. Read the run ID from the pin. [GitHub Actions downloads](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts) require access and can expire. Keep a private copy for future installs.

```powershell
.\scripts\setup.ps1 -Native -ReframeArchive D:\downloads\reframe360-windows-x86_64.zip
```

Setup verifies the archive before unpacking the inner Windows ZIP. It checks the native version, X4 and MAX interfaces, FFmpeg and FFprobe before switching `tools/reframe360/active.json` in the data root. If download or verification fails, the previous selection remains. To roll back, set explicit paths to all three binaries in the earlier commit folder. If an artifact expires and no verified copy is available, use an [external build](../USAGE.md#set-up-reframe360-on-windows) or publish an updated tested pin. Never substitute another ZIP under the old checksum.

## Routine checks

Normal editing, `projects`, `status` and plain `doctor` make no dependency update requests. The latter three report a local `maintenance.due` hint. The directing agent checks for updates when due, by default at the next session after 14 days or after one day if a source failed. This requires an active session. There is no scheduled service. The last report is stored under `tools/updates.json` in the private data root.

Online setup, upgrade and `doctor --updates` query the public fork, npm, PyPI, Hugging Face model revisions, the tested Node major and FFmpeg. These checks use public names only. Compare `available`, `review` and `unavailable`. Python releases outside declared ranges and new npm major versions need compatibility review. A published version may require a newer Python or a different platform. Unknown revisions and failed requests provide no evidence that an install is current.

## Maintaining the pins

Work in a development checkout. Review one component or a related group at a time. Examples for updating the Python lock and a graphics package follow. Replace the sample values with reviewed candidates.

```powershell
uv lock --upgrade-package numpy
npm install --prefix .\tools\hyperframes --package-lock-only --save-exact --ignore-scripts --no-audit --no-fund three@0.188.0
```

For the native fork, select a successful trusted build on the preferred branch and verify the full commit. Check the artifact metadata in GitHub Actions, including the archive digest. Review and update the version, commit, run, artifact and checksum together. Keep the repository and branch explicit. For model changes review the repository, revision, file list, licence and weight digest.

Run setup in a test workspace, `doctor --deep`, the [offline checks](../README.md#development) and relevant real camera or export tests. Compare output and report unverified hardware. Commit the reviewed manifests and locks together. Keep installed packages, browser caches, private paths, models and footage outside the checkout.
