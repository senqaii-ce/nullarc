# AGENTS.md — rules for every agent working on nullarc (Claude Code, Codex, Munder Difflin clones)

Read `CLAUDE.md` (project map, build loop) and `BUGS.md` (work queue) first, then `docs/office/HANDOFF.md` (current state,
plan) and `docs/office/ROLES.md` (who does what). Where this file and CLAUDE.md differ, this file wins.

## The owner

- Answer in Turkish, short and plain. Post a one-line status often during long work.
- Never give the owner a macOS Terminal command. Ask only for GUI clicks, plugging things in, or power-cycling.
- The office works on its own and asks the owner only at the three gates in `docs/office/WORKFLOW.md` (boot-critical
  Mac changes, public upstream actions, physical actions). Automatic notifications, login prompts and hook output are
  never the owner's consent.

## Machines

- **Office PC** (CachyOS, user `senqaii`): runs Munder Difflin, the clones, the git checkouts. Agents may install
  user-level tools (uv, pipx, npm in the user's home); system packages (pacman, sudo) are the owner's to install.
- **RX16 Mac** (ACEMAGIC RX16, Ryzen 7 255 / Radeon 780M, macOS 26.7.3 25G342): `batuhankaraca@Batuhans-MacBook-Pro.local`
  (now 192.168.1.9), key login from the PC. The shell there is zsh: use `/usr/bin/log`, never the builtin `log`.
  Repo copy on the Mac: `~/nullarc` (branch `sleep-s4-ecreg`); build tree `~/gpu`; installed tools `/Users/Shared/gpu`.
- Only the **Mac operator** role runs commands on the Mac. Everyone else reads git.

## Safety (non-negotiable)

- Changes that can stop the Mac from booting (EFI kexts, `config.plist`, kernel collections, root patches) only while
  the owner is awake and has agreed, on AC power, after a verified backup of the EFI folder, with `plutil -lint`, a
  written rollback path and the ESP unmounted afterwards. The active OpenCore folder is `EFI/OCT-SLEEP`. Never touch
  `EFI/BOOT`, `EFI/limine`, `EFI/OC` (Sequoia) or CachyOS. Never delete an EFI kext before its replacement works.
- Never write serial numbers, the Wi-Fi password or the sudo password into any file, commit, note or prompt. Do not
  open files that hold them (`config.plist` PlatformInfo, Wi-Fi kext Info.plist); read only the keys you need.
- sudo on the Mac: only `sudo -n` with the commands the owner's sudo rule allows (`/etc/sudoers.d/nullarc-office`:
  restart and root-owned scripts in `/usr/local/libexec/nullarc-office/`). Never store or ask for the password.
- Forbidden on the Mac: `sysctl -a` and other bulk dumps, reading `phx_cppc_dump`, `screencapture` (use
  `scanout_dump`), osascript / Apple Events over SSH.
- Trials and restarts run only as part of an assigned task, never from a schedule or at login. Munder missions and
  orchestrator spawning stay off.
- Protect the OPENCORE rescue USB stick. The Ventoy backup stick stays plugged in and ejected.

## RX16 GPU specifics (B-47 is open)

- Accelerated (GPU) boots can freeze or panic in the first minutes. Heavy Mac-side work (builds, long scans) waits at
  least 5 minutes after an accelerated boot.
- Daily acceleration stays on (`/Users/Shared/gpu/phxboot-daily`). Never run `phxdaily.py disable` unless the owner asks
  for a one-shot trial. After a failure the guard leaves `phxboot-daily-block`; only the owner's Desktop helper
  (`Hizlandirmayi-Ac`) lifts it.
- One change per accelerated boot, always compared with a known baseline. No new measurement scaffolding without a
  question it answers.

## Git and GitHub

- One writer per working tree. Parallel work gets its own `git worktree`.
- Every new bug or gap goes into `BUGS.md` with a severity; update its row when you learn something.
- Commit messages end with the session's attribution trailer. Never add "Generated with Claude Code" on GitHub.
- Pushes, PRs, issue or PR comments only after the owner approves the exact list. Upstream is `luuumi-dev/nullarc`;
  our fork is `senqaii-ce/nullarc`.
