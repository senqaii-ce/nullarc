# Handoff — 2026-11-29 (from the Claude session that ran on the Mac)

## Where things stand

- **Goal**: an accelerated (GPU) macOS desktop on the RX16 that is usable every day: 3 sessions of 2 h each on one build.
- **Not there yet.** B-47 (BUGS.md) is open: accelerated boots freeze or panic, mostly in the first 1–10 minutes.
  Evidence of 28–29 Nov (all in the B-47 row):
  - BA9D2640: GPU hang ~72 s after boot (known-good 25 Nov builds, SMU metrics polling on).
  - ED3C340F: polling off (`phx_pm_ms=0`), 16 min clean, ended by the guard on a Bluetooth page-in error (B-65).
  - 01117F53: polling off, kernel panic at 93 s (`_compute_averages` page fault, same kernel text page as 874DDE62).
  - 60AA4BB1: polling off, no agent in Terminal for the first 5 min: ~50 min clean incl. a Geekbench CPU run.
  - 911F135D: daily mode, froze ~10.5 min after boot (no panic report).
- **14–15 Nov reboot audit.** No recorded restart can be attributed to the old four-minute `full.sh` timer. The 12:08 and
  13:38 CET shutdowns on 14 Nov lack a record of which process requested them. Test B used a separate helper. Three panic
  reports show shutdown had not started, and a hardware watchdog reset recurred on b61 after timer removal. B-47 stays S1
  and open. The PR 1 trial can proceed through its existing checks without further historical log collection. [RX16 trial records](../rx16-dma-safety-2026-11-15.md)
- **Strongest untested suspect**: GFX clock gating (`debug.phx_pm_cg`, default on since PhxBringup build 44, 13 Nov).
  The RX16 ran hours clean on 13 Nov; resets began 14 Nov. Clock gating was on in every trial since. Upstream main has
  no clock gating, so running upstream builds tests it too.
- **Agent start at login** correlates with the startup failures (BUGS.md B-47). The office now runs on the PC.
- **Installed on the Mac now**: PhxBringup 93DC2ED8 (EFI), PhxAccel D2158575, plugin 2CA863F6 (the 25 Nov set),
  boot tools from package `~/rx16-build/out/rx16-pm0-20261128` (polling off). Daily mode on, currently blocked after
  911F135D: next boots are GPU-off until the owner double-clicks `Hizlandirmayi-Ac` on the Desktop.
- **Wi-Fi/Bluetooth**: ForbiddenItlwm 0.7.0-alpha.4 + BTLEAdvFixup 0.9.8 replaced AirportItlwm/IntelBTPatcher on the
  EFI on 28 Nov (backup `~/rx16-build/out/efi-backup-fitlwm-20261128` on the Mac). Works: Wi-Fi, AirDrop listener,
  Bluetooth. BTLEAdvFixup is also expected to stop B-65 (BlueToolFixup's bluetoothd patch failing the page-in check).

## Decision: back to upstream

The owner decided to stop carrying our fork (220 commits since 9 Nov, none upstreamed) and to work from
`upstream/main` (`luuumi-dev/nullarc`), opening PRs only for changes that are proven necessary.
Codex's review of every change area is in `docs/office/upstream-review-2026-11-29.md`.

## PR plan (from that review; each is its own branch on upstream/main)

1. **mesboot layout (needed before upstream builds run on the RX16).** Upstream `tools/phxctl/mesboot.c` hard-codes
   `FB_PA 0x6A0000000`, `VRAM_MC`, the system aperture and two fault-default pages (`0x006a0f9f`, `0x0000a23c`, the
   latter a random RAM page copied from a Linux trace). Read `phx-fb-mc-base`, `phx-fb-phys`, `phx-fb-size` from
   PhxBringup's registry (upstream's own `bringup5.sh` already does for PSP), derive the GART PTEs/root, aperture and an
   owned zeroed default page in the carve-out, stop on an unacknowledged GART invalidation. Source: our `d58c3bd`
   (+ test `tests/phxbringup/test_mesboot_layout.py`). Started on the Mac in worktree `~/nullarc-upstream`, branch
   `rx16-mesboot-layout` (no commits yet). Pick the default page inside mesboot's own range (e.g. the gap between
   the GART table end 0x2440000 and KIQ ring 0x2500000) and have the reviewer confirm nothing else uses it.
2. **B-55 nmplugin surface keep fix** (our `8ae1142`, keepprobe), ported to upstream's string keys.
3. **#19** cache entry temp+rename; **#17** per-client GPU budgets (with `f39aa39` ordering, atomic global cap).
4. **GPUVM contract fixes**: leaf PTE write bit / explicit UC / system memory NC (`505c9bc`, `30a58ac`, `4a94ebd`);
   `EMIT_MEM_SYNC` (`950656b`); single-VMID TLB request with ACK check (`0b1ea2a` part).
5. **#14 narrowed to mesboot** (`61a2226`, `ed747f7`, `ae5a464`): the CP-stuck-busy idle fix without clock gating/GFXOFF.
6. **Hibernation**: support QiRanChenk's #20 (our sleeppolicy, EC `_REG`, phxwake commits are in it).
- Retire: #18 and #22 (already upstream). Keep #21 (PhxCPPC) as an independent, optional PR.
- Drop: flight recorder, kernel text guard, hang watchdog, phxguard/phxdaily/recorder, the GPU panel copy rework,
  trial packages, Codex WIP branch `codex-wip-20261128`.

## Next steps (in order)

1. PR 1 (mesboot layout): a first commit exists on the PC, `525bebb` "fix: derive mesboot GART layout from
   PhxBringup's carve-out" (made by the first PR agent, now on branch `rx16-mesboot-layout` in `~/nullarc-pr`).
   Reviewer reviews it against this section's PR 1 description (dummy page offset, aperture, ACK check, tests).
2. Mac operator: build upstream main + PR 1 on the Mac, prepare an install package with the current set kept as
   rollback; install on a GPU-off boot with the owner's yes; then one accelerated trial (no heavy work for 5 min).
3. If upstream holds on the RX16: add PRs 2–6 one at a time, one accelerated trial each.

## Open decisions for the owner

- Remove `/etc/sudoers.d/rx16-gpu-tests` on the Mac (left from the 15 Nov test runs): it lets the user run a
  user-writable Python script as root without a password, i.e. passwordless root. Restart is covered by the new
  `nullarc-office` rule. Needs the owner's sudo once (gate); keep a copy before deleting.

- How the Mac operator gets sudo over SSH without storing the password (the owner types it per session).
- Whether to keep PhxSleepPolicy/hibernation during the upstream trial (upstream PhxBringup has no wake support yet).
