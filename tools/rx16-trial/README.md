# RX16 b34 single-boot trial for the Mac operator

This local profile uses MOS-1 candidate `2e7df0d`. Use it after that SHA and this
profile are accepted and the owner approves the verified backup, installation
and rollback. A changed candidate SHA requires preparing and reviewing the
profile with that SHA. The software may fail to recover a hard hang.

## Exact changes for gate 1

| Target | Change |
| --- | --- |
| `/Library/NullarcTrial/` | New root-owned package. Install `trial.py`, `layout.py`, a completed `manifest.json`, the rendered `bringup5.sh`, matched `phxctl/{phxctl,mesboot}` and the firmware files enumerated in the manifest. |
| `/Library/LaunchDaemons/local.nullarc.pr1-trial.plist` | New root-owned job, RunAtLoad enabled and KeepAlive disabled. |
| `/Library/LaunchDaemons/local.nullarc.pr1-trial.timer.plist` | New root-owned independent timer job, started on demand and KeepAlive disabled. |
| `/private/var/db/nullarc-pr1-trial/` | New root-only state and logs. Contains rollback, verification, request, consumed attempt, timer/session/return records, lock files, run/timer logs and firmware staging log. Retain it with the trial evidence. |
| `/Library/GPUBundles/nvmtl-allow.txt` | Back up bytes and ownership/mode. The trial allows built-in probes and adds only `!WindowServer` after panel checks. Restore the original file or absence. |
| `phxfb-boot` in NVRAM | Arm once from the verified GPU-off boot. PhxAMDFB consumes it at attach. Launcher deletes any remaining arming, forces a sync and confirms absence before GPU access and reboot. |
| launchd system domain | Persistently disable and then boot out `local.phxboot`, `local.phxguard`, and `local.phxwake`. The fork's wake helper can write NVRAM. Record the original disabled and loaded states, then enable and bootstrap the two new jobs. Disable and boot out both trial jobs for rollback. Restore the old jobs' recorded states. |

Both `/Users/Shared/gpu/phxboot-off` and `phxboot-daily-block` must exist
before installation and trial startup. Preserve both markers,
`phxboot-daily`, and the original daemon plists and scripts. Refuse
stale launch tokens, guard arming and running launchers or shutdown. Inventory
any site-specific recorder or helper that can arm the GPU before installing.
Isolate an applicable writer and record its original state as part of gate 1.

The boot-critical backup and install are the Mac operator's separate gate 1
procedure. Record the active `EFI/OCT-SLEEP` path, changed kexts and
`config.plist` if needed, `/Library/Extensions/PhxAccel.kext`,
`/Library/KernelCollections/AuxiliaryKernelExtensions.kc`, both actual
Metal plugin/runtime targets under
`/System/Library/CoreServices/CoreTypes.bundle/Contents/Library/PhxGPU/`,
their `/Library/GPUBundles` links, and all changed paths from the approved
install. Verify identities, rollback contents, modes and link targets before
installing. Save only the approved inventory in the root-only verification
file referenced by the manifest. The launcher checks its digest and presence.
It does not copy or validate the contents of the EFI backup.

## Package and run sequence

1. Build and inventory the accepted candidate. Locally run `stage.py` from
   this checkout with the existing staging directory as its argument. It
   reads upstream `bringup5.sh` at the pinned SHA and substitutes the absolute
   package/firmware/log paths. The trial executes the `full.sh` steps with
   checks between them and an owned four-minute timer.
2. Complete `manifest.example.json` as `manifest.json`. Supply the actual
   loaded and rollback kext UUIDs, absolute resolved targets and SHA-256 for
   the fixed Command Line Tools Python interpreter, plists, package files,
   plugin and libraries. Include any additional non-system runtime files
   selected by the executable or ICD manifest. Check load commands and
   runtime paths with `otool -L` and the resolved link targets. Validate both
   staged plists with `plutil -lint`. Stage the package and plists under
   root ownership, with root-only write access, after gate 1.
3. From GPU-off with NVRAM absent, run the root helper's `install` action.
   It captures original launchd and Metal state before changing them.
   Re-run the same action after an interrupted installation. After an
   unarmed restart, run `verify-off` and keep its output. Confirm the
   launchd isolation and both trial labels, absence of a request,
   preserved daily markers and boot UUID.
4. From that same GPU-off boot use `arm SECONDS` once. Choose an upper limit
   that fits the approved session. Allow time for startup in addition to
   7,200 seconds if the trial should count towards the two-hour target.
   Restart separately. The trial records current boot UUID, checked
   scan-out/VRAM ranges, GART acknowledgement, WindowServer process and
   increasing panel frames. Count from the recorded first acceleration.
   Keep the Mac on AC with the lid open and prevent sleep. The macOS
   monotonic clock used by the timer pauses during sleep. Avoid heavy work
   in the first five minutes.
5. After controlled return or an interrupted run, verify GPU-off and absent
   arming. Use `deactivate` to disable and unload both trial jobs before
   restoring the old EFI, kernel collection and Metal set using the verified
   backup. Boot the restored set GPU-off, verify loaded identities and run
   `restore` to recover the allow-list and original launchd states. This
   action is retryable after interruption. Keep both new job plists and the
   manifest available through restore. After verification, archive and
   remove `/private/var/db/nullarc-pr1-trial/` before reinstalling. The
   completed rollback state blocks a new installation.

The profile depends on current-boot structured log entries with readable
console geometry and boot UUID. A missing or redacted address closes the
trial before initialization. The profile checks b34 hang counters, GART
acknowledgement, GPU failures, WindowServer exits/crash reports and frame
progress. b34 does not offer the fork's C6 policy, hardware watchdog,
kernel text integrity checks, or DMA/quarantine/VM/TLB safety counters.
A completed trial supplies no evidence about those checks. The clock and
fallback are software only. Use the verified GPU-off recovery path or
physical recovery for a hard hang.

## Backup-only desktop helper

For the current approved GPU-off boot, stage `Yedekle-PR1.command` (executable)
and `backup_pr1.py` together on the owner's Desktop from the reviewed commit.
The launcher pins that boot UUID and the helper's SHA-256. Reverify both files
before staging. If the approved boot changes, update the launcher UUID and
review that build before sending it. The checked payload is passed to Apple's
local administrator dialog. The administrator password is entered only there.

The launcher displays the result and saves it as
`~/Desktop/Yedekle-PR1-sonuc.txt` under the owner's account. The result file
contains the status and UTC time. It includes the inventory SHA-256 on
success. On failure it records the step and a fixed error category, using
only source labels such as `copy:Metal` or `compare:SharedGpu`. File paths,
contents, exception details and command output stay out of the result.

The inventory is published at
`/private/var/root/nullarc-rollback/PR1-<bootuuid8>/verified-inventory.json`
after the copies match, Disk Utility confirms detach and the helper rechecks
the original GPU-off boot. Use its absolute path and the displayed SHA-256 in
the trial manifest's `verified_backup` object. Verify `verified: true` and
`esp_detached: true` in the private inventory. A failed attempt stays private
under a `.PR1-<bootuuid8>.pending-*` directory with `verified: false`.
If the display reports unverified detach, the operator must verify the EFI
partition is unmounted before proceeding.

The helper checks the FAT clean-unmount flag with `fsck_msdos -q`.
If the check fails, it stops without mounting. A passing check is followed
by a direct read-only, non-browsable FAT mount. The helper checks both
Disk Utility's `MountPoint` and the kernel's mount table before mounting and
after unmounting. If the EFI entry is missing from the kernel table and Disk Utility still
reports a mount point, the helper rechecks up to five times at one-second
intervals. It also verifies the private path is a mount point after mounting
and is no longer one before declaring detach. Before reading files it
requires read-only status in the kernel table and `statvfs`. It retains permissions,
ownership, access control lists and extended attributes through macOS
`cp -pN`. The `-N` option suppresses copying file flags. If a copy fails,
the helper removes that source's partial destination and retries it once
with `-X`, which skips extended attributes. Both attempts require access
control lists to copy successfully. The private inventory records the
fallback by source label and the number of source attribute names. The
Desktop result lists the affected labels.

The inventory records the source `st_flags` mask and known names, including
`restricted` on the kernel collection and Metal paths where present. After
verifying the restored files, use `chflags` to reapply the recorded source
flags where the filesystem and system policy permit it. Verification compares
names, types, SHA-256, owners, modes and link targets. It hashes EFI
configuration and kext plists as opaque bytes.

Keep failed `.pending-*` directories in the root-only (0700) backup area.
They can contain copies of sensitive EFI and kext property lists. An active
log or socket in `/Users/Shared/gpu` can cause the first backup attempt to
fail verification.
