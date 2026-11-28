# RX16: DMA lifetime investigation, 2026-11-15

Status: build 55 is a local candidate; it has not been installed or tested on the GPU.
Base commit: `6b2c50887d25ba9b3bac4d4a25047626b036534a` (build 54).
Full Claude archive remains at `/Users/batuhankaraca/Claude-Codex-Aktarim/20261115-012235`.
This note supplements the archive and does not replace any raw record.

## Test A evidence

At 01:40:52 CET, the most recent reboot was still 00:39 and the most recent reset log entry was
00:39:36. The heartbeat advanced to 01:40:51. `/Users/Shared/gpu/phxboot-off` remained present and
phxboot's latest startup reported `kill switch present: nothing to do`. This gives approximately
61 minutes without a logged reset, versus the preceding approximately 3–4 minute crash intervals.
It supports investigating the acceleration path, without identifying one component or excluding
hardware/power interactions. C6 and guard state were confirmed in the historical 00:44 output;
After Full Access was enabled, live checks confirmed C6=0, watchdog=1 and code-guard hits=0.
Test A ended deliberately at 01:52:04 CET when Test B began, after **72 min 34 s** without reboot.

Selected raw logs and observation metadata are preserved in
`/Users/batuhankaraca/rx16-build/out/codex-dma-20261115/`.

## Confirmed source defects and candidate behavior

- `vmFlushTlb` previously stopped polling after approximately 1 ms without reporting a missing ACK.
  It now returns failure, records a counter, and latches `debug.phx_dma_unsafe`.
- `vmidFree` previously cleared/recycled the context after a bounded wait even if work remained.
  A failed drain or invalidation now retains the context, page tables and client memory until reboot.
- A full deferred-BO list previously forced release of unfinished BOs. It now returns an error before
  changing the requested BO's ownership, mappings or accounting.
- Ordinary deferred reclamation no longer treats an unavailable GPU as proof of completion.
- A partially failed `vmMap` previously left its mapped prefix behind after the caller dropped the
  map record. That prefix is now removed and invalidated before returning the error.
- Client close now takes the client lock before draining its context. Further requests and waits
  that reach cleanup after closing are rejected.

Diagnostics: `debug.phx_dma_unsafe`, `debug.phx_tlb_timeouts`, `debug.phx_mem_quarantined`.
A safety stop records an IOLog message and a flight event. It stops new GPU submissions and queue
adoption, and rejects new BO allocations/imports. It does not implement GPU reset or per-process
recovery. Retained pages remain charged against the existing memory budget and stay wired until
reboot. On an accelerated desktop, stopping all GPU submissions can still make the desktop unusable.
This is containment of uncertain DMA ownership, not a guarantee that WindowServer survives.

## Validation

`python3 tests/phxbringup/test_dma_lifetime.py` compiles actual method bodies extracted from the
production source with fake registers, fences, locks and memory descriptors. Twenty scenarios
passed with AddressSanitizer and UndefinedBehaviorSanitizer: immediate/delayed/missing ACK,
normal and timed-out context close, free without clientClose, a full deferred list, failed unmap,
missing GPU, completed and pending fences, failed-map rollback and normal map/unmap.
These tests do not model concurrent CPUs, IOKit termination, cache coherence, real GPU execution,
or correctness of the existing lock-free global fence tracking.

Builds of both HEAD and the candidate succeeded with MacKernelSDK. Both produced the same seven
existing compiler warnings; the candidate adds no undefined symbols relative to HEAD. Info.plist
passed `plutil -lint`; the diff passed whitespace validation. Build logs, patch, candidate kext,
rebuilt baseline kext and SHA-256 manifest are in the artifact directory. The rebuilt baseline is
not a backup of the currently installed EFI binary.

## Remaining investigation and next live test

1. Full Access and cached sudo now work. Live build 54, C6=0, watchdog=1, code guard=1/hits=0,
   firmware framebuffer, no PhxAMDFB or NMXAccel, zero GPU BO memory/faults were verified before Test B.
2. Preserve the currently installed kernel binary
   before any installation. Do not run the historical deployment scripts unchanged: their rollback
   target is build 49, and they select the first ESP rather than deriving it from the boot disk.
3. Test B started at 01:52:04 CET using installed build 54, without changing C6 or AVX settings:
   firmware framebuffer/WindowServer remains unaccelerated; only the built-in test processes get
   Metal access. Keep the startup kill switch. Verify absence of PhxAMDFB and the headless accelerator
   state, then run a small GPU test and record results before heavier workloads. This run also
   corrects known physical-address mismatches below; it is not a clean test of display isolation alone.
4. Prepare the bring-up commands with absolute paths and explicit error handling after inspecting
   live state. The existing `full.sh` uses `~/gpu`, schedules a reboot and cancels shutdown processes;
   it must not be invoked blindly from this user's Codex environment.
5. If Test B is stable, separately isolate the display/copy path. Evaluate the candidate build in a
   separate run with the same workload so code changes and acceleration modes are not confounded.

Unresolved: the lock-free `gpuRetired`/queue-history concurrency; VA unmapping while submitted
work still references it; BAR accesses that may stall CPU cores; real acknowledgement semantics
and timing; recovery of a poisoned context; correctness of the CPU-slot flight recorder under
preemption/migration. No claim that the recorded panics were caused by any one of these.

The original code-text guard observes only mach_kernel __text at intervals; a zero count does not
exclude corruption of data, stacks, page tables or short-lived code corruption. CPU-indexed flight
slots are clues, not definitive evidence that the named function caused the hang.

Reference checked: Linux amdgpu's `gmc_v11_0_flush_gpu_tlb` also requests invalidation and polls the
VMID ACK, with explicit timeout reporting:
https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/amd/amdgpu/gmc_v11_0.c

## B-36: installed bring-up uses another machine's addresses

Live PhxBringup reports MC base `0x8000000000`, physical base `0x340000000`, size `0x100000000`
(4 GiB). Source and disassembly of the installed mesboot confirm a hard-coded physical base
`0x6A0000000`. Its GART PTE upper word is 6 instead of the RX16's 3. The old root is consequently
`0x6A2400000`, whereas this machine needs `0x342400000`. The system aperture also described 6 GiB,
and scratch/fault-default addresses were copied from a Linux trace rather than owned memory.

Installed bringup5.sh sends TMR MC address `0x8008000000` / size 64 MiB but passes the physical
address `0x6A0C000000`. For the same offset this RX16 needs `0x348000000`. The kext forwards those
raw words unchanged. The patched test preserves firmware loading order and placement, but derives
the physical words from the live layout. PSP accepted the corrected TMR and all 17 firmware loads.

The new mesboot reads and validates the driver properties, builds every GART entry for that layout,
sizes the aperture accordingly, and reserves a zeroed scratch page at carve-out offset `0x0F100000`
(after the flight recorder, below the 256 MiB BAR limit). It stops on IOKit failures, a missing GART
ACK, failed MES fences, or failed queue self-tests, before adopting unusable queues.
The build-54 driver's fault-page setup later replaces the fault default with its own wired page.
The source `bringup5.sh` now obtains the same layout before scheduling its legacy reboot timer,
derives TOC/TMR MC words and TMR physical words, and uses `PHX_GPU_DIR` (default
`/Users/Shared/gpu`). Both it and the new mesboot must be deployed together. The original installed
bootstrap and mesboot remain unchanged during this experiment; the one-shot helper performed
Test B using the separately built binary. The legacy bootstrap's other error/timer handling is
outside this patch; use the logged helper for this RX16 experiment instead of invoking full.sh.

`tests/phxbringup/test_mesboot_layout.py` exercises the production layout validation and GART
function with fake register writes under ASan/UBSan: all 32,768 PTEs, root, aperture and default page
for RX16/4 GiB and the old/6 GiB layout; the SYSTEM-PTE option; invalid layouts; and missing ACK.
These checks pass. They do not prove hardware correctness or explain prior panics by themselves.
The actual bootstrap address-calculation block is also tested with mocked layout output for two
physical/MC bases; missing output aborts before any hardware call or reboot timer.

`tools/phxctl/rx16_headless_test.py` performs read-only preflight by default; `--run` preserves the
old scripts/tools/allow-list, restricts Metal to built-in tests and records each operation with fsync.
It uses absolute paths and an explicit environment, checks command and firmware responses, leaves
SDMA halted, keeps phxboot-off, and never arms the display or writes NVRAM. Original installed
scripts/tools are under the artifact directory's `test-b/before/` with SHA-256 hashes.

At 01:52:07 initialization completed: GART ACK=1; MES fences/status passed; compute scratch/test
values `deadbeef/feedf00d`, graphics `deadbeef/6f7a6f7a`; both adoptions and claim returned success.
GRBM was `0x0000302c` and CP_STAT zero after the graphics self-test. Headless publication and Metal
workload results are recorded separately. No claim that B-36 caused the CPU panics yet.

Headless publication was confirmed at 01:53:08 (`debug.nmxaccel_headless=1`, `nvaccelfb=0`,
`nvaccel_iop=0`, no PhxAMDFB). Initial `mtlprobe list`, compute and render all returned success.
Compute: 4096/4096 correct; render: 32640 red / 32896 blue / 0 other pixels, completed without error.
The public MTLDevice description prints `headless=0`; the kernel headless mode and display ownership
are verified separately rather than inferred from that API description.

The Codex daemon restarted around 01:55:49. The computer did not reboot (boot time remained
00:39:30), and the last nine recorded cycles had passed. The observer alone was resumed from its
saved cycle counter, with a boot-identity check and a single-observer lock. GPU setup was not
repeated. Final workload counts/results must come from `test-b-workloads.jsonl`.

## Completed Test B observation

The observer finished at **02:04:00 CET**: **40 compute + 40 render runs passed** in addition to
the initial list/compute/render checks. The GPU had been initialized for **11 min 56 s** with no
reboot. There were approximately ten minutes of scheduled repeated checks, with a short observer
interruption during the Codex daemon restart. This is a small-workload smoke test, not sustained
stress or a full desktop stability result.

All 40 post-cycle samples showed GPU BO bytes=0, close-busy=0, deferred=0, GPUVM faults=0,
kernel-text hits=0, watchdog=1, headless=1, framebuffer acceleration=0 and IOSurface display
copy=0. The peak BO allocation stayed at 14,372,864 bytes. WindowServer stayed at PID 203.
The observer exited normally. No new kernel was installed: build 55 remains a separate candidate.

Current state is headless Test B, with Metal access restricted to built-in probes. The installed
startup scripts and mesboot remain the backed-up originals, and startup remains disabled by
`phxboot-off`; reboot therefore returns to Test A. Do not remove that marker to test the address
fix: the source bootstrap/mesboot pair has not been installed. The live test used the explicit
candidate path recorded in `test-b/bringup.log`. The prior allow-list is in `test-b/before/`.

Conclusion: the hard-coded address mismatch is confirmed and corrected in the tested setup.
This run supports continuing with corrected addresses, but does not distinguish address changes
from display isolation as the reason it stayed up. The accelerated WindowServer/copy path and
build-55 containment behavior still require separate hardware runs. Preserve this baseline and
avoid enabling both at once.

## Retrospective crash/logging audit (02:07 onward)

Evidence snapshot: `/Users/batuhankaraca/rx16-build/out/crash-audit-20261115-0207/`.
Four original Kernel panic reports were decoded (they contain consecutive JSON objects, not a
single JSON document), with summaries and disassembly saved alongside the originals. The on-disk
kernel UUID matches all four reports: `39CC2C26-3F72-3565-89C4-94DFE36DFDF2`. This validates the
binary comparison, not the actual instruction bytes present in RAM at the instant of each panic.

### Two observed failure modes

1. **WindowServer GPU wait, 00:10.** The stackshot sampled 00:10:24–00:10:30, and the watchdog report
   at 00:10:34 states its main thread had not checked in for 40 seconds. UUID-matched symbolication
   of the installed NVMTLDriver and libvulkan_radeon shows the main thread in
   `setFragmentTexture:atIndex:` → `nvmtl_surface_in_for_cb` → `nvmtlSurfaceIn` →
   `nvmtl_vk_image_host_xfer` → `nvmtl_vk_submit_wait_at` → `nvmtl_vk_submit_finish` →
   `vk_common_WaitForFences` → sync-object wait → `acd_kext_wait_seq` → IOKit.
   The `nvmtl.execution` thread is also in the fence-wait chain. This directly establishes a GPU
   completion wait blocking the compositor; it does not identify which shader or mapping first
   stalled the GPU. At 00:09:54/00:10:55 GPU busy was 99%, hang-kill count rose 1→2, and the
   WindowServer PID changed 203→3354. The registered fault status was zero in those snapshots;
   sampled zero status alone does not rule out an earlier fault.
   The source's default WindowServer wait budget is 5 s, but `nvmtl_vk_submit_finish` gives up after
   ten budgets (50 s), using 10 s wait slices. That default exceeds the observed 40 s watchdog
   window. Historical environment overrides are not captured, so the actual budget for that
   process cannot be established from this alone. Reducing the timeout without safe resource
   retention and recovery is not a sufficient fix.

2. **Kernel/CPU failures.** The 13 Nov report faults at `_interrupt+0x12a` (file bytes decode to
   `movq %rax,%r15`) with a data write page fault. The 14 Nov 15:14 report is a spinlock timeout
   with owner printed as `0x2200000022`, active CPU -1, and incomplete NMI acknowledgements.
   The 23:18 report faults at a function prologue `pushq %r12`, with CR2=0x52 and read-fault flags,
   inconsistent with the stack write implied by those on-disk bytes and its recorded RSP.
   The 15 Nov 00:17 report faults at `_thread_run_queue_remove+1`, whose file bytes are
   `48 89 e5` (`movq %rsp,%rbp`), with invalid opcode; NMI pending on CPUs 0/2 is reported during
   panic collection. The last two reports share the kevent/workqueue path. These are inconsistent
   instruction/trap-state observations, not evidence that Terminal or corespotlightd caused the
   corruption. Memory/control-state corruption, CPU/cache/platform behavior, and kernel patching
   remain possibilities. The known DMA/address defects are strong investigation targets, but the
   reports do not name the writer or establish that the on-disk bytes were executing unchanged.

Dates in panic filenames are **report/capture times**, not reliable wall times for the first fault.
For example, the 23:18 report follows the 23:17:06 end of both userspace logs, and the 00:17 report
follows their 00:16:53 end. The flight records have matching previous-boot uptimes (~212 s and
~318 s). `bootWallSec` is recorded when flight initialization runs, whereas event times are measured
from kernel boot, so adding them naively introduces the initialization delay. Use a true boot-time
anchor and monotonic event timestamps for future correlation.

### What the logging does and does not establish

- Disk logging uses full synchronization for the main telemetry and heartbeat, and fsync for reset
  and decoded flight records. This is useful durability effort; it cannot write after a hard hang.
- The reset register distinguishes mechanisms (watchdog, CPU-shutdown, requested reset). A watchdog
  bit identifies what eventually reset the machine, not why it initially froze. MCA inspection is
  on the boot CPU after reboot, not a preserved all-core machine-check dump; `no valid bank` cannot
  exclude hardware faults.
- **Duplicate records:** 16 decoded flight entries represent 12 distinct prior boot identities;
  four were repeated when the logging daemon restarted. These are previous boots, not necessarily
  12 crashes. Examples: 23:18:04/23:31:15 and 00:17:56/00:21:43 are the same prior records.
  `last_reset()` currently appends on every daemon start and does not deduplicate by boot identity.
- **Scope ambiguity and races:** `display pipe copy` surrounds the whole `performTransaction`,
  including setup/early exits/synchronization, rather than just the copy instructions. Both recorder
  implementations index slots by CPU/APIC, with unconditional end/clear and no ownership token or
  nested-scope handling. An older scope can erase a newer occupant after preemption/migration.
  In the 00:34:02 decoded record the *same thread* appears in APIC 0 and 4 slots, at +167.312 and
  +167.278 s. Those markers are clues with ambiguous ownership, not two independently proven
  stuck copies or a definitive guilty CPU.
- Event indexes reserve entries before their fields are complete; there is no commit sequence or
  checksum to identify an interrupted/torn final event. The decoder keeps only the last 40 bring-up
  events and 12 accelerator events in an 8192-byte string, then clears the previous raw record.
  Frequent submit/bind events can leave only a fraction of a second in the decoded history.
  There is **no off-by-one finding** in the reservation index: OSIncrementAtomic64 returns the old
  value, as documented in the local SDK and Apple's OSAtomic header.
- **Missing diagnostic fields:** the main logger does not persist ktext on/hits/last, GPUVM
  faults/last fault, C6 state, or watchdog state as regular samples. New build-55 safety counters
  are also not included. Consequently a zero counter read in the current boot says nothing about
  a prior boot. The text guard was introduced after the 00:17 panic and cannot retrospectively
  clear that event; it watches only kernel text at intervals, not data/stacks/page tables.
- The nominally independent heartbeat performs IORegistry queries, subprocess waits and full disk
  sync before recording some ticks. Its loss is not proof that every CPU stopped. The separate
  alive thread proves that that thread runs; it does not prove WindowServer or the logging thread
  is healthy. The busy-hang trigger counts samples, whose spacing can exceed one second, rather
  than measuring three seconds of continuous hardware state.

### Prioritized diagnostic changes

Record a true boot identity/epoch, monotonic timestamp, loaded-build/configuration identity and
all safety counters; deduplicate prior-flight dumps by prior-boot identity. Keep the simple heartbeat
separate from IORegistry/device probing. Preserve a raw previous-flight snapshot before clearing it,
add committed sequence/generation/ownership to records, and split display scopes into wait/map/copy
phases. Reserve history for faults and lifecycle transitions rather than allowing submits to overwrite
everything. Correlate BO allocation/unmap/free with PID/context, fence retirement and invalidation
ACK so that an unsafe release can be distinguished from an unrelated instruction-state failure.
The live daemon and kernel were not changed during this audit; these are documented requirements,
not claims of installed fixes.

Primary reference for the checked atomic-return semantics:
https://github.com/apple-oss-distributions/xnu/blob/main/libkern/libkern/OSAtomic.h

Address/register references checked:
- https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/amd/amdgpu/gfxhub_v3_0.c
- https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/amd/amdgpu/amdgpu_psp.c


## Applied fixes, 2026-11-15 02:40 CET

The earlier candidate/audit-only statements above describe their timestamps. This deployment
has now replaced the installed files, with verified original backups in
`/Users/batuhankaraca/rx16-build/out/fixes-20261115-0226/before`.

- `EFI/OCT-SLEEP/Kexts/PhxBringup.kext`: b56, containing b55 DMA retention/invalidation
  safeguards and flight recorder v2. The exact installed b54 also remains beside it as
  `PhxBringup.b54-backup`. The EFI partition was derived from the boot volume's physical
  store (`disk0s1`), not from the removable Ventoy disk. OpenCore and Limine configs unchanged.
- `/Library/Extensions/PhxAccel.kext` and its rebuilt, inspected Auxiliary KC: matching
  flight writer, shared cached ownership locks, event commit sequences and display phases
  (0 transaction, 1 surface wait, 2 source map, 3 destination setup, 4 copy, 5 accounting).
  Nested entries are skipped and counted instead of overwriting an existing owner. The slot
  identifies the CPU at entry, not necessarily the CPU at a later hang. This is not a full
  nested-stack recorder. Slots can still contain incomplete entry metadata after sudden reset.
- Raw flight evidence: complete immutable previous 1 MiB snapshot exposed as
  `debug.phx_flight_prev_raw`, persisted under `/var/db/rx16-evidence/<boot UUID>/` with SHA256.
  Allocation failure leaves previous UMA evidence intact and prevents the new accelerator
  writer from modifying it. v1 decoding remains available, but cannot retroactively repair
  its absent commit/ownership information. `tools/phxctl/decode_flight.py` reads the full
  raw history, verifies v2 sequence commits and reports incomplete entries explicitly.
  The ring remains finite; no dedicated critical-event ring or full BO lifecycle trace yet.
- Recorder v7 is live at `/usr/local/libexec/rx16_karakutu.py`. Separate JSONL heartbeat,
  telemetry and environment streams contain boot UUID, epoch, process monotonic time,
  comparable Mach uptime, driver identity/configuration, C6/watchdog, ktext and GPUVM fields,
  plus new DMA counters when available. Missing counters are null on b54. Previous boot
  evidence is written once per current boot. Driver/MMIO probing was removed from heartbeat;
  the old automatic busy-triggered MMIO dump is disabled. Disk stalls can still delay a
  durable heartbeat, so its absence alone is not proof of a total CPU hang. The existing
  opt-in C6/watchdog policy is preserved. Legacy text logs were not truncated or replaced.
- `/Users/Shared/gpu/phxctl/mesboot`, `bringup5.sh`, `full.sh`, `phxboot.sh` and new
  `phx_checked.py`: use verified RX16 physical layout, preserve command errors, check
  PSP/IOKit/SMU results and truncated firmware, stop failed setup/claim, and keep full output.
  No HOME override, silent tail pipeline or global `killall shutdown` remains in this chain.
  Bring-up requires the existing hardware watchdog and refuses an already active accelerator.
- Installed Metal plugin UUID `B4E24664-AF31-316D-8D8C-ADD424973104`: WindowServer's entire
  fence wait is bounded by its <=5 s budget with <=250 ms slices, including environment
  overrides. It retains uncertain in-flight resources on timeout. This assumes the lower
  driver returns from its timed wait; it is not hardware reset or guaranteed desktop recovery.
- Next boot runs the read-only `com.rx16.postbootcheck` daemon, writing
  `/var/log/rx16_postboot.json` with b56/flight/raw snapshot/guard acceptance. It does not
  initialize the GPU. The headless-test helper now requires b56 and zero safety counters.

Validation: 20 production DMA-lifetime scenarios under ASAN/UBSAN; production GART/layout
checks; real wait-loop fake-clock tests; nested/migrated recorder scopes, wrap/incomplete commits
and concurrent lock ownership; bootstrap failure propagation; logger deduplication and independent
heartbeat; raw decoder v1/v2 tests. Kexts compile with no new undefined symbols; PhxBringup keeps
its baseline 7 warnings, PhxAccel has 0. Plugin baseline/new both have 336 existing warnings.
Kext/plugin signatures verify. Auxiliary KC includes PhxAccel and the existing AppleHDA entries.
New installed plugin passed 5 compute and 5 render probes on still-running b54; GPUVM faults,
ktext hits, outstanding BOs, deferred frees, close-busy and hang kills stayed zero.

**Pending:** the live kernel is still b54 from 00:39:30. The new b56/PhxAccel code has not yet
run on hardware. Reboot is required before claiming that validation. `phxboot-off` and the
tests-only allow list remain active, WindowServer remains pid 203 on the firmware framebuffer.
The last test results do not establish that historical kernel panics have been cured. No forced
reboot was issued. `rollback.py` in the deployment directory verifies backups by default and
restores original drivers with `sudo .../rollback.py --apply`; recorder/address fixes stay installed
and GPU startup stays disabled. Original Claude archives and user ZIP were not modified.

## First b56 boot verification, 2026-11-15 02:43 CET

The user restarted normally. Boot UUID `90D91CA1-30D1-4486-88A9-AB53C37B6F90`
started at 02:43:17 CET. IORegistry reports build 56 and flight-ready=true.
Loaded kext UUIDs match the installed candidates: PhxBringup
`5C057632-D346-312A-ACE6-7B3F4CBA0B57`, PhxAccel
`F50399CB-BE76-3395-8DA7-0AF47E433998`. No new kernel panic was found.

The initial checker exposed a sequencing bug: PhxBringup registers its memory/DMA/PM
BSD counters only on the first user-client connection. Reading counters before that
returns missing OIDs, even with b56 successfully loaded. A nonprivileged `mesboot layout`
connection, which only reads registry properties and Hello and does not initialize the GPU,
published the counters. They are all zero; C6=0, watchdog=1 and ktext guard=1.
The original checker then produced `passed=true` at 02:45:23. Its source has been corrected
to make the diagnostic connection first and label its scope `boot_guards_and_logging`.
Regression tests exercise lazy counter registration and reject a wrong build, truncated raw
snapshot or nonzero DMA-stop counter. Privileged installation awaits renewed sudo authentication.

The raw snapshot is exactly 1,048,576 bytes, SHA256
`2f19886ca56185ca7d97354efc879825c1394fc18ef1053029ee060763d43ff3`.
It contains previous boot #7, v1 (the expected b54-to-b56 transition), its last 4096
bring-up events and no active slots. New v2 event commit semantics are not retroactively
available for this v1 snapshot. The new shutdown-stall report sampled 02:42:53–54,
after two seconds of shutdown delay; it includes surviving userspace processes and
ordinary wait stacks, not a new kernel-panic report or proof of a GPU stall.

Evidence is in `/Users/batuhankaraca/rx16-build/out/postboot-20261115-0244`.
GPU startup remains disabled and NMXAccel/PhxAMDFB services are absent. The headless
test's preflight was also corrected: display counters do not exist until accelerator claim;
verify absence of the services before bring-up, then wait through the existing 60-second
headless-publication timer and require headless=1/display arming=0 before workloads.
The first live b56 GPU workload test is still pending; passing boot guards does not count
as GPU/desktop stability validation.


## b56 live GPU validation completed, 2026-11-15 02:58 CET

Sudo authentication was renewed by the user. The corrected post-boot checker was installed
atomically with its previous version backed up; the installed hash matches the tested source.
It returned PASS immediately at 02:52:51, including the layout and boot-only scope. No additional
kernel replacement or reboot was needed for this checker fix.

The guarded helper verified b56, the RX16 layout, AC power, disabled startup/display arming,
zero safety counters and firmware hashes identical to the earlier successful b54 experiment.
Firmware, GART ACK, compute/gfx queue self-tests and claim succeeded at 02:53:02.
The initial tool turn was interrupted by the user while the helper was running; the resumed
turn inspected the existing process and log, and did not repeat GPU initialization. The normal
60-second headless publication timer completed at 02:54:02.

- Two initial probes (one compute, one render) passed and reported native ABI build 56.
- Then 40 sequential compute + 40 sequential render probes passed across 200 seconds.
- Five batches of four simultaneous clients (two compute + two render each) also passed:
  another 20 workloads. Total: **102 successful workloads**, including the two initial probes.
- The measured 100-workload phase lasted 202.5 seconds. All runs checked
  actual compute output or rendered pixels, not merely process exit status.
- DMA unsafe, TLB timeouts, quarantined clients, GPUVM faults, ktext hits, deferred BOs,
  close-busy and hang-kill counters stayed zero at the recorded checkpoints. Held client BO
  bytes returned to zero after every batch; peak was 44732416 bytes.
- No new Kernel/WindowServer report, reboot or WindowServer PID change; pid 203 persisted.
  Headless=1, nvaccelfb=0, nvaccel_iop=0, C6=0, watchdog=1, ktext guard=1 throughout workloads.
- Maximum GPU temperature sampled at the checkpoints was 51.62 C; these are samples,
  not a guaranteed capture of instantaneous peak temperature.
- A small read-only BAR aperture sample verified the current flight record is v2/boot #8,
  its initialization time anchor is valid, and eight completed event payloads have stable
  matching commit sequences before and after reading. Event drops were zero. Nested-slot
  skips are nonzero (24986 at the sample), as expected when an outer SMU scope owns a CPU
  slot while its internal MMIO operations attempt to record; these are instrumentation skips,
  not GPU errors. This validates a sample, not an atomic snapshot of the whole live ring.
- The previously preserved v1 raw record remained durable with its SHA256 verified; no second
  reboot was used to manufacture a v2 previous-record result.

All evidence, exact source snapshots, per-workload outputs, recorder samples and hashes are in
`/Users/batuhankaraca/rx16-build/out/b56-validation-20261115-0252`.
The completed observer exited; there is no background workload generator left running.
GPU startup remains disabled and the allow-list admits built-in test tools only. The GPU is
initialized headlessly in this boot; WindowServer stays on the firmware framebuffer.

This establishes successful b56 boot, normal DMA mapping/invalidation/retirement paths under
sequential and concurrent test clients, and working diagnostics. It does **not** establish
long-duration stability, safe hardware reset after a forced hang, accelerated desktop/display
copy correctness, sleep/wake behavior, or a definitive common cause for the historical panics.

## IOSurface transfer validation, 2026-11-15 03:13 CET

New `tools/mtlprobe/surfaceprobe.m` changes every input pixel and IOSurface seed,
samples that texture in a fragment shader, renders to another IOSurface, waits for completion,
and checks every output pixel on the CPU. It uses the already allowed `mtlprobe` executable name;
neither global Metal access nor display acceleration was enabled. Each surface is 257x193 BGRA.
The 1152-byte row pitch selects the GPU copy fallback through
`nvmtl_vk_image_host_xfer`, matching the historical WindowServer fence-wait path;
1280-byte rows select direct host import. Driver logs confirm both routes.

After two 2-second smoke tests, both variants ran concurrently for 300 seconds each:

| Row bytes | Frames | Pixels checked | Longest observed frame |
|---|---:|---:|---:|
| 1152, copy fallback | 12711 | 630478311 | 3.388 ms |
| 1280, direct import | 12902 | 639952102 | 2.403 ms |

Total: 25613 frames and 1270430413 checked pixels. Frame timing includes CPU writing,
encoding, waiting and verification, excludes the intentional 20 ms pacing sleep, and is not
a desktop FPS benchmark. Sampled held BO memory stayed at 26152960 bytes while both
clients ran and returned to zero on exit. DMA-unsafe, TLB timeout, quarantine, GPUVM fault,
ktext-hit, hang-kill, close-busy and deferred-free counters remained zero. WindowServer pid 203
and the boot UUID were unchanged; the supervisor detected no new crash report. Both workers
and their supervisor exited. This is a targeted five-minute test, not long-duration stability
or proof of timeout recovery, accelerated display correctness, or a common panic root cause.

Evidence, driver logs, probe source/binary and results:
`/Users/batuhankaraca/rx16-build/out/surface-validation-20261115-0306`.

## Prepared one-boot desktop test (not armed)

The installed `phxboot.sh` now supports an explicit `phxboot-desktop-once` request.
The existing script was backed up as `phxboot.before.sh` in the evidence directory; the
reviewed installed copy is `phxboot.reviewed.sh`. No kext changed and no reboot was issued.
The request file is absent, `phxboot-off` remains present, `phxfb-boot` NVRAM is absent,
and the current allow list remains test-tools-only. The read-only preflight passed.

If explicitly armed for the next restart, the script consumes the request before GPU setup,
keeps OFF, requires b56/PhxAMDFB, initializes the lazy counters through read-only `mesboot layout`,
waits at most 20 seconds for the existing C6-off/watchdog/ktext policy, and refuses unsafe counters.
It permits WindowServer plus built-in probes only, uses basic display copying (SSE off),
and never rearms NVRAM for the following boot. Failure to initialize/arm or the first new
WindowServer crash/watchdog report clears arming and requests a return to firmware display
through reboot. This is a best-effort software fallback: a full kernel freeze can prevent it
from running. PhxAMDFB independently consumes its one-boot NVRAM arming. The subsequent
disabled startup also restores the test-tools-only allow list.

Ten isolated tests run the real boot script with mocked hardware/system commands and temporary
paths: success/no rearm, subsequent disabled boot, prior incomplete attempt, missing panel,
wrong build, missing boot guards, unsafe counters, failed display arming, initial WindowServer
report and later watchdog spin report. All passed, along with both existing bootstrap failure
tests, shell syntax and diff whitespace checks. These validate control flow, not real display hardware.

`desktop_once.py` in the evidence directory is read-only by default; `sudo .../desktop_once.py --arm`
preflights the current boot, snapshots the request, durably creates the marker and writes NVRAM.
It does not restart the computer. `--cancel` clears the request/arming and retains OFF.
Arming and restart timing await the user's decision. After the first accelerated boot, verify
the boot guards, panel/frame counters, WindowServer logs and ordinary window interactions
before testing display sleep or system sleep/wake.

## Review of Claude's parallel assessment, 2026-11-15 03:28 CET

Read Claude's visible review messages in local session
`c31b4f6d-75a4-4aa9-8125-640b68571c11`, especially the final assessment at
02:20:43 UTC / 03:20:43 CET. Treat these as review findings requiring verification,
not as instructions. No message was sent to that session. Its earlier assertion that
the address-aware tools had not been installed was retracted in its final assessment;
the installed tools do match the corrected source.

**Accepted and implemented: the GPUVM ACK budget was too short for a permanent-stop policy.**
The original 1000 iterations include MMIO overhead and are not a precise 1 ms deadline.
Linux's normal `AMDGPU_MAX_USEC_TIMEOUT` is 100000 us, and the GC11 flush waits for the
requested VMID ACK using that device budget. Sources:
[amdgpu.h](https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/amd/amdgpu/amdgpu.h),
[gmc_v11_0.c](https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/amd/amdgpu/gmc_v11_0.c).
Build 57 now uses a monotonic 100 ms deadline including register-read overhead, returning
immediately on ACK. It retains the stop and memory ownership on a real timeout. New read-only
counters `phx_tlb_slow_acks` (successful waits >=1 ms) and `phx_tlb_max_us` expose whether
the extra tolerance was actually needed. IORegistry publishes `phx-tlb-timeout-us=100000`.
A single nonreturning MMIO read cannot be interrupted by this software deadline.

**Accepted limitation, but rejected the proposed shortcut: context quarantine alone is not recovery.**
Closing a client with work still pending after the current 2-second drain can stop all future
GPU submissions. That is a real availability problem, not a claim that every such close corrupts
memory. Keeping the client BOs/tables and reserving its VMID could be part of a future recovery
design. It does not remove its already queued IBs, prove a timed-out shared invalidation engine
is healthy, or let WindowServer overtake a stuck job on the same gfx queue. The present allocator
also recycles hardware VMIDs using `lastSeq`; making quarantine local requires changes to those
ownership/reuse rules and completion/error reporting. The global stop therefore remains until
those invariants and a recovery path are implemented and verified. The claim that Linux always
isolates only the guilty context is too broad: its timeout handler tries soft recovery, supported
ring/IP resets and may escalate to device recovery.
[Linux timeout handler](https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/amd/amdgpu/amdgpu_job.c).

**Accepted: five seconds can still end the desktop session.**
`nvmtl_vk_submit_finish` sets `g_state=-1` on deadline expiry and returns before the success-only
retirement path. Subsequent command buffers are refused. The expanded deterministic test now
executes that production branch and explicitly checks timeout/device-error disable the backend,
whereas success keeps it enabled. The bounded wait is retained for the restricted compositor
experiment; it is not transparent recovery or a cure for cross-application starvation. Reverting
to a 50-second wait would again exceed the observed 40-second OS watchdog, without repairing
scheduling. The current five-minute workload only proves normal-path correctness, not safety
or user experience when this deadline expires.

**Partly accepted: BAR access deserves its own investigation; not all alleged paths use BAR.**
PhxBringup's ring/fence/firmware/SMU accesses still use BAR0. Linux does select the system-RAM
carve-out for native x86 APU CPU VRAM access, so this is a credible direction.
[Linux APU aperture selection](https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/amd/amdgpu/gmc_v11_0.c).
However, PhxAMDFB's nominal "VRAM pool" is already ordinary contiguous system memory
(`IOBufferMemoryDescriptor`, `poolInit`), and its scan-out path already tries a carve-out alias
before falling back to BAR. Thus "PhxAccel's entire VRAM pool still goes through BAR" is incorrect.
NMI nonresponse alone does not establish a BAR stall. No cache-type, alias mapping or HDP-flush
change was made on this evidence; those changes require a coordinated coherency audit across
all mappings, not merely substituting one physical base or disabling a flush.

**Accepted: separate test stages and avoid overclaiming the address hypothesis.**
The next boot will first load b57 with display acceleration still OFF. Repeat headless validation
with the same plugin/address policy, then run the restricted desktop test with SSE off. A later
SSE-on comparison and separately admitted application workloads are distinct stages; record
builds, flags, allow lists and duration at every stage. A clean compositor test would not prove
Discord/Spotlight/Geekbench stability. Several corrections are necessarily cumulative; success
cannot isolate the historical cause. Old invalid address writes were not captured, and a wrong
out-of-range address need not alias usable RAM. Do not restore the known-wrong addresses to
manufacture a crash comparison. Queue isolation, cancellation and reset remain open work.

Implementation and validation evidence is in
`/Users/batuhankaraca/rx16-build/out/claude-review-20261115-0325`:
25 production-method DMA/ACK scenarios under ASAN/UBSAN, including 5 ms and near-deadline ACKs,
missing/wrong-VMID ACKs, slow register reads and preserved failure ownership; all eight other
regression test programs passed. The kext builds with the same seven baseline warnings,
no new undefined symbols, and a valid ad-hoc signature.

Build 57 is installed in the verified internal `disk0s1` OCT-SLEEP entry, UUID
`1DB52898-97AE-3EAB-867F-2A3AEB099642`. Build 56 was backed up both in the evidence directory and
under the unambiguous EFI directory `PB56SAVE`. OpenCore config is unchanged and EFI was unmounted.
Recorder v8 is running; the updated boot checker accepts b56 or b57, checks b57's explicit
deadline property, and passed its boot-only checks on the still-running b56. New latency counters
are correctly null until b57 is loaded. No reinitialization, display arming, NVRAM change or reboot
was issued. Hardware validation of b57 is pending a user-timed restart.

The dormant desktop startup guard now requires b57. The previous evidence directory's arming
helper remains an immutable historical artifact; its reviewed-script hash no longer matches
the installed script, so it refuses to arm. Prepare a fresh arming preflight only after b57's
headless validation. The earlier "desktop test ready" state is superseded by this additional
kernel-validation step.

## Follow-up review: close quarantine, recovery timing and BAR evidence

Claude's response at 2026-11-15 02:33:30 UTC correctly separated an unavailable/unsafe
invalidation engine from a healthy queue that still has a closing client's work pending.
My earlier rejection conflated those cases. Preserving the latter client's full memory
ownership and reserving its VMID can avoid a permanent global stop without pretending
to solve queue starvation. The implementation now makes that distinction in **build 58**:

- A close that still has unfinished work after the existing drain wait sets the provider
  context's `quarantined` flag. The client retains every BO, imported descriptor and zombie;
  the provider keeps its page tables unchanged. No `failDma` is called for this case.
- The context stays busy and cannot map/unmap or submit again. Hardware VMID selection
  skips its binding, even if its old fence later retires. It is not opportunistically recycled.
- Queue re-adoption refuses while any such context exists, before clearing queue state or
  hardware bindings. This prevents the existing wake/reinitialization path from erasing the
  reservation. Verified reclamation after reset/sleep is not implemented; retained resources
  and scarce VMIDs last until reboot. Repeated quarantine can exhaust those resources.
- Failed TLB invalidation, an already latched safety stop, or disappearance of the GPU
  while work remains still uses the global stop. Other healthy clients remain eligible
  after a pure close quarantine, but a stuck shared queue can still delay them.

The expanded harness runs actual allocation/binding/close/map/free methods and the real
pre-mutation adoption gates. **30 scenarios pass under ASAN/UBSAN**, including another
context binding/mapping after close quarantine, no reserved-VMID reuse after a late fence,
all-VMID exhaustion, retained imports/zombies through final client destruction, denied
re-adoption, and unchanged global stop on failed ACK. This does not yet prove hardware
recovery after killing a live long-running application.

Claude was also right that a **5-second process deadline precedes kernel recovery**.
Executing the actual `hangCheck` state machine with a fake clock shows default wave-kill
requests at **3.0 and 6.0 seconds**: the outer `now-lastProgress < limit` check prevents
the nominal half-limit second-stage branch from executing at 4.5 seconds. Its timing was
left unchanged. The Metal total per-fence deadline is now **20 seconds**, with 250 ms
poll slices and overrides capped at 20 seconds for WindowServer. Deterministic tests
verify completions at 6, 12 and 19.75 seconds succeed without disabling the backend,
whereas actual deadline expiry/device loss still disables it without success retirement.
The production recovery-window test guards against lowering the default deadline below
that recovery window again. This is not a guarantee against the OS watchdog: multiple
consecutive waits, other blocking work or a changed kernel timeout can still exhaust its
40-second check-in window. Queue scheduling/cancellation/reset remain separate work.

The proposed BAR evidence collection was useful and was implemented for the native queue
path: fence reads (including `gpuRetired` polling), batched ring writes, ring readback,
write-pointer writes/readback, and BAR2 doorbell writes now use the non-overwriting CPU
slots. One scope covers a packet batch rather than adding a recorder barrier per dword.
Bringup slot states 4/5/6 mean BAR0 read/BAR0 write/BAR2 doorbell, with the byte offset in
`what`; the existing accelerator writer has a separate slot region and unchanged semantics.
Both the boot summary and offline decoder label these states. Event 15 records local
context quarantine. No CPU memory mapping/cache policy or HDP-flush behavior was changed.

An old active BAR scope can help locate a stall, but is not proof of its cause. In particular,
"no BAR scope means the hypothesis is eliminated" is too strong: nested scopes can be skipped,
power loss can destroy the record, and the new scopes do not cover every firmware/SMU bulk
access. CPU labels denote entry CPU, not a guarantee against migration. Instrumentation cost
and coverage must be assessed in the next b58 hardware test.

All **10 regression test programs** pass. The new kernel builds with the same seven warnings
and no new undefined symbols; the new plugin retains its baseline 336 warnings. Signatures
verify. Installed kernel UUID is `D3714925-7E7C-335A-AC06-B25554BF0577`; installed plugin UUID
is `2DBD4D8A-1042-3D94-B9F1-DC0E2B9D0DAE`. b57 was backed up under `PB57SAVE` on the verified
internal EFI (b56's `PB56SAVE` remains), and the five-second plugin bundle was backed up too.
OpenCore config/allow list/NVRAM arming were not changed; EFI was unmounted.

Two ordinary two-second IOSurface probes loaded the new plugin on the still-running **b56**:
84 copy-path frames and 85 direct-import frames, 8382569 pixels checked, zero safety counters
and held BO bytes at completion. Driver logs confirm the newly built policy. WindowServer pid
203 and boot UUID remained unchanged, with no new crash report. This smoke test does not
exercise WindowServer's timeout or b58's new kernel paths.

Evidence: `/Users/batuhankaraca/rx16-build/out/claude-followup-20261115-0335`.
**Next boot now targets b58, superseding the unbooted b57 candidate.** Startup remains OFF
and the dormant desktop guard requires b58. First verify b58 headlessly; only then prepare
a fresh one-boot desktop preflight. No GPU reinitialization, display arming or reboot was issued.

## Final review resolution and validation gates

Read Claude's latest visible answer, timestamp **2026-11-15 02:49:10 UTC**, from the same local
session. The remaining two findings are valid usability defects, even though the previous
section already documented the deliberate holds. They are now tracked explicitly as B-40/B-41:

- **Deferred reclamation is required for long use.** A retired fence plus successful TLB
  invalidation is the right basis for normal reclamation. b58 does not do this for quarantined
  contexts, so memory and hardware VMIDs can run out. However, adding a 500 ms poll alone is
  insufficient: `clientClose()` clears the client handle and `free()` destroys its BO/map/zombie
  metadata while retaining the descriptors. A reclaimer must preserve ownership records,
  serialize with submit/close/power transitions, release exactly once, and retain everything
  on failed invalidation. Kernel wave-kill requests at 3/6 seconds do not prove fence completion.
- **Quarantine blocks S4 GPU resume.** b58's adoption guard refuses this state. A proven hardware
  power cycle/reset could justify a recovery path, but the present code does not record a
  trustworthy reset epoch. `setPowerState()`, a wake callback, a zero GRBM_STATUS, or an explicit
  debug adoption request cannot on their own distinguish that proof from an aborted sleep or
  reinitialization. Do not clear quarantine merely because wake/adoption was requested. The
  sleep guide's successful hardware result is for WUJIE15XA, not this RX16.

The review also exposed a concrete userland defect (**B-42**) that is corrected now. Both the
repository and installed RX16 `phxwake.sh` previously piped bring-up output through `grep` and
ignored failure before opening the display gates. They now retain the complete diagnostic
output and original failure status, stop before the gates on failed bring-up/adoption, and
stop on either gate error without logging success. The installed machine-specific clock-policy
tail is preserved. Seven isolated scenarios exercise the actual shell script with fake commands:
failed adoption after matching log output, success without matching output, two gate failures,
startup OFF, absent accelerator, and an already-running GPU. No sleep or GPU setup is invoked.

**Decision: keep b58 as a restricted headless validation candidate, not a finished daily-use or
sleep/wake release.** A fresh kernel revision is not needed merely to restate the accepted
limitations. Current live b56 hardware results do not validate the installed b58 kernel.

1. Save work and perform a normal restart. Startup remains OFF; the one-boot accelerated
   desktop request is absent. Verify the live kernel is **58**, the expected kernel UUID,
   100000 us TLB deadline, boot guards, and fresh durable flight/heartbeat evidence.
2. Run the bounded headless compute/render and both IOSurface paths on that boot, checking
   output, BO return to baseline, DMA/TLB/quarantine/VM-fault counters, and flight-record cost.
   A safety stop or new fault stops progression; do not repeatedly reinitialize the same boot.
3. Preserve ownership for deferred reclamation, test completion/late-ACK/failure/race cases and
   repeated busy-client closes, and validate hardware recovery before long-use acceptance.
   Any kernel update must repeat its own headless baseline. A short desktop trial requires a
   fresh preflight tied to the actual tested build; the old b56 arming artifact is not reusable.
4. Validate RX16 S4 only after reclamation/reset handling and ordinary desktop operation pass.
   Include aborted sleep, held contexts, resume failures, and repeated cycles. Error containment
   in the wake helper does not satisfy these recovery criteria.

The revised 20-second policy is per fence, not an upper bound on total WindowServer blockage.
The older crashes still have no single proven root cause; corrected address/lifetime defects
and improved logs do not turn a GPU/DMA suspicion into causal proof. Missing BAR records also
cannot eliminate the BAR hypothesis.

Latest review and wake-helper backup/deployment evidence:
`/Users/batuhankaraca/rx16-build/out/review-resolution-20261115-0350`.

## Failed-wake recovery review, 2026-11-15

Claude's next visible answer at **08:57:28 UTC** confirms the B-42 failure propagation chain
and the seven shell scenarios. Its new finding is correct: `phxwaked` ignored `system()`'s
result, so the wake helper's safe refusal had no automatic recovery path. The current `full.sh`
does not schedule a fallback shutdown; cancelling `shutdown` processes was obsolete and could
also interfere with an unrelated scheduled shutdown. A stuck display is a plausible consequence,
not an observed RX16 S4 result; it does not prove that SSH or a normal remote reboot is impossible.

The B-43 implementation is prepared:

- `phxwaked` checks the actual wait status (nonzero exit, signal, or launch/wait failure), logs
  it, and invokes a dedicated recovery helper once. Subsequent wake notifications do not retry
  the GPU setup in that daemon lifetime, including when the recovery helper itself fails.
- `phxwake-recover.sh` persists startup OFF, removes the one-boot desktop and M2 requests,
  atomically restricts the Metal allow list, clears and commits display arming, flushes records,
  then requests `shutdown -r now`. It performs no GPU/register access and never opens the gates.
  If preparing the fallback or flushing it fails, no reboot is requested. A failed restart command
  is reported; there is no retry loop or forced power cut.
- The obsolete `killall shutdown` is removed. The installed RX16 clock-policy difference is
  preserved in the staged wake script.

**Validation:** 16 new cases pass: the actual C power callback compiled with fake command
execution covers success, exit failure, signal, launch/wait failure, and failed recovery;
11 isolated shell cases cover next-boot state, ordering, already-absent arming, and preparation/
restart failures. The existing seven wake-helper scenarios also pass. The real daemon builds
with `-Wall -Wextra -Werror`. All power and NVRAM actions in these tests are mocked.

**Initial deployment attempt:** `sudo -n` reported that a password was required before executing
the installer. No installed files changed in that attempt. The three staged files and original
daemon/wake-script backups are under
`/Users/batuhankaraca/rx16-build/out/claude-wake-recovery-20261115-100422`.

**Installed at 10:43:40 CET after the user refreshed sudo.** The reviewed installer verified
the candidate and original hashes, atomically installed `phxwake-recover.sh`, `phxwake.sh`, and
`phxwaked`, and reloaded only `local.phxwake`. New daemon PID 18556 is running and reports waiting
for wake notifications. Both installed shell scripts passed their isolated tests (23 total,
including the compiled production C callback). Boot UUID remains
`90D91CA1-30D1-4486-88A9-AB53C37B6F90`, live kernel is b56, and WindowServer PID remains 203.
DMA unsafe, TLB timeouts, quarantined clients, VM faults, and kernel-text hits are zero. GPU
startup remains OFF; no desktop request is armed. No sleep, GPU setup, or reboot was triggered
by deployment. The log does contain an earlier 10:42:55 wake, whose old helper returned because
startup was OFF; that is not validation of accelerated GPU sleep/resume or the new recovery path.
The installer also provides a hash-checked `--rollback` for the original daemon and wake script.

This is a bounded fallback for a helper that returns failure. A helper stuck in GPU MMIO, a
blocked filesystem sync, or a kernel unable to complete normal shutdown can still prevent
recovery. Real S4/restart behavior remains untested, and B-40/B-41 remain open.

Claude's scratch-register proposal is a candidate experiment, not a release condition already
satisfied. Before using it to reclaim memory, establish the register's reset/retention behavior,
exclude firmware/software overwrites and invalid reads, identify which DMA engines the observed
reset covers, and correlate it with a trustworthy hibernation/reset epoch. A changed token plus
a generic wake notification is not sufficient. No scratch-register or kernel changes were made.

The next hardware stage remains a normal boot into b58 followed by headless validation.

## b58 headless hardware validation completed, 2026-11-15 11:02 CET

The user restarted normally and renewed sudo for the guarded test. Boot UUID is
`D6CE4C8E-7457-479D-8C5B-0EE3E8CE37B5`; the live PhxBringup UUID is the staged b58
`D3714925-7E7C-335A-AC06-B25554BF0577`. IORegistry reports build 58 and the 100000 us
TLB deadline. The automatic post-boot check passed at 10:47:25 with flight recording ready,
C6 off, watchdog and kernel-text guard on, and all safety counters zero. Recorder v8's
heartbeat/telemetry streams are fresh and match this boot. The installed Metal plugin remains
UUID `2DBD4D8A-1042-3D94-B9F1-DC0E2B9D0DAE` (20-second WindowServer policy).

The one-shot helper checked AC power, the live RX16 memory layout, unchanged firmware inputs,
startup OFF, absent display arming/services, and zero BO/safety counters. Firmware, GART,
compute/gfx queue self-tests and adoption succeeded; claim completed at 10:50:24. Headless
publication completed at 10:51:24. GPU initialization was performed exactly once in this boot.

The same probe binaries used for b56 were copied into the new evidence directory:

- Initial compute and render probes passed and reported native ABI build 58.
- Forty sequential compute/render pairs and five batches of four concurrent clients passed:
  **102 successful workloads** including the initial probes. The 100-workload phase lasted
  202.3 seconds. Compute values and rendered pixels were checked, rather than just exit codes.
- Both IOSurface paths passed two-second smoke probes (83 copy-path frames and 86 direct-import
  frames), then ran concurrently for five minutes with changing input pixels and full output checks:

| Row bytes / path | Frames | Pixels checked | Longest observed frame |
|---|---:|---:|---:|
| 1152 / GPU copy fallback | 12696 | 629734296 | 3.681 ms |
| 1280 / direct host import | 12885 | 639108885 | 2.409 ms |

The five-minute run checked **25581 frames / 1268843181 pixels**. Driver logs confirm both
transfer routes. These paced probes are not a desktop benchmark or an isolated measurement of
the new BAR instrumentation's overhead.

During the surface run, sampled BO memory stayed at 26152960 bytes, then returned to zero;
deferred BOs also ended at zero. Overall BO peak was 49590272 bytes. DMA unsafe, TLB timeouts,
quarantined clients, VM faults, kernel-text hits, hang kills, and busy closes remained zero at
the recorded checkpoints. Maximum recorded TLB ACK wait was **1 us**, with zero slow ACKs.
Headless=1, display arming=0 and display pipe=0 throughout. WindowServer PID 203 and the boot
UUID did not change; the supervisors detected no new Kernel/WindowServer report. All probe and
supervisor processes exited. Startup stays OFF and the allow list remains tests-only.

The previous boot's **v2** flight record also survived this restart: 1048576 bytes, SHA256
`3aedad5c7157692b58ddbe69e6aab27d62afb5d429dcdd007b37b75b22db1d36`, boot sequence 8.
All 4096 retained events have matching commit markers, no incomplete events or active slots
were decoded, and event drops are zero. The 1165246 nested-slot skips are reported, not hidden.
The raw driver's snapshot hash remained unchanged after the b58 workloads. This validates
preservation of that earlier b56 record; it does not prove complete current BAR coverage or
exclude a stall hypothesis.

Evidence, exact test helpers/binaries, per-workload output, recorder samples and results:
`/Users/batuhankaraca/rx16-build/out/b58-validation-20261115-105001`.

**Acceptance is limited to normal headless workloads and diagnostics.** No busy-close quarantine
was induced, no missing ACK/hang was forced, and accelerated desktop, reset and S4 recovery are
not validated. B-40/B-41 remain prerequisites for long-use/S4 acceptance. B-43's installed failure
fallback has not been exercised by a real failed wake. Historical panic causality remains unproven.

## b59 deferred quarantine reclamation, installed for next boot at 11:37 CET

The b58 headless baseline exposed no quarantine, so it could not validate the unresolved B-40
lifetime path. b59 now transfers the closing client's existing BO and zombie arrays into its
provider-owned VM context. This needs no allocation during teardown and retains no user-client
object. Host imports remain prepared, descriptor references remain held, and memory stays charged
after the client itself is destroyed. Invalid ownership/reservation state stops DMA and retains
the resources instead of allowing reuse.

The existing 500 ms recovery tick can reclaim one held context after its last fence retires.
Retirement, page-table clearing, TLB acknowledgement and reservation detachment happen under
`gpuLock`; descriptor completion/release and metadata freeing happen outside that lock. A failed
ACK preserves reservations and enters the existing global DMA-stop state. Hardware-VMID selection
and hang recovery now share this serialization, preventing a stale hang decision from killing a
new owner of a recycled VMID. No fence/BAR read is added by reclamation when no held record exists.

The sleep callback may repeat this cleanup while the GPU is still powered, before acknowledging
power-down. If a context remains pending when queues are frozen, it stays held across wake and
queue re-adoption remains refused. A wake notification, adoption request or later fence read is
not proof of a reset. This reduces B-41's completed-context case; it does **not** implement a
verified reset contract or establish RX16 S4 support. The previously installed B-43 returned-error
restart fallback is unchanged.

Diagnostics now distinguish `phx_mem_quarantined` (currently held closed clients),
`phx_mem_quarantine_total` (cumulative holds) and `phx_mem_reclaimed` (cumulative verified releases).
`phx_mem_deferred` remains the existing cumulative BO-defer counter, not an active-memory gauge.
Flight events 15/16 decode as CTX_HOLD/CTX_RECLAIM; the old kernel text decoder's off-by-one bound
also no longer hides CTX_HOLD. Recorder v9 persists the new counters and keeps them null when the
loaded kernel does not provide them. Post-boot and one-shot helpers require clean b59 recovery
counters before a new b59 hardware test.

All **12 regression programs passed**. The production-method DMA suite now passes **57 scenarios**
with AddressSanitizer/UndefinedBehaviorSanitizer, including client destruction before reclamation,
mixed imported/allocated/zombie BOs, failed/late ACK, suspended and unavailable queues, immediate
reclamation during ownership handoff, context reuse before the old close returns, duplicate
teardown, pre-sleep drain, pending work across wake, and 20 quarantine/reuse cycles. Hardware is
simulated in these tests. Recovery-window tests preserve the 3/6-second stages; all existing
bootstrap, flight, recorder, startup, wait-deadline and wake-error suites also pass.

The release build succeeded with the same seven existing shadow/signedness warnings. Its only
new undefined symbol is `_OSDecrementAtomic`, declared in MacKernelSDK and verified as an export
of this installation's `/System/Library/Kernels/kernel`; the existing libkern dependency covers
it. The staged and installed bundle passed ad-hoc signature verification and plist validation.

- Next-boot b59 UUID: `1E74EB80-71FE-3F3F-BB15-B382E73C60E1`.
- Signed binary SHA256: `9c3001073a1f75686c76859b052dae129e69b2bb24b6c7f8530f79976a0f1234`.
- Exact b58 backup: internal ESP `EFI/OCT-SLEEP/Kexts/PB58SAVE`, plus an independent copy in the
  evidence directory. Existing b54/b56/b57 backups remain intact.
- OpenCore config SHA256 remains
  `8db09bc95c2f7ce982104a27b89f1bb6f5e2807994e3cf1de6464269d97911ce`; only the reviewed kext bundle
  was replaced. The internal ESP identity/root physical store were checked and the ESP unmounted.
- Recorder, post-boot checker and dormant startup helper were replaced with hash-checked copies;
  recorder v9 restarted gracefully as PID 6837. No plugin or PhxAccel change was made.

The post-install check at 11:38:04 CET passed on the **still-loaded b58** and unchanged boot UUID
`D6CE4C8E-7457-479D-8C5B-0EE3E8CE37B5`. Fresh v9 heartbeat/telemetry match this boot. Safety counters
and held BO memory remain zero; the new b59-only counters are correctly null. Headless=1,
display arming=0, display pipe=0, WindowServer PID=203. Startup stays OFF, the allow list stays
tests-only, and no desktop one-shot or `phxfb-boot` NVRAM value is armed. The previous 1 MiB raw
flight record retains SHA256 `3aedad5c7157692b58ddbe69e6aab27d62afb5d429dcdd007b37b75b22db1d36`.
No GPU setup, sleep or reboot was triggered by this deployment.

Evidence, signed candidate, exact backups, source snapshot, test results, deployment manifest
and hash-checked `install.py --rollback`:
`/Users/batuhankaraca/rx16-build/out/b59-reclaim-20261115-112924`.
The rollback helper requires the verified internal ESP mounted and startup still OFF; it retains
the displaced b59 bundle as `PB59SAVE` and restores the previous three userland files.

**Next gate:** restart normally to load b59, verify its live UUID and counters, initialize
headlessly once, then repeat normal workloads before a bounded busy-close/reclamation experiment.
The hardware experiment must observe hold/reclaim counters, memory returning to baseline and
context reuse; a successful normal workload alone does not establish this path. b59 hardware
validation, forced-failure behavior, accelerated desktop and RX16 S4 remain pending. Historical
panic causality remains unproven.

Claude's later visible review (10:07:28 UTC) was also checked. Its proposal to exercise busy close
on hardware is accepted as the next gate after the b59 baseline; the proposed abrupt-client-exit
experiment must be bounded and must verify both hold and reclamation. The diagnostic concern
about nested-slot skips is valid, with a terminology correction: these count failed acquisitions
of an active-access slot, not drops from the independent 4096-event ring (whose drop count was
zero). The first owner's outer scope remains recorded, but nested/concurrent access detail can
be missing. The current record cannot attribute those 1165246 skips by access type, so claiming
they were all harmless SMU polling would be unsupported. Classifying skipped access types or
adding bounded secondary slots remains a B-37 diagnostics follow-up before desktop experiments;
neither full flight coverage nor a historical root cause is established by b59.

## b60 response to Claude's locking review, installed for next boot at 12:02 CET

Reviewed the complete local report
`/Users/batuhankaraca/Documents/RX16-codex-devir/claude_b59_inceleme_2026-11-15.md`
(visible reply at 10:47:26 UTC). The machine had not restarted: b58 was still loaded, while b59
was the pending EFI bundle. The report correctly found an interaction missed by the earlier
single-threaded tests. This is now tracked as B-44; no physical watchdog reset from this specific
interaction was observed.

**Finding 1 accepted and fixed.** b59 correctly serialized hang decisions against VMID reuse, but
`gpuSubmit` and `vmBind` still polled fences while holding that same lock, each for about two
seconds. b60 keeps serialization through the recovery decision and doorbell publication, makes
VMID selection a single nonblocking attempt, and moves submission polling into `IOSleep(1)`
outside `gpuLock`. Ring/history capacity and VMID availability share one two-second elapsed-time
budget. After every unlocked wait, the sender rechecks DMA safety, context reservation, selected
queue, ring capacity and power state. A failed TLB ACK returns NotReady immediately after the
existing global stop; it does not masquerade as ordinary queue pressure.

The review also exposed a power-state gap: previously, submissions could still enter during
`isSleeping`, before `suspended` was set at the end of the drain. b60 sleeps senders on the existing
resume event throughout both states, releasing the mutex while asleep. The wake callback notifies
waiters, but they recheck the flags and remain asleep until queue adoption clears `suspended`.
Power suspension does not consume the active backpressure budget. Existing uninterruptible
power waits remain dependent on resume/recovery; b60 does not promise recovery from a failed wake.

The watchdog remains on the same timer with the same 30-second policy. Moving its feed to another
thread could conceal a wedged recovery path by keeping the machine alive indefinitely; that
policy was not changed. Removing these two locked polling loops does not establish a strict
upper bound for every other lock holder, scheduler delay or stalled hardware access. Recovery's
normal 3/6-second stages remain unchanged.

**Finding 2 deferred as a separate hardware experiment.** An extra wave kill before sleep could
help a closed context retire, but this has not been tested during RX16's power transition. The
existing periodic recovery already kills waves at its configured stages, and later dispatches
can launch new waves after a kill. No new unconditional pre-sleep or immediate-on-close kill was
added. Fence retirement and TLB acknowledgement remain mandatory. Pending quarantine across
power-down still blocks adoption, so B-41 remains open; B-43's normal-restart fallback is unchanged.

**Finding 3 accepted as a required hardware test, not a confirmed lifetime bug.** In Apple's
published XNU source, preparation creates UPLs retained in the descriptor, and completion commits
and deallocates those saved UPLs without consulting the original task's address map. This supports
the deferred-completion design but does not replace testing this installation's kernel. The
inspected revision is `f6217f891ac0bb64f3d375211650a4c1ff8ca1ea`; the running kernel is
`xnu-12377.161.14~5`, which was absent from the first 100 published tags (latest listed 12377 tag:
12377.121.6). We therefore do not claim an exact source/binary match. See Apple's
[preparation and completion implementation](https://github.com/apple-oss-distributions/xnu/blob/f6217f891ac0bb64f3d375211650a4c1ff8ca1ea/iokit/Kernel/IOMemoryDescriptor.cpp#L4173).

**Finding 4 retained intentionally.** Losing a live client's reservation is an invariant failure;
global DMA stop and retention are preferable to releasing possibly reachable memory. Duplicate
close/free remains covered and does not trigger this path.

The new regression test extracts the real `gpuSubmit`, `vmBind`, `hangCheck`, fence, retirement
and ring-write methods. It uses real mutexes/condition variables and two submitter threads with
fake BAR memory. **16 scenarios** cover full history, ring-byte pressure, all hardware VMIDs busy,
recovery running while senders wait, independent and combined deadlines, changed ownership,
global stop, queue reselection, power transitions, missing ACK and the immediate-success path.
All pass with AddressSanitizer/UndefinedBehaviorSanitizer and separately with ThreadSanitizer.
The b59 negative control compiles, then fails specifically at the locked-polling assertion.
These are host-side concurrency tests; they do not emulate XNU scheduling or prove hardware
recovery timing. All **13 regression programs pass**, plus the separate TSan run, including the
existing 57 lifetime scenarios. The kernel build passes with the same seven existing warnings;
undefined kernel imports are unchanged from b59.

Next-boot b60 was installed at **12:02:33 CET**:

- UUID `2DAC9545-61C8-3680-8DAD-9BE96BF7FE36`.
- Signed binary SHA256 `7fd3f287868c3b3449c3f02bf5ba653af939bfd3609b5607242b47be753593bd`.
- Previous b59 retained as internal ESP `EFI/OCT-SLEEP/Kexts/PB59SAVE`; b58 remains `PB58SAVE`.
  An independent exact b59 copy is also in the evidence directory.
- OpenCore config hash unchanged; candidate and installed bundle signatures/plists verified.
  The checked internal ESP was unmounted after installation.
- Only the post-boot checker and dormant startup helper changed in userland. Recorder v9, the
  Metal plugin, PhxAccel and the wake daemon remain unchanged. Startup remains OFF.

Evidence, the original report, pinned XNU source, exact test/source snapshots, negative control,
signed candidate, backups and reviewed installer/rollback:
`/Users/batuhankaraca/rx16-build/out/b60-review-20261115-115532`.

The next hardware stage now loads **b60**, superseding the pending b59 boot. First verify a clean
boot and normal headless baseline, then test bounded busy close with both allocated BOs and a
direct host import. To exercise natural reclamation, enqueue the entire bounded workload before
terminating the test client, measure completed versus remaining fences, and ensure remaining
work exceeds the two-second close drain while individual fence progress stays below the hang
threshold. Killing after only two 0.5-second submissions would not reliably create quarantine.
Require quarantine-total/reclaimed increments, active quarantine returning to zero, memory back
at baseline, CTX_HOLD/CTX_RECLAIM evidence and repeated VMID reuse. A long/stalled workload and
multiple-sender contention are separate later experiments; an infinite loop is not the initial
test. Imported-memory release after process death, b60 hardware recovery, accelerated desktop,
S4 and B-37's skipped-access classification remain unvalidated. No GPU initialization or reboot
was performed during this review.

Post-install checks passed on the unchanged b58 boot
`D6CE4C8E-7457-479D-8C5B-0EE3E8CE37B5`. WindowServer remains PID 203 and recorder v9 PID 6837
has fresh heartbeat/telemetry. Held BO memory, DMA unsafe, TLB timeouts, active quarantine, busy
closes, hang kills, VM faults and kernel-text hits are zero. Headless=1, display arming/pipe=0;
the b59/b60-only recovery counters remain correctly null on b58. The previous raw flight record
retains SHA256 `3aedad5c7157692b58ddbe69e6aab27d62afb5d429dcdd007b37b75b22db1d36`. No new
Kernel/WindowServer diagnostic report appeared after this review began.

## Claude's b60 addendum and canceled-sleep gap (B-45)

The latest visible Claude reply at 11:09:13 UTC and the appended b60 section of
`/Users/batuhankaraca/Documents/RX16-codex-devir/claude_b59_inceleme_2026-11-15.md`
were reviewed. Claude independently reran the 16-scenario contention test and reported matching
EFI binary UUID/hash, valid signatures/configuration, preserved backups and startup OFF. Its
code review agrees with B-44's fix, the sleep-admission change and the decisions on the earlier
four findings. These are review/test confirmations, not hardware validation of b59/b60; neither
had been loaded on RX16 when this addendum was checked. Live build remained b58 in boot
`D6CE4C8E-7457-479D-8C5B-0EE3E8CE37B5`.

The new observation is valid as a **conditional state-machine gap**: if `setPowerState(0)` freezes
ready queues but power loss/reset does not happen before a wake, `setPowerState(1)` clears
`isSleeping` while preserving `suspended`. That preservation is intentional until adoption.
However, the installed wake helper treats any nonzero GRBM_STATUS as success and does not check
whether submissions are still held. No adoption occurs on that branch, and the daemon's B-43
fallback only handles a failing helper. The gap can exist without a quarantined context, so it
is tracked separately from B-41 as B-45.

An additional inspection found that `kIOMessageSystemWillNotSleep` calls only
`resumeClear("sleep called off")`; it never calls `runWake`. Merely changing the helper's early
return would therefore leave the explicit cancellation callback uncovered. Whether this platform
can deliver either sequence after the driver's queue-freeze callback remains a hardware question.

Three isolated reproductions were run, with no GPU, NVRAM, installed-file, EFI, sleep or reboot
actions:

1. Extracted production `setPowerState` code, with fake powered queues and all work retired:
   power state 0 then 1 without adoption leaves `suspended=1`, `isSleeping=0`, `ready=1`, with no
   quarantine or DMA stop. The harness passed AddressSanitizer/UndefinedBehaviorSanitizer.
2. The **installed** RX16 wake script, with isolated paths and mocked commands, returns 0 for
   GRBM_STATUS `0x00000001` without calling bring-up or checking a queue/power-state counter.
3. The actual compiled daemon callback, with external command execution intercepted and no
   configured boot-menu routing, handles `kIOMessageSystemWillNotSleep` with zero wake-helper
   and zero recovery-helper calls. Compilation passes `-Wall -Wextra -Werror`.

Evidence and reproducible harnesses:
`/Users/batuhankaraca/rx16-build/out/canceled-sleep-review-20261115-121411`.

**Decision:** b60's startup-OFF headless baseline remains the next hardware gate. No production
code or installed files were changed for this addendum. B-45 must be addressed before accepting
S4: make cached driver queue/power state observable, handle both explicit cancellation and wake,
and resume retained queues only under a verified hardware-retention contract. Unknown or unsafe
state must be reported as failure to a bounded fallback, rather than accepted as success. Blindly
clearing `suspended`, rerunning bring-up over an unverified live queue, or treating a nonzero
GRBM_STATUS as proof would bypass the existing ownership protections. Actual canceled-sleep
reproduction, retained-state recovery and the fallback's hardware behavior remain unvalidated.

## b60 live baseline and busy-close reclamation, 2026-11-15

**b60 is now loaded, and natural awake reclamation has passed on RX16.** Boot
`DD96C13C-95A4-4027-B543-E26C289F2DAA` began at 12:18:24 CET. Loaded PhxBringup UUID is
`2DAC9545-61C8-3680-8DAD-9BE96BF7FE36`, matching the signed installed binary from the b60
review. b59 was never loaded separately. After refreshing sudo, the layout-checked headless
helper initialized the GPU once at 12:24:03 and completed publication at 12:25:07. No second
initialization, sleep, desktop arming or reboot was performed.

The normal baseline passed:

- Two initial compute/render probes, then 80 sequential and 20 four-client concurrent jobs:
  **102 compute/render jobs**, with all expected values and pixels correct. The 100-job phase
  lasted 202.3 seconds. BO memory returned to zero after each group.
- Both IOSurface paths passed short probes and then **300 seconds concurrently**. The
  1152-byte row exercised GPU copies: 11,758 frames / 583,208,558 checked pixels, maximum
  frame time 4.028 ms. The 1280-byte row exercised direct host import: 11,952 frames /
  592,831,152 pixels, maximum frame time 2.815 ms. Driver logs confirm both routes.
- Combined soak: **23,710 frames / 1,176,039,710 checked pixels**. Sampled live BO memory
  was 26,152,960 bytes during the soak and zero afterwards. No quarantine was induced in
  this normal phase. Maximum TLB ACK wait was 4 us; slow ACKs and timeouts were zero.

### Bounded process-death test

`tools/mtlprobe/closeprobe.m` adds a finite atomic-increment compute probe, compiled as
`mtlprobe` for the existing test allowlist. It accepts only NVMTL devices, 1–16 jobs and a
bounded iteration count. It never spins waiting for a CPU flag. A supervisor outside the
test process monitors safety counters and terminates only its own child. Its hold mode
expires after 15 seconds and otherwise drains normally; a missing submission proof stops
the experiment without blindly killing an uncalibrated workload.

Each backing was calibrated from a short dispatch. At 20 million increments, a single job
took 0.354409 s with allocated memory and 0.355063 s with direct host memory. Sixteen jobs
drained normally in 4.597077 / 4.597919 s, and every output counter matched. Both driver logs
showed 16 parts submitted ahead with a peak of 16 in flight. These are Vulkan submission
receipts, not an assertion that Metal `commit` alone proves native queue publication.

For the killed cases, the supervisor waited for those 16 submission receipts and the probe's
hold marker, then sent SIGKILL to its own child. The kernel subsequently reported a closed
context with outstanding work, holding its memory, and later reclaiming that same context,
PID and sequence **after retirement and TLB ACK**. This independently establishes actual
pending GPU work beyond the close drain. No hang kill was needed.

**Twelve cases passed**, alternating six allocated-buffer clients and six direct host-import
clients. Each host case imported the caller's aligned 65,536-byte allocation; the log explicitly
confirmed `IMPORTED`, and copy fallback would have stopped the test. All 12 traces contain
multiple samples with the child reaped as SIGKILL while active quarantine was one and its
BO memory remained held. Allocated cases held 22,757,376 bytes; host cases held 22,822,912.
All cases ended with zero active quarantine and zero BO bytes. Cumulative quarantine,
reclaimed and busy-close counters each reached 12. Kernel messages identify the same reused
context (1); this demonstrates successive reuse without exhausting the eight hardware VMIDs,
not simultaneous pressure on all eight VMIDs.

The repetition wrapper initially stopped after the fourth successful case because it required
the **first** child-reap sample to already show active quarantine. In that trace, sysctls had
been sampled just before ownership handoff, followed by `waitpid`; the next 19 observations
showed the dead child and held memory together. No memory was prematurely released. The
wrapper was corrected to require a witnessed dead-and-held interval, and the remaining eight
cases completed. Original logs and the observation audit are preserved; no failed GPU run was
discarded or silently replayed.

After all 12 cases, fresh compute, render and both surface-route probes passed. This brings
the ordinary compute/render total to **104**. Final DMA-unsafe, TLB-timeout, VM-fault,
kernel-text-hit, hang-kill, slow-ACK and deferred-free counters remained zero. Maximum TLB
ACK wait was 25 us. Peak BO accounting across the whole run was 49,573,888 bytes; current
accounting was zero. WindowServer remained PID 203 and no new Kernel/WindowServer diagnostic
report appeared in this boot. Startup OFF remains present, the desktop one-shot and
`phxfb-boot` are absent, headless is one and both display acceleration gates are zero.

### Logging evidence and remaining limits

Recorder v9 (PID 332) has fresh heartbeat and telemetry for this boot. Its saved samples include
the real quarantine transitions and the final **12 total / 12 reclaimed / 0 active / 0 bytes**
state. These cumulative totals are expected history, not twelve currently held contexts.
Kernel hold/reclaim messages were captured from `dmesg`; the equivalent query through unified
logging returned no matching messages. Per-case copies preserve the messages before the kernel
ring overwrites them.

The previous **b58** boot's 1 MiB raw flight record is preserved with SHA256
`08c941e75eeb177420600594b648fcee7254566e1d7e443d7353918f1122f103`, unchanged after all tests.
All retained 4096 events have committed markers; incomplete events, active CPU slots and event
drops are zero. Its 224,315 slot skips are distinct from event-ring drops and still limit access
coverage. The current ABI exports previous-boot raw data only: current-boot raw
`CTX_HOLD`/`CTX_RECLAIM` entries were **not** decoded in this run. Kernel messages and persisted
counters validate the exercised cleanup path; flight-event persistence remains a separate
diagnostic check. B-37's nested/skipped-access classification is still open.

**Scope:** B-40's natural awake reclamation, including process death with direct host imports,
is verified. Forced delayed/missing ACK, stalled-work recovery, ring/VMID-pressure recovery,
accelerated desktop/WindowServer deadlines, canceled sleep (B-45), pending quarantine across
S4 (B-41), and the wake-failure reboot fallback remain unvalidated on hardware. These results
do not prove the cause of the historical crashes or establish S4/desktop acceptance.

Evidence: `/Users/batuhankaraca/rx16-build/out/b60-validation-20261115-121939`.
`validation-result.json` indexes all cases and their kernel evidence; `compute/`, `surfaces/`,
`close/` and `after/` contain the probe binaries/sources, calibration, original supervisors,
per-case logs, observer audit, post-reclamation checks and recorder samples. `SHA256SUMS`
covers the finalized evidence. The user's untracked `RX16_DEVIR_2026-11-13.zip` was untouched.

## b60 hang recovery on hardware (Claude), 2026-11-15

Run on the live b60 headless GPU of boot `DD96C13C-95A4-4027-B543-E26C289F2DAA` (GPU initialized
once at 12:24 by Codex's helper; startup OFF, WindowServer PID 203 not on the GPU). No kernel, EFI,
NVRAM or installed-file change. Probe: `tools/mtlprobe/stallprobe.m`, built as `mtlprobe` (the
built-in test allowlist). Every workload is finite: the `long` dispatch is one lane doing 450 M
atomic increments, about 8 s if nothing recovers it, so a failed kill cannot wedge the GPU forever.

| Phase | What | Result |
|---|---|---|
| cal | 4 short jobs | 4/4 correct, no kill |
| h1 | one long dispatch alone | killed 3.14 s after commit (`gfx queue stuck 3000 ms at seq 48342: killed the waves of VMID 8`); counter 216.8 M of 450 M |
| post1 | 16 short jobs | 16/16 correct |
| h2 | long + 5 burst clients launched 0.5 s later | killed at 3.43 s; the clients' device setup waited behind the stall (`dummy zero-fill did not complete — vkWaitForFences -> 2`), then 80/80 correct after the kill. No back-pressure: the clients were still initializing during the stall |
| post2 | 16 short jobs | 16/16 correct |
| h3 | 5 clients prepared first (READY), long committed, gate opened 1.57 s later: 80 jobs committed during the stall | kill 3.10 s after the long commit, VMID 13 (the long client) only; all 80 burst jobs correct, finished just after the kill; no submit timeout |
| post3 | 16 short jobs | 16/16 correct |

Final: `phx_hang_kills` 3, DMA unsafe / TLB timeouts / VM faults / quarantine / BO bytes 0, TLB ACK
max 25 us, watchdog state 1 throughout, no new Kernel/WindowServer report.

What this shows: the 3 s kill stage works on RX16 with b60's lock changes, also while five other
clients are committing, and targets only the stalled VMID; the GPU and later clients are healthy.
What it does not show: that submissions actually waited inside `gpuSubmit` (81 submissions exceed
the 63-entry history, but no counter exists; a b61 counter would settle it), the 6 s kill-all stage,
an unrecoverable stall, VMID pressure, or a desktop/WindowServer deadline.

New finding **B-46**: all three killed submissions completed with `MTLCommandBufferStatusCompleted`
and no error, carrying a partial result (215–238 M of 450 M). The application is not told its work
was cut short. Linux marks such a job guilty and its context lost.

Evidence: `/Users/batuhankaraca/rx16-build/out/claude-hang-20261115-125714` (`run_stall.py`,
`run_h3.py`, `samples.jsonl`, per-client stdout/stderr/driver logs, `result.json`, `SHA256SUMS`).

## b61: driver GPU state, wake decisions, back-pressure counters, reclaim probe (Claude), staged 2026-11-15

Follows Codex's review order (B-45 and read errors first, then end-of-work data checks, then
multi-client experiments). Separate commits:

- `8ec55b7` **debug.phx_gpu_state** (b61): bits 1/2 compute/gfx queue adopted, 4 sleep drain, 8
  submissions held for re-adoption, 16 DMA unsafe, 32 closed-client memory held, 64 valid. Published
  under `gpuLock` at every queue/power transition; reading it touches no register.
  `phx_gpu_freezes`/`phx_gpu_resumes` count the transitions; `phx_submit_waits`/`phx_submit_busy`
  count submissions that waited for capacity and those refused after the 2 s budget (B-44 evidence).
  The lifetime harness now asserts the exported state after sleep (`held|sleeping`) and after a wake
  without re-adoption (`held`, the B-45 state); the contention harness asserts the counters.
- `15f02f7` **wake helper** decides from that state (B-45) and treats unreadable state as failure.
  Concretely, `phxctl regs` prints `0x02004: (error) 0x00000000` and exits 0 on a failed read, and
  prints nothing when it cannot open the driver; the b60 helper took both as a running GPU and
  exited 0 (Codex's finding, confirmed in `tools/phxctl/phxctl.c`). Exit codes: 3 state unreadable,
  4 still sleeping 5 s after the wake, 5 accelerator present but queues neither adopted nor held,
  6 DMA unsafe, 7 GRBM read failed/malformed, 8 held on a GPU that kept its power (retained-state
  resume not implemented), 9 bring-up returned but the driver does not report both queues adopted
  and nothing held. With startup OFF a held test GPU is only logged. `phxwaked` also runs the helper
  on `kIOMessageSystemWillNotSleep`; its latch still blocks a second bring-up after a failure.
- `ba13049` **debug.phx_reclaim_probe** (off by default): just before a reclaimed client's BO is
  completed/released, outside `gpuLock`, only a BO starting with a 16-byte test marker is read, and
  only the slot words its header declares; results in the log and `phx_reclaim_probe_hits/slots/good`.
  `stallprobe mark allocated|host` writes such a buffer and holds 15 s so a supervisor can kill it with
  work queued. As Codex noted, correct values support but do not alone prove the absence of early
  release; they are read together with the hold/reclaim counters and messages.
- `bb8a0da` startup helpers require b61; recorder samples the new counters (null on b60).

All 13 regression programs pass (lifetime 62 scenarios, contention 16, wake helper 19, daemon 18).
Kernel builds with the same seven warnings. Staged, signed and checked (not installed):
`/Users/batuhankaraca/rx16-build/out/claude-b61-20261115-131355` (b61 UUID `704FC011-B51A-3B03-9035-91C49C6BF118`, `install.py` check/--apply/--rollback;
b60 would be kept as `EFI/OCT-SLEEP/Kexts/PB60SAVE`).

### Codex's review of the staged b61 (12:27 UTC) and the fixes

Codex found five gaps, all reproduced in isolation; each is fixed in its own commit:

1. Canceled sleep could run a full bring-up (held queues, GRBM_STATUS 0, which proves no reset).
   `bf55190`: `phxwaked` passes `wake`/`cancel`; held after a cancel is a failure (exit 10), never a bring-up.
2. Only the gfx queue's re-adoption released held submissions; the compute queue kept its pre-sleep
   `ready` bit and old ring, and the exported state claimed both adopted. Pre-existing. `ff06edb`: the
   freeze marks adopted queues stale; release only when none is stale; exported bits exclude stale queues.
   `test_resume_gate.py` (6 scenarios on the real `setPowerState`/`adoptQueue`); the earlier b61 fails it.
3. The installer's `--rollback` refused a partially applied install. Rewritten: it classifies the kext slot
   (untouched, swapped, between the two renames) and each file (old/new), refuses unknown states before any
   change, never deletes a bundle, and a failed `--apply` rolls back by itself. `test_install.py` injects a
   failure at all 9 apply steps and recreates every interrupted state; all end in exactly the old state.
4. A failed `ioreg` query counted as "no accelerator" (exit 0). `bf55190`: any query failure is exit 2. Also,
   per Codex, `phxboot-off` does not prove the desktop is off the GPU: the panel (PhxAMDFB) decides, and off the
   panel a held/unknown GPU is "recovery deferred" (exit 75), logged by `phxwaked` as not-a-success, no restart.
5. `stallprobe` exited 0 with partial results. `72dff6d`: burst/mark exit 10 on any partial job; `long`
   reports a cut-short job as 11 so the recovery experiment states that expectation.

All 14 regression programs pass (helper 26 cases, the installed b60 helper fails 23; daemon 19; resume 6;
lifetime 62; contention 16). Re-staged at `/Users/batuhankaraca/rx16-build/out/claude-b61-20261115-133402` (b61 UUID `B2B8BA5A-D7C2-35CE-B450-44310124D2FC`, commit `72dff6d`); `install.py`
check passed on the real ESP (state kext-ok, 0 of 5 files new). The earlier staging directory is marked
superseded. Not installed.

### Codex's second review (12:45 UTC) and the fixes

1. The bring-up's exit status was passed through; a bring-up ending in 75 read as "recovery deferred" even
   with the panel on the GPU. `93a5ca5`: bring-up failures exit 20 (original status logged), and `phxwaked`
   believes a 75 only after itself finding no registered PhxAMDFB; otherwise it is a failure (restart).
2. The installer's automatic rollback did not cover the final signature/plist/config checks and the
   service restarts. They are now part of `apply()`: a failure there rolls everything back and restarts the
   services on the old files. `test_install.py` injects failures at all 11 steps, including both of those.
3. Off the panel, lost DMA safety returned 0; it is now "deferred" (75), not success.

28 helper scenarios, 20 daemon scenarios, 6 installer tests; all 14 regression programs pass. The kernel
is unchanged since the staged build (b61 UUID `B2B8BA5A-D7C2-35CE-B450-44310124D2FC`); helper, daemon and
plan were re-staged (commit `93a5ca5`), and the installer check passed again on the real ESP. Not installed.
B-46 (killed work reported as completed) remains open: the probe now detects it, the driver still causes it.

### b61 installed (14:08 CET)

Codex's third review (13:00 UTC) closed its findings and found b61 ready for hardware validation, not for
daily use (B-46 open, sleep/wake unproven). With the user's explicit approval, `install.py --apply`
installed b61 on the internal ESP (b60 kept as `EFI/OCT-SLEEP/Kexts/PB60SAVE`), replaced the five userland
files and restarted `local.phxwake` and the recorder; all five hashes verified, ESP unmounted. Startup stays
OFF and no display arming exists. The next boot loads b61.

## b61 on hardware: headless validation (Claude), 2026-11-15 14:13–14:17 CET

Boot `D839260A-E457-4558-8F8A-881FB31D751E`, loaded PhxBringup b61 UUID `B2B8BA5A-D7C2-35CE-B450-44310124D2FC`.
Post-boot check passed (build 61, flight record ready, all safety and reclamation counters 0, C6 off,
watchdog and kernel-text guard on). `debug.phx_gpu_state` read 64 before the bring-up and 67 (both queues
adopted, nothing held) after Codex's one-shot headless helper (bring-up complete 14:15:26, startup OFF kept).
`~/rx16-build/out/claude-b61-quick/run_quick.py`:

- normal: 16/16 short jobs correct.
- pressure: 5 prepared clients committed 80 jobs while a long dispatch stalled the gfx queue. Wave kill 3.13 s
  after the long commit; **phx_submit_waits +18** (submissions really waited inside `gpuSubmit`, with
  `gpuLock` released), phx_submit_busy 0; all 80 jobs correct; the long job came back cut short (exit 11, B-46).
- reclaim: a marked client killed with 16 jobs queued, once with a 5 MiB Metal buffer and once with a direct
  host import. Each was held after death, then the reclaim probe read **16/16 slots == 20000000** just before
  release, and the context was reclaimed after retirement and TLB ACK (kernel log). The first attempt used a
  64 KiB Metal buffer, which the plugin suballocates from a 4 MiB pool (`NVMTL_POOL_MAX`), so the marker was
  not at the BO start and the probe correctly read nothing; `stallprobe mark allocated` now uses 5 MiB.
- final: 16/16 correct.

End state: DMA unsafe / TLB timeouts / VM faults / kernel-text hits / held memory 0; quarantine total =
reclaimed = 3; TLB ACK max 24 us; WindowServer PID 203 unchanged; no new Kernel/WindowServer report.
Evidence: `~/rx16-build/out/b61-headless-*`, `~/rx16-build/out/claude-b61-quick/run-20261115-141531`
(stopped at the pooled-buffer reclaim) and `run-20261115-141608` (reclaim + final, ALL PASS).

## b61 accelerated desktop froze; E1; b62 installed (Claude), 2026-11-15

**Desktop test (b61, one-boot, WindowServer only on the GPU, SSE copy off):** armed and released 14:18:34;
the record stops ~3 min 22 s later (heartbeat +219.19 s, user space +219.07 s, PhxAccel VBL +219.31 s, last
submit +219.29 s); the next boot (14:22:43) reports the FCH **watchdog** as the reset cause, no machine check
and no panic report. Safety counters (DMA unsafe, TLB, VM faults, kernel text, hang kills, quarantine) were 0 in
the last samples. No active slot was left in either writer; 7095 nested-slot skips mean that does not exclude an
unrecorded access. Submit events only show work handed over, so GPU completion at the end is unknown (Codex).
The scan-out sits at carve-out offset 0 and the display pipe copies frames through a system-RAM alias of it
(`alias: scan-out at BAR offset 0x0 = system RAM 0x340000000`). Checked and rejected: "VRAM" BOs and PhxAMDFB's
VRAM pool are ordinary system memory, not carve-out ranges, so they cannot collide with GART/TMR/flight record.

**E1 (b61, headless, 14:59–15:14):** `frameload` (2560x1600 compute paint + blit copy per frame) ran 900 s:
42182 frames, 0 failed, 0 mismatched, max frame 7.8 ms; no freeze, safety counters 0. The user did not play
video: package power averaged 5.6 W (max 23.6 W), throttler 0. So E1 shows a desktop-sized GPU load alone does
not freeze the machine in 15 min; it does not test the power/CPU-load hypothesis.

**b62** (`57a7636`, flight-record GPU progress) installed 15:16 with the user's approval (b61 kept as
`PB61SAVE`); startup helpers gated on b62 (`837313a`) and installed; E2 armed (one-boot desktop, idle 15 min).

## E2 and E3 on b62 (Claude), 2026-11-15 16:09–16:44

**E2 (idle accelerated desktop):** armed 16:09:10, ran until the display slept (displaysleep 10 min, screen
locked 16:32) with no freeze; only ~1167 frames were copied, since an idle desktop barely updates. So E2 says
little about the active path.

**E3 (moving window):** `tools/anim/wintest 900` (WT_MODE=plain, a window circling 120 times a second;
started with `launchctl asuser`, display kept awake with `caffeinate -d`) began ~16:41:00 at ~55 copied frames
a second. The system stopped ~16:43:25 (record: heartbeat +2092.957 s, user space +2092.799 s, VBL
+2093.176 s, last submit +2093.184 s). Next boot reset cause: `fch_s5=0x00080800 cf9=6` (a CF9 full reset,
not the FCH watchdog); no machine check, no panic report, no `aapl,panic-info`.

b62's progress record answers Codex's question: the GPU was not behind. `gpu_progress` at +2092.960 s:
emitted 68037, gfx fence done 68037. Over the last 4022 submits the completed fence trailed the submitted
sequence by at most 3; the last submit (68093) saw 68092 done.

The record holds one **active PhxAccel slot**: CPU (APIC 0) in display transaction phase `0x204` = kIopCopy|4,
"copying pixels", since +2093.193 s (9 ms after the last submit), after 57786 completed copies. That loop reads
WindowServer's surface and writes the scan-out through PhxFB's system-RAM alias of the carve-out
(`0x340000000`, which maps write-back; the loop uses movnti and an sfence). The b61 freeze record had no active
slot, so the copy may be where the CPU happened to be rather than the trigger. Next: E4, the same moving-window
load with `debug.phxfb_alias=0` (copies through the BAR) set right after the desktop comes up, compared by number
of copies rather than time (E3 stopped after ~8000 motion copies, b61 after ~5900 total).

**E4 (b62, moving window, `debug.phxfb_alias=0` from 16:57:12):** 41 minutes, 74346 copied frames through the BAR
(copy 17–29 ms a frame, ~30 a second), no freeze; package power 19 W average / 36 W max, throttler 4096 in 87 of
484 samples (E3: 23 W / 45 W, 6 of 28). Nine to twelve times the copy counts at which b61 and E3 stopped passed
on the BAR path under similar power conditions. The GPU was less busy (14 % against 32 %) because frames were
fewer, so this is strong but not conclusive evidence against the system-RAM view. Tracked as B-47.
`phxboot.sh` gains `$G/phxfb-alias-off`: when present, the BAR copy path is selected before the display pipe is
armed; without it nothing changes (other machines keep the faster path).

**E5 (b62, BAR copy, real use, 17:40–18:06):** Safari with a muted YouTube video, an animated canvas and real news
pages (served from localhost; YouTube refuses `file://` embeds), plus `tools/anim/userdriver` posting real input
(Accessibility granted by the user): Mission Control, App Exposé, space switches, Cmd-Tab, pixel scrolling,
Notification and Control Center, and app launches (Finder, System Settings, Calculator, Notes), with a circling
window every 5 minutes. The machine stopped at ~18:06:20, two seconds after Mission Control, after ~41000 copies in
E5; next boot reset cause `fch_s5=0x00800800 cpu-shutdown`, no machine check. b62 record: GPU caught up (last seq
495613 saw 495612 done, lag <= 3), one CPU (APIC 10) in the pixel copy since 4 ms before the last submit. With
BAR copies taking ~23 ms thirty times a second, a CPU is inside that loop ~70 % of the time, so this placement is
not evidence; in E3 (alias, ~11 % duty) it was weak evidence. GPU BO memory grew from 0.2 to 2.3 GB during E5.

Conclusion so far: the BAR path is not a fix. The varying reset causes (watchdog, CF9 without panic report,
cpu-shutdown) and the earlier panics fit memory corruption under the accelerated WindowServer workload. A review
of GEMVA unmap and BO free found PTEs cleared, the TLB flushed synchronously and freed memory held until retirement.

**Codex's review of E5 (17:14 UTC), accepted:** E5's video ran ~16 min and the real-input part ~10.5 min (not 26);
the record continued 8–9 s after the Mission Control command, so there is no timing evidence against Mission
Control; `cpu-shutdown` is a reset flag, not a verified triple fault. Codex pointed at the GPU memory growth. The
samples show it steps up when System Settings opens (17:54 825→1733 MiB, 17:58 1259→2184, 18:05 1781→2703, each
falling back only part-way, ~400–500 MiB retained each time); E4 (moving window only) stayed at ~180 MiB for 41 min.
No refusal counters fired (`phx_mem_ref_alloc`/`ref_cap` 0).

**E6 (b62, headless churn, 18:18–18:33):** `tools/mtlprobe/churnprobe` 900 s: 39715 rounds of random pooled /
dedicated Shared, Private and IOSurface-texture resources, filled, chained copies, up to 4 command buffers in
flight, references dropped while work runs; drained every 30 s. 0 failed, 0 mismatched; driver GPU memory after each
drain stayed at 366–393 MiB (no growth); safety counters 0; no freeze. Resource churn including host-imported
IOSurfaces neither froze nor leaked. E1 and E6 used only compute and blits; WindowServer composes with the graphics
pipeline, so E7 runs `tools/mtlprobe/compositeload` (one render pass a frame into a 2560x1600 IOSurface target,
300 alpha-blended textured quads from 8 CPU-updated IOSurface "windows", 60 fps, GPU ~53 % busy).

**E7 (b62, headless compositor, 18:40–18:55):** `compositeload 900 300 8`: 51644 frames (~57/s) of one render pass
into a 2560x1600 IOSurface target with 300 alpha-blended textured quads from 8 CPU-updated IOSurface windows; GPU
~53 % busy (more than WindowServer's 15–35 %); 0 failed, 0 mismatched, safety counters 0, no freeze.

Every headless load so far (E1 compute+blit, E6 churn, E7 graphics pipeline) ran clean; only the accelerated desktop
freezes. Next, single-variable desktop experiments on PhxAccel's WindowServer-only paths with the E5 real-input
session, on the fast (alias) copy path where b61/E3 froze within 2.5–3.5 min. E8: `debug.nvaccel_iop_async=0`
(synchronous swaps instead of the thread-call completion), set right after the desktop comes up. `phxfb-alias-off`
was removed for these experiments and must be restored afterwards.

**Baseline attempt (b62, alias, async on, 19:01):** the automatic run started, but the user closed the test tab
while at the machine, so the copy rate fell to ~7/s and the run was stopped at 19:06 as invalid. The accelerated
session then stayed up without a freeze until 19:51 (45 min, light use). The display had slept (19:44); at 19:51:25
WindowServer aborted in CoreDisplay's display pipe (B-48) and the one-boot guard restarted normally, clearing the
next E8 arming. A narrow `/etc/sudoers.d/rx16-gpu-tests` (exact commands only, added at the user's request) and
`phxboot-experiment` now let the experiments run after a reboot without the user.

**E8 (b62, alias copy, `nvaccel_iop_async=0` applied by phxboot from `phxboot-experiment`, real input):** desktop
armed 19:55:30, workload 19:56:07; the machine stopped ~19:58:15 (≈2 min 10 s of workload), reset cause
`cpu-shutdown`. Record: GPU caught up (last seq 33943 saw 33942 done, lag <= 3), no active slot in either writer,
six CPUs submitting in the last 200 ms. Synchronous swaps did not help: the async completion thread is not the cause.

Summary of desktop runs: alias + activity froze in 2–3.5 min (b61, E3, E8); BAR + moving window survived 41 min
(E4); BAR + video and activity froze after ~16 min (E5); headless loads never froze. The alias path accelerates
the freeze but is not its only condition. An automated chain now tests one setting per boot under the fast
alias + activity baseline (20 min each, crash or survive, then the next): `/Users/batuhankaraca/rx16-build/out/chain-20261115-200137` (`chain.sh`, `list.txt`,
`results.txt`): phx_pm_ms=0, nvaccel_surface_gpu_on=0, phxagdc=0, nvaccel_iop_vsync=0, nvaccel_iop_sse=1.

**The automated chain (20:02–20:17) failed and was stopped.** Two bugs: (1) `local e=$(entry "$1") name=${e%%|*}`
expands `name`/`setting` before `e` is assigned, so each boot ran the previous experiment's setting (the first ran
none); (2) the LaunchAgent the chain wrote at the start of a run was loaded by macOS at once, so a second chain
instance saw `phase=running`, logged a "crash" and rebooted mid-test (the "31 s" result). The user saw restarts and
test windows before Claude was running. All agents, the experiment file and the arming were removed;
`phxfb-alias-off` restored. The only valid result: one run with no extra setting (alias, async on, real input)
stopped after 3 min 53 s with a real `cpu-shutdown` reset, which confirms the alias + activity baseline of ~2–4 min.
From now on Claude starts every workload itself after a boot; a login item may only resume the session, gated to a
fresh boot.

## E9: BAR from the first scan-out (2026-11-15 20:26)

`phxfb-alias-off` set before the boot, so phxboot selected the BAR copy before PhxAMDFB's first scan-out and the
system-RAM alias was never created (no `alias:` line in the kernel log). b62, async swaps on, the E5 workload (video,
`userdriver` real input, moving window). Workload 20:27:38.

**The machine did not freeze.** After 8 min 44 s a different chain ended the run:

1. ~20:36:22, during Cmd-Tab and the scroll after it: GPUVM fault, status `0x0084015b` = VMID 8, client 0 (CB/DB),
   **write**, **mapping error** (PTE not valid), va `0x8001196c9000`, context 1. Two more follow, status `0x0080113b`
   = client 8 (TCP), read, mapping error, va `0x800119a27000` and `0x800119a40000`.
2. hangCheck killed the waves of VMID 8 (fence 85885, 20:36:25), then every wave (20:36:28). The GFX ring never moved
   again: `gpu_progress` emitted 85891, `gfx_fence_done` 85884. Copies (frames) stopped at 15986 from 20:36:25.
3. 20:36:45 WindowServer: `fence wait -> 2 after 20003 ms ... the device is lost, disabling backend`, then
   `[MTLCommandQueue commandBuffer]` returned nil (NVMTLObjects.m `commandBuffer`), and CoreDisplay aborted. The assert,
   read from CoreDisplay's code: `DisplayPipe.mm:1893 commandBuffer "Failed to get a MTLCommandBuffer"` (asserted
   unless the device is removable). The one-boot guard restarted (CF9) at the first WindowServer report.

B-48 (19:51, alias, after display sleep) ended the same way: `fence wait -> 2 after 20003 ms`, device lost,
`command buffer begin FAILED`, the same assert. Both WindowServer crashes are therefore GPU stalls of >= 20 s that the
plugin turns into a dead backend, not display-pipe bugs.

The fault owner text (`faultDescribe`: pid, BO, "inside BO ... FREED" or "UNMAPPED") was lost: PhxBringup's IOLog
does not reach the unified log here and `debug.phx_vm_last_fault` does not survive the reboot. The sampler now records
it.

Candidate root cause: `doBoFree` keeps a BO's pages until the GPU retires the client's last submission (zombies), but
`boUnmapAll` clears its page table entries and flushes the TLB at once; `doGemVa` UNMAP does the same. amdgpu orders
the PTE clear after the BO's fences, and RADV relies on that. A buffer released while the GPU still draws to it gives
exactly this mapping-error write, and soft recovery (SQ_CMD wave kill) cannot restart the ring after it.

## E10 handover: interrupted b63 BAR run (Codex, 2026-11-16)

Claude's session ended at its usage limit before it reviewed B-50 or completed the E10 analysis. The earlier
"running until 00:21" status is stale: E10 started **2026-11-15 23:50:02 CET** and the last durable one-second
telemetry/heartbeat records are **23:58:44.392 / 23:58:44.391**, about **8 min 42 s** later. The session log's last
action is Cmd-Tab at 23:58:42. A new boot was recorded at 23:59. The user did not witness whether the restart was
automatic or manual; neither its cause nor a causal link to Cmd-Tab is established. This is not a passed 30-minute
run. The installed driver was b63 (`9ce4a4e`); the subsequent B-50 working-tree fix was not installed.

Evidence read without changing the experiment or installed system:

- `~/rx16-build/out/e10-b63-bar-20261115/{start.txt,session.log,samples.log,faults.log}`: BAR from the start,
  async enabled; the five-second sampler ends at 23:58:39. Dead mappings currently held = 0, cumulative dead
  mappings = 2735, MAP waits = 74, MAP refusals = 0 in that final sample. These totals show the deferred paths
  were exercised, not that every lifetime was correct. `phx_mem_deferred` is also cumulative, not held memory.
- `/var/log/rx16_telemetry.jsonl`: 505 samples from the workload's boot
  `7C2A4A8F-EF13-40A0-A6EB-3E2A09A43B2C` between start and the last sample. VM faults, hang kills, DMA unsafe,
  TLB timeouts, kernel-text hits, GPU freezes and resumes remain zero. TLB ACK maximum reaches 19 us. Copied
  frames increase from 1776 to 17330 (15554 during the observed workload). There is an unobserved final interval
  after the last sample; these counters cannot exclude a fault during it.
- Accounted GPU BO memory starts at 1332.93 MiB, peaks at 2533.60 MiB and ends at 2126.86 MiB. The System Settings
  visit at 23:52:56 coincides with a rise from 1424.41 MiB to 2475.46 MiB at 23:53:05, followed by a fall to
  2005.50 MiB at 23:53:25. Retained memory growth remains worth isolating; this alone does not prove a leak.
- `/var/log/phxboot.log` and `/var/log/rx16_postboot.json`: new boot
  `FC7429AA-AD6A-4B57-BB3F-3AB4E12EB129`, startup disabled, no GPU initialization. No Kernel/WindowServer report
  for the E10 ending was found in `/Library/Logs/DiagnosticReports`; the newest listed report predates E10.

The recorder preserved 1 MiB of previous flight data under
`/var/db/rx16-evidence/FC7429AA-AD6A-4B57-BB3F-3AB4E12EB129/`, with postboot SHA-256
`1b5224a3bf2d02ad12aba1cff1f8638ebac695f76f418c29dc2825aba4fc074a`.
After the user enabled full access, `previous.json`, the 1 MiB raw record and its SHA-256 file were copied to
`~/rx16-build/out/codex-e10-analysis-20261116/`; the hash matches both the archive and the postboot report.
`decoded-flight.jsonl` there contains 4103 decoded records. The originals and E10's output directory were not changed.

**Decoded ending:**

- Reset flags: `fch_s5=0x00800800 cpu-shutdown`; `mcg_status=0`, no valid machine-check bank. This is the same
  reset flag seen in E5/E8. It is not proof of a triple fault or a specific memory-corruption mechanism.
- Last GPU progress at estimated 23:58:44.918604: emitted = GFX completed = **92342**. The last submit at
  23:58:45.009275 is **92357**, seeing **92356** completed. Across the retained 3993 submits, the gap is 1–3.
  The GPU was progressing through the recorded ending; completion of the final submission is unknown.
- The final VBL heartbeat is 23:58:45.021120, approximately **8 min 43 s** after workload start. New boot time
  is 23:59:06 CET (`kern.boottime`). Watchdog state remains 1 (armed/fed), with user-space alive recorded less than
  one second before the final VBL; the reset flags do not identify a watchdog timeout.
- All 4096 retained bring-up events are committed: 3993 submits and 103 SMU events spanning 23:58:19.205–23:58:45.009.
  No VM fault, fault-owner event 17, wave kill, DMA stop or kernel-text event is present in that retained window.
  Neither writer has an active CPU slot. However, skipped nested scopes total 26794 for bring-up and 754 for the
  accelerator; an empty active-slot set does not exclude an unrecorded access.

This ending does not show E9's fault/stalled-ring/WindowServer chain. B-49's deferred paths were exercised, but b63
with BAR from the beginning still did not finish the desktop workload. The silent reset remains unresolved. B-50
addresses a separate power-transition hazard; the workload telemetry records no GPU freeze/resume, and its uninstalled
fix must not be described as a demonstrated remedy for E10.

Next experiment candidate: retain the installed E10 b63 binary, BAR, async=1, SSE=0, vsync=1 and the same real-input
workload, changing only `phx_pm_ms` to 0. Call this **PM-loop-off**, not metrics-only: `pmTick` then skips `pmStep`,
which includes the frequency policy and GFXOFF/clock-gating maintenance as well as SMU table transfers. Check that
clock-gating state matches E10 (1) before accepting the comparison; PM frequency/temperature/power values become
stale when sampling stops and cannot be reported as live measurements. Continue recording independent heartbeat,
GPU progress, fault/retention counters and memory. No new experiment, installation or reboot has been started.


## E11 prepared and armed (Codex, 2026-11-16)

Following the user's instruction to continue, prepared
`~/rx16-build/out/e11-b63-pm-off-20261116/` and armed one accelerated boot with the installed b63.
`phxboot-experiment` contains only `phx_pm_ms=0`. `phxboot-off` and `phxfb-alias-off` remain present;
`phxboot-desktop-once` is armed and NVRAM `phxfb-boot=1` was read back after force sync.
The installed boot script matches the repository. No kext/EFI installation, commit or reboot was performed.

No workload is registered at login. After the restart, Codex inspects the boot before starting `run.sh`.
Its `check.sh` requires accelerated BAR, async=1, SSE=0, vsync=1, surface GPU=1, PM interval=0,
CG state=1, GFXOFF=0, automatic PM mode and clean fault/safety counters. A failed check prevents the workload.
Current unaccelerated boot correctly fails that check. All four shell scripts pass `bash -n`.
The session script, video/news page and input/window binaries match E10 byte for byte (manifest in the directory).
The new harness uses named sampler fields, omits stale PM readings, refuses to overwrite a prior run and stops
only its own server/sampler/caffeinate processes. Video playback and actual input must be verified after launch.
The original E10 session deadline is retained, approximately 30–31 minutes plus its last iteration.

Status: **armed, not started**. Next boot must be validated before workload launch; no result yet.


## Codex owns execution as well as code (2026-11-16)

The user explicitly delegated reboots, postboot resumption, test execution and reporting to Codex, matching
Claude's earlier workflow; do not ask the user to reopen Terminal or send an "opened" message.
Read Claude's original session and its fresh-boot/one-experiment-at-a-time restrictions before making this change.

Backed up `~/rx16-build/out/resume-agent/` scripts and the login plist under
`before-codex-takeover-20261116-004010/`. The existing `com.rx16.resume` LaunchAgent now calls `resume.sh`,
which starts `resume_codex.py` without opening Terminal or Claude. The supervisor resumes the SAME session
`01a1dc99-98dd-7243-a1a7-04a90ef9e1e0` using `codex exec resume`, full access / never approvals.
A seeded boot UUID prevents an immediate launch on installation; an advisory lock prevents concurrent instances.
Each new boot gets at most one agent turn (bounded retries only for active-writer contention). There is no GPU
workload command, automatic experiment chain or shutdown in the login supervisor. The resumed agent reads
`postboot-task.md`, validates the state and decides when to start the workload.

Seven supervisor safety scenarios pass: same-boot no-op, one launch per boot, concurrent instance rejection,
no retry of arbitrary partial failures, bounded busy-writer retries, contention recovery and corrupt-state rejection.
Re-registering the real LaunchAgent on the current boot printed `same_boot_skipped` and started no second agent.
CLI authentication is present. Existing NOPASSWD rules cover the exact reboot/NVRAM/one-boot commands;
previous flight data is also readable without sudo using `sysctl -b debug.phx_flight_prev_raw` (1 MiB, verified
against the E10 hash). Logs are user-readable, so routine postboot investigation need not depend on a sudo cache.

Remaining prerequisite found before reboot: a zero-second `userdriver session 0` performs no input and returns
`not trusted` in the Codex execution context. Read-only TCC inspection confirms Accessibility was granted to
Terminal, whereas the E11 userdriver path has auth_value=0. Full shell/sudo access does not provide that GUI
permission. Requested the user enable this exact test tool in System Settings; did not modify the TCC database.
The E11 runner now checks this before opening Safari or launching samplers. Reboot/test execution is owned by
Codex once the OS prerequisite is met. E11 remains armed but unstarted; no reboot yet.


## E11 postboot preflight (Codex, 2026-11-20)

The background resume path worked: this SAME Codex session resumed without a Terminal launch.
Current boot `E0893653-6BC7-4DC8-AA3C-89B1E90D9FF6` began at **10:56:34 CET**. The one-boot
PhxAMDFB/accelerator bring-up succeeded, BAR was selected before scan-out, `phx_pm_ms=0` was applied,
and the panel was released at 10:56:51. `rx16_postboot.json` reports build 63 and passed boot guards;
startup remains disabled for subsequent boots. No kext/EFI changes or additional reboot were performed.

`check.sh` passes: GPU state 67, BAR, async=1, SSE=0, vsync=1, surface GPU=1, PM interval 0,
CG state 1, CG policy enabled, GFXOFF disabled and automatic PM mode. VM faults, hang kills,
DMA unsafe, TLB timeouts, kernel-text hits and quarantined BOs are all zero. PM metrics are stale.
The current console belongs to user 501; this check alone does not establish an unlocked screen.

**Workload NOT started.** No E11 start_epoch/completed.txt exists. A zero-second input preflight
still returns `not trusted`; requesting the standard native Accessibility prompt also reports
permission missing. Existing Terminal authorization does not authorize this background userdriver.
The OS prerequisite identified on November 16 remains unresolved. Do not call this a passed run or
attribute the four-day date gap to an E11 crash. Saved named preflight counters, check output and
input-denial evidence beside the E11 scripts; state.json is `blocked_accessibility_not_started`.
Enable the exact E11 userdriver in System Settings > Privacy & Security > Accessibility, then
recheck settings, screen lock and input permission before the agent starts the original workload.

## RX16 update and retirement fix, 2026-11-21

Software Update logged the installation of 25G342 and requested a reboot at 11:14:31 CET on November 20.
The E11 directory contains neither a start marker nor completion evidence. Telemetry showed 1,024 samples
with PM off, CG state 1 and the queues adopted between 10:56:52 and 11:14:31. No workload or crash can
be attributed to E11. On November 21 the zero-second Accessibility probe passed in the interactive
Codex context. The stock b63 boot on 25G342 had GPU state 64, PM interval 250, CG state 0 and kernel
text monitoring off. The firmware framebuffer was active.

The November 13 panic predates b38 in Claude's installation history. The local original baseline is
`origin/main` at `8aba872`. Seven commits through b37 include the SMU/clock policy and MES configuration.
The original baseline already enabled the scan-out alias and immediately released BOs on FREE.
There is no matched original-baseline desktop run to quantify a change in failure rate.

The six code commits between the original and b37 were `b0931d0` (SMU metrics and clock policy),
`61a2226` (MES oversubscription timer), `ed747f7` (MES queue/VMID masks), `ae5a464` (MEC doorbell
range and CP configuration), `0d676f1` (GFX minimum clock limit) and `43d59d1` (opt-in GFXOFF).
The seventh commit updated BUGS.md. B38's buffer budgets, b40's clock gating and the later flight
recorder all postdate the documented panic. That ordering narrows the history of the first observed
panic; it cannot identify which change, if any, increased the frequency of the later desktop resets.
On the current driver PM=0 skips the whole pmStep callback, including its policy checks, while the
off timer still wakes once per second to recheck the setting. Holding CG state at 1 keeps the initial
clock-gating state comparable. A PM comparison tests the periodic callback as a whole.

**B-51.** A submission assigns its sequence before it publishes the queue entry that retirement scans.
A concurrent observer in the host test returned 1 with fence 0. Access to both queues and their readiness
now uses the submission lock, including the suspended snapshot. Already locked callers use the locked
helper, and polling sleeps remain outside the lock. This test exercises a global observation by another
client. E10's captured submissions do not prove that this race caused its reset.

**B-52.** The text monitor now selects the verified x86 kernel layout by UUID and checks both byte
signatures before copying. The running UUID, standalone Mach-O and BootKC kernel text bounds and
signatures agree on 25G342. A host test covers both supported images, an unknown UUID, mismatched signatures,
allocation failure and a change in the last partial page. The stock b63 source fails both this test
and the retirement test. All 15 phxbringup test files passed, the submission suite also passed with
ThreadSanitizer, and the kext built with the existing seven warnings.

On user approval the tested candidate (build number 63, UUID `352B12AD-3727-36A1-B80B-E38A965ACE62`)
was installed on the verified internal OCT-SLEEP entry. Stock b63 (UUID `B9A0A387-CEEE-3E68-AD0C-1F7932BBD1B4`)
is preserved alongside it as `PB63BASE`. The one-boot helper now refuses missing runtime files.
Both GPUBundles links were dangling. The restored NVMTLDriver and RADV match the E9 WindowServer report
by executable UUID. All 15 runtime files were read back against the manifest and signatures verified.
The install package, six passing installer/rollback tests, before-images and source snapshot are in
`~/rx16-build/out/rx16-25G342-20261121/`. The ESP was unmounted after signature and hash verification.

Hardware acceptance is pending. First verify the loaded candidate UUID and kernel text monitor; next run
headless compute and render with output checks. A desktop baseline on 25G342 must use a new run directory.
Recheck actual input and video before counting elapsed workload time. E10 and E11 keep their original
identities. No change has been committed.

### November 21 hardware validation on 25G342

The candidate UUID loaded on boots `BDEA820A-91C8-43B8-9731-D203678CF37A` (11:48:49 CET)
and `33788AB7-3D53-4DD4-90F7-28047249ACA6` (13:25:09 CET). Both had the firmware framebuffer,
startup disabled and the kernel text monitor active. On the first boot both queues passed their
scratch and buffer checks. Headless publication completed at 11:50:49. Between publication and
11:53:39 all 164 telemetry samples showed GPU state 67 and zero faults, kills, DMA safety stops,
TLB timeouts, text changes and quarantines. At 11:53:30 loginwindow received a shutdown-dialog
request. At 11:53:31 it recorded confirmation, then reached LogoutComplete. The shutdown interrupted
the outstanding user-mode measurements. The next boot's 1 MiB previous-flight snapshot matches its
archived SHA-256 but has an invalid magic; it provides no decoded events.

On the second boot, the one-time headless setup for the remaining Metal measurements completed.
Normal-user `mtlprobe` selected the AMD Radeon 780M (RADV PHOENIX, NVMTLDevice, native ABI 1.12,
build 63). Compute returned 4096/4096 correct. Render returned 32640 red and 32896 blue pixels,
with zero other pixels. Both command buffers reported status 4 and no error. An independent native
QUERYINFO client sampled the global retired sequence at 0 before the probes, 0 after enumeration,
2 after compute and 4 after render. WindowServer PID 203 and the boot UUID were stable throughout
these probes. The next boot preserved the four submissions and the final flight progress (emitted 4, graphics fence 4). Accounted BO memory returned to zero, with no VM fault, hang kill, DMA safety stop,
TLB timeout, kernel text change, quarantine or MAP refusal. See `postboot-132509/summary.json` and
`metal-132509/verified.json` inside the 25G342 evidence package.

The new desktop reference uses a moving native window with a local AVFoundation movie and the
historical Accessibility-authorized userdriver. It counts decoded buffers with advancing presentation
times and scroll events received by the window with the driver's source PID. The 36-second fixture
check on the firmware framebuffer received 292 scroll events and sampled 356 distinct decoded frames.
It does not count toward accelerated desktop testing. E10 used Safari/YouTube and other apps; a
comparison of PM settings on this OS must use the same new fixture on both boots.

A check of the active display path explains a limitation of the earlier async toggle. In
`nvAccelIopFlip` the native flip path requires an `NVRMNVDAFramebuffer`. This panel uses
`PhxAMDFB`. During the PM=250 run the IOSurface copy counter advanced while the asynchronous
flip counter stayed at zero. E8 changed the setting; its result alone does not isolate actual
asynchronous flips. The surface-ready wait is a separate path used during the CPU copy.

In the retained November 15 telemetry, the lifetime maximum surface wait stayed at 31,079 µs
through the sampled E4 and E5-video intervals, 44,760 µs in E8, and 79,772 µs in E10. In E9
it went from 50,897 to 100,553 µs in the 20:36:22.923 sample, which also contained the first
VM fault. The panel copy count then remained at 15,986 as the fault/kill counts rose. This
distinguishes E9's recorded stall from the last observed E10 samples. Sample timing cannot
establish the ordering of the fault and the 100 ms wait inside that second. The retained
telemetry rotation starts after E3. See `historical-display-counters.json` in the package.

### PM=250 desktop reference on 25G342

Boot `DB8A9A5A-0D1C-48FA-8C33-3F0DC3EC2732`, 13:45:27 CET. PhxAMDFB selected BAR before scan-out, with async=1, SSE=0,
vsync=1, surface GPU=1, PM=250 and CG state=1. Between 13:47:34 and 14:19:10 the test verified
1868.72 seconds of concurrent video and input. It sampled 15157 decoded buffers,
received 6646 scroll events from the authorized sender, and moved the test window
9424 times. The panel copy counter increased from 353 to 55339;
the global retired sequence advanced from 1592 to 335465. WindowServer PID 203 and the boot
identity remained stable. All safety counters stayed zero; no new WindowServer or kernel report appeared.

Accounted BO memory was 354.2 MiB at entry, peaked at 651.2 MiB and was 651.2 MiB at the end.
After the workload exited it was 634.2 MiB at 60 seconds. Dead mappings peaked at 2
simultaneously held and ended at zero. The total rose by 2701, with
4 additional MAP waits and zero refusals. Physical zero-copy and
asynchronous flips stayed at zero. The full run is in `desktop-pm250/result.json`. A matched PM=0
boot tests the periodic PM callback on this workload. The November E10 workload had a different
application mix and a substantially higher BO high-water mark.

The following planned reboot preserved a valid v2 flight record from this boot. At the end of the
workload the last retained submission was 335465 and the live observer had seen 335465 retire.
At the next submission the graphics fence also read 335465. After the post-workload interval the
final flight progress recorded 338539 emitted and 338539 complete. There were zero retained fault
or kill events and zero active slots. The raw and decoded flight record are archived in the PM=250 directory.

### PM=0 run stopped by hand; E12 replays E10's workload (Claude, 2026-11-21)

Codex reached its usage limit during the PM=0 run; the user then closed it. Boot
`8A3F6DF5-EFEC-4A0E-AC0F-F2373931EE5D` (14:20:50 CET), same candidate, fixture and settings as the PM=250
reference except `phx_pm_ms=0`. Load verified from 14:23:06; stopped at 14:49:11 after 1590 s, so the
runner refused to call it complete (< 1800 s). Up to the last sample (14:49:10) WindowServer stayed PID 203,
the panel copy counter reached 48445, retirement 315361, and every safety counter (VM faults, kills, DMA
stop, TLB timeouts, text hits, quarantine, MAP refusals) stayed zero. Clean for 26.5 min, not a full run.

Claude reviewed Codex's uncommitted candidate (lock order of the now-locked `gpuReady`/`gpuRetired`: none of
the 26 call sites holds `gpuLock`; `GfxGuard` only counts), re-ran all 15 test files and rebuilt the tree to
the installed UUID `352B12AD-…`, then committed it (639cd5f).

Both 25G342 runs used Codex's calm fixture (a native window with a local movie). E9 and E10 failed at about
8 min 44 s under the heavier E10 workload (Safari with YouTube and a scrolling news page, `userdriver` real
input with Mission Control, Exposé, space switches and Cmd-Tab, app launches, window bursts; BO memory up to
2.5 GiB). E12 replays exactly that workload on the candidate with E10's settings (PM=250, BAR from the first
scan-out, async=1, SSE=0, vsync=1, surface GPU=1), in `~/rx16-build/out/e12-e10replay-25G342-20261121`.
Its preflight checks the OS build, the loaded candidate UUID, every setting, CG state 1, the text guard and
zero safety counters before any load starts.

### E12: E10's workload on the 25G342 candidate froze after ~16 min (Claude, 2026-11-21)

Boot `5E648603-4FF1-4E43-B0DA-C8807FB69B63` (14:54 CET), candidate `352B12AD-…`, PM=250, BAR from the first scan-out,
async=1, SSE=0, vsync=1, surface GPU=1, CG state 1, text guard on; preflight passed. Workload 14:55:34 (video playing:
`DOMMediaSession, Playing`; copies ~30/s; userdriver steps logged). The last sample was 15:11:30 (copies 25852, BO
memory 1.33 GB, all safety counters zero, WindowServer PID 203); the last workload step 15:11:27 (fast scroll). The next
boot found `fch_s5=0x02000800 watchdog`, no machine-check bank, no report.

Flight record (SHA-256 `c7616919…`, saved with its decode in the E12 directory): the GPU was caught up (last submit 127387
at 1041.526 s saw fence 127385; progress 127361/127360 at the last tick); no VM fault, kill or hang event. The 500 ms
tick's last heartbeat was 1041.298 s and it never ran again (watchdog). One accel slot was open: CPU 0 in
`performTransaction`, phase `kIopCopy|1` (sleeping in `nvSurfWaitReady` for the surface's GPU work, a bounded
`IOLockSleepDeadline`), entered 46 µs after the last submission. That thread was waiting, not spinning; the stuck
agent is not instrumented.

So the candidate survives the calm fixture (31 min PM=250, 26.5 min PM=0) but not E10's workload. During E12 the user
also saw Safari's page content freeze while the video played (B-53). Next: E13 = E12 with only `phx_pm_ms=0`.

### E13: E12 with `phx_pm_ms=0` froze after ~7 min (Claude, 2026-11-21)

Boot `F9B0508B-9C78-4FB2-B762-760C1736DAAD`, same candidate, workload and settings as E12 except PM=0 (preflight
passed, CG state 1). Workload 15:17:07 (video `DOMMediaSession, Playing`, copies ~30/s). Last workload step 15:23:50
(Mission Control), last sample 15:23:56 (copies 13592, BO memory 0.77 GB, safety counters zero). Next boot:
`fch_s5=0x00080800 cf9=6`, no panic report, no machine-check bank. Flight record (SHA-256 `db374d03…`): GPU caught up
(last submit 69181 saw 69180), no fault/kill event, tick heartbeat 509.937 s; one accel slot open on CPU 8 in
`kIopCopy|4` (copying pixels through the BAR), entered 510.010 s.

**The periodic PM callback is excluded**: the heavy workload froze with it off, faster than with it on. Across E5,
E9, E12 and E13 the last workload step was window management (Mission Control, Cmd-Tab, Control Center then
scrolling). Next: a reproducer that loops only those steps, to bisect the remaining settings quickly.

### E14: window-management storm, 31 min clean (Claude, 2026-11-21)

Boot `6861B55E-2655-4911-9A2C-A090AD36219F`, candidate, E12's settings (PM=250, BAR, async=1, SSE=0, vsync=1, surface
GPU=1, CG state 1). Workload 15:28:55–16:00:06: E12's Safari page in front and only `userdriver session 1860 0124 1`
(Mission Control, Exposé, space switch, Cmd-Tab, one second apart): 109 rounds of each. Copies 45080, BO memory flat
at ~0.27–0.28 GB, every safety counter zero, WindowServer PID 203 throughout, end check passed. Window management alone
does not reproduce the freeze. What E12/E13 had in addition: app launches (Finder windows, System Settings,
Calculator, Notes), `wintest` window bursts, scrolling, Notification/Control Center, and BO memory of 0.8–1.3 GB.

B-53 on this boot: Safari was restored at login (15:28:18); the page's canvas label read `57 fps · 3:28:25 PM`, so the
page rendered for about 7 s and then stopped, before the workload began. A window probe counted 60 callbacks/s from
both `NSView.displayLink` and `CVDisplayLink` on the same accelerated desktop, and Safari's WebContent processes were
not suspended, so neither the display link nor throttling explains it.

After E14 the accelerated desktop stayed up idle until an orderly restart at 16:57 (shutdown-stall report, CF9).
A Jetsam event at 16:12 listed 6.85 GiB wired, but a fresh non-accelerated boot already shows 5.79 GiB wired, so
the accelerated session added about 1 GiB: no evidence of a wired-memory leak. E15 isolates the other half of E12's
workload: app visits (Finder windows, System Settings panes, Calculator, Notes) every ~10 s and a `wintest` burst
every 2 min, with E12's Safari page and settings, and no userdriver input
(`~/rx16-build/out/e15-appstorm-25G342-20261121`).

### E15: the app storm reproduces in 3.5 min, with a GPU permission fault and a kernel-code panic (Claude, 2026-11-21)

Boot `634A06A2-A672-4809-B3B9-CEA14D57EF48`, candidate, E12 settings. Workload 17:01:56. BO memory rose from 0.29 GB to
1.45 GB the first time System Settings opened and reached 1.94 GB by 17:05:25, 3.15 GB at 17:05:33. Flight record
(boot-relative): 282.357 s GPUVM fault `0x00801021` (VMID 8, client 8 TCP, read, PERMISSION_FAULTS 0x2, no mapping
error, MORE_FAULTS), va `0x8001102d2000`, owner WindowServer PID 203 with its client lock held ("mappings busy"), its
last submit 37401, retired 37398; 285.365 s hang at 37399, waves of VMID 8 killed, the ring then progressed (final
progress 40559 = 40559) and the desktop ran on; 305.276 s panic on CPU 12: `Kernel trap ... type = 6=invalid opcode`
with RIP = RAX = `IOFramebuffer::handleVBL` + 0 (IOGraphicsFamily), called from a delayed thread call. The next boot
read `watchdog` in FCH S5 (the panic's restart). The panic report is copied into the E15 directory.

This is the first stack-level evidence since November 13 and it matches those panics: code bytes that changed in
memory. The CPU cannot write kext text through its mappings; DMA can. The driver writes PTEs with READ set (0x77) and
PDEs as `child|7` (no READ), so a valid entry without READ is either a PDE taken as a PTE or a corrupted entry. If such an
entry is writable, GPU writes reach arbitrary physical memory. E15 is a 3.5-minute reproducer; the next build records
the faulting VA's four table entries at fault time.

The fault-walk build (00cc3cc, UUID `6C550A97-6A1B-3052-891C-D74371141BDF`, build number 63) was installed on
OCT-SLEEP at 17:14 with the package in `~/rx16-build/out/claude-b63walk-20261121-171324` (adapted from Codex's
installer; six installer/rollback tests pass). The reviewed candidate `352B12AD-…` is kept as `PB63CAND`; stock b63
remains `PB63BASE`. E16 repeats E15 on it to capture the faulting VA's table entries.

### E16 and the no-GPU control C1 (Claude, 2026-11-21)

**E16** (E15 on the fault-walk build `6C550A97-…`, boot `D3B99E46-D136-45A9-BADD-43FCD1B3A489`): workload 17:16:33, last
sample 17:17:18 (45 s; copies 1656, BO 0.80 GB, counters zero), last step Finder windows. Next boot: `watchdog`, no
panic report. Flight record (SHA-256 `4e7daf52…`): no VM fault, no walk event, no open slot, GPU caught up (last submit
10787 saw 10785), last tick 122.75 s, last submit 123.11 s. A silent stop without any recorded GPU fault.

**C1** (control): the same app storm on the firmware framebuffer, PhxAMDFB not armed, no GPU in use, 17:22:25–17:37:37:
19 System Settings visits, 5 window bursts, no freeze, wired memory flat. The freeze needs the accelerated desktop.

The E15 panic hit the first byte of a hot function (`IOFramebuffer::handleVBL+0`); the November 13 panics were at
`thread_run_queue_remove+0x1`. Random DMA writes would rarely land exactly there; corrupted instruction fetches
(power or fabric instability) would. E15's fault sample showed GFXCLK 2600 MHz (other samples 800), and on
2026-11-12 a forced 2600 MHz floor under GPU load made the EC cut power. E17 tests that: the app storm with the GFX
clock capped (`phx_pm_mode=1`, `phx_pm_gfx_max=1200`), applied by phxboot (c6752ad).

**E17 armed** (19:20): phxboot.sh with the PM allow list installed in `/Users/Shared/gpu` (previous copy saved as
`~/rx16-build/out/phxboot.sh.before-c6752ad`); `phxboot-experiment` = `phx_pm_ms=250 phx_pm_mode=1
phx_pm_gfx_max=1200 nvaccel_iop_async=1 nvaccel_iop_sse=0 nvaccel_iop_vsync=1 nvaccel_surface_gpu_on=1`, BAR copy
(`phxfb-alias-off`), walk build `6C550A97-…`. Runner `~/rx16-build/out/e17-appstorm-gfx1200-25G342-20261121`
(check.sh must pass, then run.sh after unlock; watch.sh samples `phx_pm_gfxclk`, which must stay <= 1200).

### E17: app storm with the GFX clock capped at 1200 MHz froze after ~6.5 min (Claude, 2026-11-21)

Boot `18EFE76F-48CD-4AC1-B2EA-CB48B8C177A6`, walk build `6C550A97-…`, phxboot applied `phx_pm_mode=1
phx_pm_gfx_max=1200` (SMU messages in the record: HardMin 800, SoftMax 1200), preflight passed. Workload 19:21:56; last
saved sample 19:28:26 (the last ~20 s of the log were not flushed), last record event 19:28:46.9. All 78 samples read
GFXCLK 800 MHz; no VM fault, hang kill, DMA stop, TLB timeout or text hit. Next boot: `fch_s5=0x00080800 cf9=6`, no
machine-check bank, no panic report. Flight record (SHA-256 `1481222a…`, raw and decoded in the E17 `postboot/`
directory): GPU caught up (progress 65731/65731; the last submit 65763 saw 65762), user space alive 0.33 s before the
last event, one accel slot open on CPU 0 in `kIopCopy|4` (BAR copy, 17–29 ms a frame, so a likely place to be).

**The GPU clock is excluded** as the trigger (E15's 2600 MHz sample was incidental). Freeze signatures so far vary
(cf9=6 ×3, FCH watchdog ×2, cpu-shutdown ×2, a #UD panic in kernel text), which still points at memory corruption.

The app storm differs from the clean window-management storm (E14) in surface and buffer churn: E14 held 250–280 MB of
BO memory for 31 min; the app storm climbs to GBs within minutes (E16 1.45 GB in 45 s, E17 4.4 GB in 6.5 min, with
10.9 GiB wired, 14 MB free and 6.6 GB in the compressor at 19:28). Ruled out on reading: PhxAccel's "VRAM" (system RAM
from PhxFB's pool) never enters a GPU page table (surface share and CE page-off are not implemented by PhxFB, so both
fail closed), the resource aperture is closed (`nvaccelfb=3`), the display-pipe source mapping is retained and
prepared, and the scan-out copy is bounded by the scan-out's size. The GPU VM's page-table pages are wired, kept for
the context's life, and allocation failures leave no half-made directory entries.

**Codex review of E17 (read-only, 2026-11-21):** the b63 order for host imports holds (last GPU work retired → PTEs
cleared → TLB acknowledged for the bound VMID → `complete()`); XNU refuses an `InOut` prepare on a read-only mapping, so
no copy-on-write divergence. The likeliest cause of the BO growth is the plugin's surface keep cache (B-55). Removing
`!WindowServer` from the allow list is no control (`*` still admits it, and a WindowServer without Metal on the
AGDC panel aborted before). Agreed next step: **E18** = the app storm with `NVMTL_NO_SURFACE_HOST=1` for WindowServer
(IOSurfaces copied instead of their pages being imported and mapped on the GPU), PM as E16, run directory
`~/rx16-build/out/e18-appstorm-nohost-25G342-20261121`. A freeze means the IOSurface host-import path is not needed for
the symptom; a clean 31 min implicates it (with the caveat that copy timing and memory use change too).

**E18 armed (2026-11-21 21:3x).** From now on Codex (gpt-6.2-astra, xhigh, orchestrator session
`01a1ffcd-7972-7f60-b2c6-41bb6bf0f7c1`) decides and reviews; Claude executes. The plugin conf is process-global (no
per-process scoping in `nvmtl_conf_knobs`), but phxboot's one-boot allow list admits only WindowServer (`!WindowServer`),
so the storm apps get no NVMTL device and the knob acts in WindowServer only. Codex's decision: option A, the conf as is
(`NVMTL_WS_WAIT_INTERNAL=1` + `NVMTL_NO_SURFACE_HOST=1`, backup `~/rx16-build/out/nvrm610.conf.before-e18`), PM as E16
(`phx_pm_ms=250`, PMFW clocks), so the only change from E16 is the knob. Before the load, `pre.sh` in the run directory
must pass: check.sh, the allow list's only active line `!WindowServer`, this boot's WindowServer logging `conf: 2 knob(s)
read` and `copied in and out through the CPU` and never `its own pages (host import` or `by the GPU over the surface's
imported pages`, and `debug.nvaccel_iop_ok` advancing. Report includes the `phx_mem_bytes` trend; the conf is restored
from the backup (checked with `cmp`) whatever the outcome.

### E18: host imports off in WindowServer; stopped by hand at 16 min for memory pressure (Claude, orchestrator Codex, 2026-11-21)

Boot `CA7F0DD7-293F-40BC-A1E5-6170DD8973C3`, phxboot "armed and released at 21:33:19; agdc 1", experiment keys applied,
BAR copy. `pre.sh` passed 21:34:13 (allow list `!WindowServer`; WindowServer 203: `conf: 2 knob(s) read`, surfaces
copied in and out through the CPU, no host import; display-pipe copies advancing). Load 21:34:19–21:50:28: no VM fault,
hang kill, DMA stop or WindowServer report; GFXCLK 800 throughout. **BO memory climbed just as in E16/E17 without host
imports**: 0.34 GB → 1.94 GB (1 min) → 3.43 GB (4.5 min) → 4.90 GB (7 min) → 6.40 GB (13 min), never coming down;
kernel IOSurface objects 505 (21:37) → 791 (21:50) → 810 at the stop. At 21:44: 12.8 GB wired, 0.17 GB free, swap
2.5 of 3.1 GB; at 21:49:11 a JetsamEvent (only ReportCrash killed) whose largest process was a VTDecoderXPCService at
6452 MiB, in coalition 580 with WallpaperAgent and WallpaperAerialsExtension (Safari and WebKit are coalition 462): the
aerial wallpaper's video decoder, so the first candidate for the retained frames is the wallpaper video path, not the
page's YouTube video (Codex's correction). The orchestrator stopped the run (the growth question was answered and a freeze
from there would be confounded by the memory pressure). The freeze question stays open. The Safari page froze again
(B-53, separate symptom). Evidence: `~/rx16-build/out/e18-appstorm-nohost-25G342-20261121/` (samples, session,
stop-state, the jetsam report, `b53/`).

**B-55 fix (Codex's design, written by Claude):** `nvmtl_surface_keep` kept an entry until `CFGetRetainCount(surf) <= 1`,
but a surface wrapped under several keys (planes, formats, sizes) is retained once by each backing, so it never got
there. Entries are now grouped by the exact IOSurfaceRef (not retaining it), and a surface's entries all go when its
retain count equals the number of distinct owning backings. Per-device counters and an unfiltered 30 s summary
(`surface keep: … under several keys …`) in WindowServer's log. `tools/iosurf/keepprobe.m` (built as `nvmtltest`, loads a
given plugin build in-process on NMXAccel): the HEAD build fails "both backings freed at the next insert" (both stay
alive), the patched build passes all steps (kept while held, reused as a view, both freed once released, a live view
still reads its surface, the summary is logged). The installed plugin is the HEAD build (same __TEXT and __DATA).
**E19** = E18 with the fixed plugin (conf unchanged, host imports off), run directory
`~/rx16-build/out/e19-appstorm-keepfix-25G342-20261121` (samples also log the IOSurface count; `pre.sh` needs the keep
summary line, log search limited to this boot and WindowServer's PID). Pass: BO bytes and IOSurface count level off over
repeated app cycles after warm-up, frames advance, the run completes clean; stop early at E18-level memory pressure.

**E19 armed (2026-11-21 22:06).** The B-55 fix build is installed with `plugdeploy.sh` (old binary
`/Users/Shared/gpu/backup/NVMTLDriver.20261121-220536`; `codesign --verify --strict` OK; the installed, signed binary
passes keepprobe too; md5 `b7ef9312…` checked by E19's check.sh). Conf unchanged (`NVMTL_WS_WAIT_INTERNAL=1`,
`NVMTL_NO_SURFACE_HOST=1`), experiment keys as E18.

### E19: the app storm with the B-55 fix ran 31 min clean (Claude, orchestrator Codex, 2026-11-21)

Boot `4DD70408-5F9F-4014-A8B5-3FE90641541B` (phxboot "armed and released at 22:06:50"), the B-55 fix build installed,
conf and experiment keys as E18. `pre.sh` passed 22:07:34 (WindowServer loaded the fix: its first `surface keep:` summary
at 22:07:03). Load 22:07:49 → **completed 22:39:15**, runner exit 0, end check OK; no VM fault, hang kill, DMA stop or
WindowServer report: **the first app storm on the accelerated desktop that did not freeze** (E15–E17 froze, E18 was
stopped). BO memory stayed at 0.31–0.36 GB (brief spikes to 1.3–1.5 GB during app launches), against E18's 3.9 / 6.1 /
6.4 GB at 5 / 10 / 13 min; swap 0 throughout; wired 7.2–7.5 GB, flat. WindowServer's keep held 99–153 entries on 88–126
surfaces (11–27 under several keys) and pruned 45 276 surfaces (827 under several keys) in 29 min. The kernel IOSurface
count still crept, 385 → 433 from minute 5 to 31 (E18: 505 → 810 in 13 min), not explained yet. One jetsam event killed
only ReportCrash (per-process limit) with 2.1 GB free. Afterwards, on the same boot, the B-53 probe (`b53.html`: the
page plus a timer clock and a 1 s beacon) ran 4 min in a freshly opened tab: visible and focused throughout, rAF 59.6/s
with no stalled second, so B-53 did not reproduce there. Evidence: `~/rx16-build/out/e19-appstorm-keepfix-25G342-20261121/`.

**E20 armed (2026-11-21 23:07), orchestrator decision after E19:** the same 31-min app storm with the B-55 fix and
IOSurface host imports back **on** (the target configuration). The conf was restored from
`~/rx16-build/out/nvrm610.conf.before-e18` (`cmp` identical: `NVMTL_WS_WAIT_INTERNAL=1` only). Run directory
`~/rx16-build/out/e20-appstorm-keepfix-hoston-25G342-20261121`: `pre.sh` needs `conf: 1 knob(s) read`, a `surface keep:`
summary and `its own pages (host import, no copies)` from this boot's WindowServer, the allow list, the plugin hash and
advancing display-pipe copies; `watch.sh` adds a minute line (keep summary, wired, swap) to `minute.log`. Compare the
5-min BO medians with E19 (329–344 MB) and whether memory falls back after app launches; stop early if E18's growth and
pressure return. Note on the user's report of a sluggish desktop after E19: in these one-boot runs only WindowServer has
a Metal device, so apps render with CoreAnimation's software renderer (Terminal at 173 % CPU in `CA::OGL::SW` while the
GPU sat idle, 54 % memory free, no swap).

### E20: the app storm with the B-55 fix and host imports on ran 31 min clean (Claude, orchestrator Codex, 2026-11-21)

Boot `C7F9DE8F-A38E-423D-9149-D98E243E7DAB` ("armed and released at 23:07:28"), conf back to one line, WindowServer
importing surface pages again (`its own pages (host import, no copies)`). Load 23:08:20 → **completed 23:40:23**, runner
exit 0; no VM fault, hang kill, DMA stop, and no diagnostic report of any kind during the run. 5-min BO medians
248–266 MB (E19 with host imports off: 329–344 MB); app launches spike to 1.2–1.5 GB and fall back within one or two
5 s samples. Swap 0; wired ~7.1 GB with one transient 8.1 GB reading. WindowServer's keep held 72–156 entries and
pruned 96 040 surfaces (865 under several keys) in 32 min. The kernel IOSurface count crept 379 → 432 just as in E19,
while the keep stayed flat. Display-pipe copies ran ~29/s throughout (BAR copy; B-56: the panel updates ~30 times a
second, and System Settings launches dip it to ~23/s, which the user saw as hitches).

**Orchestrator decision after E20 (Codex, 2026-11-21):** B-55's multi-key leak is fixed; **B-47 stays open** (E16 froze
in 45 s and E13's last sample showed only 0.77 GB of BOs, so heavy memory pressure does not explain every freeze).
**E21** = the E20 configuration (25G342, kext 6C550A97, plugin b7ef9312, `!WindowServer`, one-line conf, host imports
on, BAR, nvaccelfb=1, async 1, SSE 0, vsync 1, surface GPU 1, PM 250 / mode 0 / gfx_max 0) under E12's mixed load (75 s
real-input blocks, app visits, a wintest burst every 5 min, the video page), 31 min, run directory
`~/rx16-build/out/e21-mixed-keepfix-hoston-25G342-20261121`. If clean, the next step toward normal use is Metal for one
app (Terminal); the alias path and PM stay separate experiments; B-53 gets its own session-restore boot with panel
photos taken with the beacons.

### E21: the E20 configuration under E12's mixed load ran 33 min clean (Claude, orchestrator Codex, 2026-11-21/22)

Boot `B1D29738-F926-4234-8D19-675DD2E117A4` ("armed and released at 23:43:27"), E20 configuration. E12's mixed load
(20 real-input blocks of 75 s: Mission Control, Exposé, space switches, Cmd-Tab, scrolling, Notification/Control
Center; app visits; a wintest burst every 5 min; the video page) 23:44:18 → **completed 00:17:25**, runner exit 0; no
VM fault, hang kill, DMA stop or diagnostic report (the only new reports are the shutdown-stall notes our own
`shutdown -r now` reboots leave). 5-min BO medians 243–275 MB, launch spikes to 1.2–1.4 GB fall back; swap 0. The
kernel IOSurface count crept 426 → 506 over 28 min (~2.9/min, faster than E19/E20's ~1.8/min). Display-pipe copies
~30/s (BAR, `nvaccel_iop_sse=0`): measured 24.4 ms average per copied frame (`copy_us_sum/src_surf`), `gap2` 2142
against `gap1` 22, i.e. every frame waits two refreshes. **Orchestrator priorities after the user's request
(2026-11-22):** 60 Hz first, then app/page latency (System Settings pane switches, Safari new tab: time to content
and a CPU sample, then Metal for the drawing app only), then Geekbench Metal (B-29, its own run with only the benchmark
allowed). **E22** = E21 + `nvaccel_iop_sse=1` only (SSE4.1 streaming loads in the copy; one-boot tests had forced the
plain 8-byte loads), with `pipe.log` every 5 s (copy_us, max, average over the interval, gap1–4 deltas, copies/s); pass
= 55–60 copies/s with gap1 dominant during motion and a clean run. The phxboot default stays until a second boot
repeats it; alias only if BAR+SSE falls short.

### E22: SSE frame copy lifts the panel from ~30 to ~50–60 updates a second, 31 min clean (Claude, orchestrator Codex, 2026-11-22)

Boot `9C4403C6-8E13-4733-92A1-6848AD74806E`, E21 configuration plus `nvaccel_iop_sse=1` (phxboot: "experiment:
debug.nvaccel_iop_sse=1"). E12 mixed load 00:20:09 → **completed 00:53:19**, runner exit 0, no fault, hang kill, DMA
stop or diagnostic report. `pipe.log` (385 intervals of 5 s): copied frames per second median 49.8 (p10 42.2, p90 60.2;
58.6–61.0 in the first motion intervals), against ~30 in E21; average copy time per frame 14.1 ms (E21: 24.4 ms);
gap1 92 363, gap2 4 608, gap3 143 → 95 % of frames one refresh after the previous one (E21: ~1 %). BO median 288 MB;
IOSurface count 427 → 434 from minute 5 to 31. The read side is solved (SSE streaming loads from write-combined
surfaces); the remaining ~14 ms is mostly the 9.2 MB BAR write, so about 5 % of frames still slip one refresh.

**Orchestrator on E22 (Codex):** the continuous-motion target was met: over the middle of the five wintest blocks the
completed copies per 60 VBL were 59.1–59.7 in E22 against 30.0 in E21; the 49.8/s median of the mixed load includes
still moments, and the 14 ms copy total does not show how much of it is the BAR write alone. **E23** = an independent
repeat of E22 (same configuration, SSE=1 from the experiment file, same load and counters), reporting
`60 × Δiop_ok / Δphxfb_vbl_n` for each wintest block. If E23 completes clean, without picture damage, and repeats 55–60
in all five motion blocks, the RX16 one-boot default becomes SSE=1 (an experiment file can still select SSE=0). Next
priority after that: System Settings time from click to content.

### E23: the SSE repeat panicked after ~6.5 min inside the frame copy; source-lifetime fix for E24 (Claude, orchestrator Codex, 2026-11-22)

Boot `61A1F373-2978-4C21-9658-C70D439AE339`, E22 configuration (SSE=1). E12 mixed load from 00:57:11; the last
`pipe.log` interval is 01:03:38 (61.0 copies/s, gap1 only), then the machine reset (reset cause `cf9=6`). The next boot
filed `Kernel-2026-11-22-010412.panic`: `panic(cpu 2): PHYSMAP_PTOV bounds exceeded`, a nested panic, and CPUs 0 and 12
never answered the debugger NMI. The flight record of that boot (`flight_prev.bin`, SHA-256 c608ba46…, decoded in
`postboot/flight_decoded.txt`) has the panicking CPU's slot in the display-pipe copy (`kIopCopy|4`, copying pixels)
and the GPU caught up (gfx fence 98683 of 98683 emitted). So B-47 is not fixed by the leak fix or SSE; SSE only made the
copy faster, and a crash that earlier came as a watchdog, CF9 or cpu-shutdown reset now came with a panic string.

**Orchestrator (Codex):** the display-pipe copy is the first target, but that the source is released early is not
proven. Until then the copy's source must be provably alive for the whole copy. **Fix (PhxAccel UUID
`5C2F6F29-8CEF-38AA-A33D-E9BA49224A9A`, installed into the Aux KC 2026-11-22 05:24, old kext and KC backed up):**
- each cached source (IOSurface descriptor, its prepare and its read-only map) is now a reference-counted record
  (`NVIopSrcRef`); the four cache slots hold one reference and the copy in `performTransaction` holds another through an
  RAII guard (`NVIopSrcHold`) until return, i.e. past the copy, the `sfence` and the post-copy samples. Evicting or
  dropping a source while a copy reads it only drops the slot's reference; the last holder unmaps, completes and
  releases. A slot lock (`fIopLock`) guards the slots only and is never held across a copy;
- `prepare()`/`complete()` on a descriptor are serialized by one global lock (`nvMdPrepare`/`nvMdComplete`), used by the
  source cache and by `NVResource::pageoff`, since XNU says they are not thread-safe;
- a map shorter than the frame or with a zero address is unmapped and completed, never cached;
- counters `debug.nvaccel_iop_src_maps` (new source maps) and `debug.nvaccel_iop_src_busy_evict` (a source evicted or
  dropped while a copy still held it) and a flight event `iop_src` (6: surface ID, generation, new/cached, busy
  evictions) per copied surface frame;
- `kinst.sh` now publishes only after kmutil succeeds, every wanted bundle is in the candidate, the candidate's PhxAccel
  UUID matches `PHXACCEL_UUID` and the old collection is backed up byte for byte.

Test `tests/phxaccel/test_iop_source.py` compiles the real methods from the source against fakes (real mutexes,
atomics, ThreadSanitizer): new/cached sources, eviction and drop under a reader, every failure path, a release after
the pipe's lock is freed, and 8 threads × 400 copies with an overlap detector on prepare/complete; passed, no TSan
reports. **E24** = E21 exactly (SSE=0), same mixed load; it starts only with the new UUID loaded and
`nvaccel_iop_src_maps > 0`, and records `src_maps` / `src_busy_evict` at the start and every 5 s. A rising
`busy_evict` confirms that a source with a live reader was evicted, i.e. the old code could unmap under a copy.

### E24: E21's input sequence completed at SSE=0 with the source-lifetime fix; B-53 observed, Notes crashing (Claude, orchestrator Codex, 2026-11-22)

Boot `BC463B8C-BD17-4BCA-8B1C-C4B64611EF93`, PhxAccel 5C2F6F29, E21 configuration. E12's mixed input sequence 05:27:17
→ **completed 06:00:23**, runner exit 0, same WindowServer (203) throughout. No VM fault, hang kill, DMA stop, TLB
timeout, quarantine or new system report; GPU state 67 in all 385 samples. BO median 273 MB (launch spikes to 1.2–1.3
GB fall back), swap 0. IOSurface count 5-min medians 361 (min 5) → 451 (min 30), creep still open. Copies 30.6/s
median, 30.0 per 60 VBL in all five window bursts (the expected SSE=0 rate).

- **What it says about B-47:** the E21 input sequence completed at SSE=0; **B-47 stays open**. `src_maps` stayed 5 and
  `src_busy_evict` 0 from start to end, so an eviction under a reader was not observed and the fix's central path was
  not exercised.
- **B-53 observed:** the page stopped rendering around 05:27:58 (estimated from WebKit's CPU log) and resumed by
  itself at 05:40:37.38, 1.4 s before a window burst exited (panel photo in `b53/`). It rendered for the rest of the
  run. WebKit's stuck-mouse-event warnings show stalls in E21 (recovered ~23:57:40) and E22 (to the end), so those
  runs' page load, and E22's 49.8/s whole-run median, were measured partly or mostly with a frozen page.
- **Correction to E19–E24's "no diagnostic report":** watch.sh only lists `/Library/Logs/DiagnosticReports`. App
  crashes go to `~/Library/Logs/DiagnosticReports` and repeats of one signature may only update an older file
  (`Multiple: y`). runningboardd's log has Notes ending with SIGILL at 5 of 5 launches in each of E21, E22 and E24, and
  18 times in the no-GPU control C1 (B-57). It also has contactsd dying of `os_unfair_lock` corruption at 17:05:32 in
  E15, before that run's panic (added to B-54). Evidence: `postrun/app-crash-exits.log` in the E24 run directory.
- Perturbation during the run: three 2 s `sample`s of Safari's processes at 05:32:41 and read-only log queries
  05:32–05:43.

### B-53 step run: no stall; code and heap corrupted in byte 3 of 4, WindowServer down (Claude, orchestrator Codex, 2026-11-22)

Same boot as E24 (`BC463B8C…`, SSE=0, 67 min up), run directory `~/rx16-build/out/b53-steps-25G342-20261122`, evidence
in `postboot/` (flight record SHA-256 980cb182…). 2 min idle, then E12's steps one by one from 06:23:41, no bursts.
652 beacons over 654 s, 59.5 rAF/s, never still: **no B-53 stall** before the system failed.

Timeline (local time; flight-record times are estimated from the boot's epoch):
- 06:32:31.805 System Settings' Wallpaper pane starts (Displays 4 s earlier);
- 06:32:33.465 last display-pipe copy; gfx fence stuck at 360722 (360723 never retires); last beacon 33.83;
- 06:32:34.451/.454 Wallpaper and AppleIDSettings SIGSEGV on the same shared-cache instruction,
  `-[__CFNotification dealloc]`+0xa0; kernel: **`Text page corruption detected for pid 31166`**;
- 06:32:36.67 WindowServer 203 SIGBUS in `objc_msgSend` from `nvmtl_bind_embedded`+3775;
- 06:32:36.96 hang at 360723 (VMID 8) declared and killed; no VM-fault event in the record;
- 06:32:45 report filed; phxboot: "M2 failed (WindowServer report …): PhxAMDFB off, rebooting"; orderly restart 06:33,
  `phxboot-off` set, firmware framebuffer. Not a kernel panic (`cf9=6` is that restart).

**What was corrupted (measured):**
- Both app reports saved the same 192 instruction bytes. Against the clean shared cache (same UUID, `textcheck.py`)
  exactly 16 bytes differ: byte 3 of every 32-bit word of one 64-byte line (cache+0x2f41a00..a3f). The other three
  bytes of each word and the lines on both sides are intact. New bytes `00 32 23 5e 04 73 c8 ca 73 73 1e 88 7e ec 2e
  2e`; not found as a stripe or a run in the first 160 MB of the cache. Both faulting addresses equal what the damaged
  instruction computes (`rbx + 0x45234800`), so the CPU executed these bytes.
- WindowServer sent `objectAtIndexedSubscript:` to an object whose class pointer was 0x7ff83bacb438. `__NSArrayI` is
  0x7ff84cacb438 in that process: **again only byte 3 differs** (4c → 3b), this time in heap data. objc_msgSend's own
  bytes were intact.
- A separate event, not shown to be the same fault: the log store's only other `Text page corruption detected` is pid
  162 (bluetoothd, SIGBUS) at 2026-11-21 22:06:04.621, during the shutdown of E18's boot (surface host imports off,
  `newBufferWithBytesNoCopy` still imported 9 216 000 bytes). 4 ms before it APFS reported `Data hash mismatch for 16384
  bytes` in the sealed system volume's copy of /usr/sbin/bluetoothd (two reads, same wrong hash; `decmpfs` error 94),
  which is what failed the page-in. The same file reads back with no mismatch on 2026-11-22, so nothing points at lasting
  damage on disk. The byte pattern is unknown (no report). It was wrongly set aside as "outside the runs" earlier.

**What this does and does not show:** memory is being corrupted; this is no longer an inference from reset causes. It
needs no SSE, and the display-pipe source fix does not prevent it (`busy_evict` 0). Whether it needs surface host
imports is not known: E18's event cannot be tied to this pattern (correction by the orchestrator). The two app reports
are two observations of one damaged line, and that WindowServer's object was an `__NSArrayI` is inferred from the
selector and the one-byte distance.
The writer is not identified. Two families fit "byte 3 of each word in one 64-byte line" and are not yet separated:
(1) a DMA/GPU write with byte enables to a wrong or stale physical page (alpha-only colour write of a 32-bit surface is
the obvious example; no such pipeline was seen in the rate-limited log), (2) a DDR5 byte lane failing under this load
(a 32-bit subchannel with burst 16 gives the same shape; ECC disabled, DDR5-4800). The older kernel #UD panics are not
all explained by a byte-3 change of the faulting instruction alone. Runs recorded as clean only mean "nothing crashed". E19–E22 and E24 completed without measuring memory integrity; E23 panicked.

### After B-54's measurement: APFS verified, RAM check prepared (Claude, orchestrator Codex, 2026-11-22)

`diskutil verifyVolume` at 06:44 on the firmware framebuffer: System (disk1s8, with its snapshot) and Data (disk1s7)
"appear to be OK", exit 0 (`~/rx16-build/out/apfs-verify-20261122`; this covers APFS structures, not file contents).
Next, with the user's agreement: `tools/diag/ramcheck.c` for 60 min on the firmware framebuffer
(`~/rx16-build/out/ramcheck-fwfb-20261122/run.sh`), address-dependent patterns and inverses, stops at the first
difference with the expected and read cache line. In parallel a read-only audit of the import and BO release paths.

### B-54 audit, first pass: imports, retirement, invalidation, page tables (Claude, 2026-11-22; static, no fix applied)

Compared with amdgpu of Linux v6.12 (`gfx_v11_0.c`, `gmc_v11_0.c`, `gfxhub_v3_0.c`, `amdgpu_ib.c`).

Checked, no defect seen:
- the submission fence is dword for dword `gfx_v11_0_ring_emit_fence` (GL2 write-back, GLM, CACHE_FLUSH_AND_INV_TS);
- the invalidation request has the fields of `gfxhub_v3_0_get_invalidate_req` (corrected in the orch-27 audit: it also
  sets bit 0, so it invalidates VMID 0 as well: 0x00F80000 | 1 << vmid | 1; Linux sets only the one VMID);
- BO free / unmap defer mappings and wired pages to the client's last sequence (B-49) and remove PTEs + flush before
  the pages go; page-table chunks are zeroed and flushed and never returned to the OS;
- the carve-out does not look shared with macOS: at boot 1 157 477 pages (4.42 GiB) stay wired and are never given to
  the VM (`vm_page_bootstrap`: 2 501 283 wired, of which up to 1 343 806 delayed free), which holds the 4 GiB at
  0x340000000. This is accounting, not a read of the firmware's memory map.

Differences from Linux, none shown to cause B-54:
1. every system-memory PTE, host imports included, gets MTYPE 4 (`C_RW_S` in soc21_enum.h). Linux maps GPUVM pages
   MTYPE_NC (0) by default and GART UC (3); it never chooses 4. The value came from mesboot's "does a write land" scan;
2. a VMID's table base and TLB flush are done by MMIO only. Linux puts them on the ring before the job
   (`emit_vm_flush`) followed on gfx by PFP_SYNC_ME ("otherwise we might get invalid PFP reads"), and when MES/KIQ run
   sends even direct flushes through firmware "for GFXOFF to function properly";
3. no CONTEXT_CONTROL before a job (Linux `emit_cntxcntl`);
4. the fence value read through BAR0 is trusted as it is (no monotonic / upper bound check): one bad read retires
   everything, and the pages behind it are released.

Defect found (B-60): `-[NVMTLBuffer dealloc]` retires the buffer, which zeroes `_b` for imported memory, and only then
calls the caller's deallocator with `_b.map` / `_b.size`: a no-copy import's deallocator gets (NULL, 0).

### B-54 RAM check on the firmware framebuffer (2026-11-22 07:56:55 - 08:56:57, boot 14B344D0)

`~/rx16-build/out/ramcheck-fwfb-20261122`, d5ea40d, seed 1795330615538805000: 3170 MiB of 16 GiB, 8 threads, 3600 s.
CLEAN: 8965 passes, 29 800 721 809 408 bytes verified, no difference, swap 0 and pressure 1 in every pass line, exit 0,
no new crash report or signal exit (crashwatch), no matching kernel corruption / machine-check line. The same kernel
query does find the 06:32:34.454 "Text page corruption" lines.

What it does not show: the rest of RAM (~81%; which physical pages is unknown), the memory controller under GPU load, or that H2 is false. It covers only
the pages this process held and a CPU-only load.

### B-54 audit, second pass: saved fences, VMID reuse, submit packets (Claude, 2026-11-22; read-only, no fix applied)

Saved flight records of E17, E23 and the 06:32 step run (11 884 submit events, all on gfx):
- `fence_done` is never ahead of its submission and never goes back; after the first value of each window, which
  predates the saved events, it is always a sequence recorded in that window. Only the read
  made at submission is recorded, not the reads that authorize a release, so this does not clear the fence path;
- the saved windows are short (24.7 / 13.4 / 33.2 s). In them one context submits (ctx 1), apart from three submissions
  of ctx 2 from 06:32:36.312 (after the first crash, before the hang was logged at 36.959), so until then no
  submission there could have taken another context's VMID.
  VMID binds are not recorded and earlier time is not covered;
- 06:32: 360723 (ctx 1, VMID 8) submitted 33.502, when 360722 had finished; it never completed.
  The first crash on the damaged text is Wallpaper's at 34.451, 0.95 s later; CTX_HOLD 35.720; kill 36.959. The order does not say
  which is the cause.

Code read: submit, free, GEMVA and host import of one client are serialized by the client lock, so free cannot miss
that client's `lastSeq` update; only vmFlushTlb uses invalidation engine 17 in PhxBringup.

Against v6.12 sources (`~/rx16-build/out/amdgpu-v6.12-ref-20261122`, SHA256 there), beyond the first pass:
5. no FRAME_CONTROL start/end around a gfx job's IBs (Linux `emit_frame_cntl`, every job);
6. the ring is not padded to the 256-dword fetch size before the wptr update (`amdgpu_ring_commit`, align_mask 0xff:
   "We pad to match fetch size");
7. no HDP flush before a direct TLB invalidation (corrected in the orch-27 audit: the second half of this item, a missing
   HDP flush packet before the IBs, was wrong: amdgpu emits none on a bare-metal x86-64 APU, amdgpu_device.c:6389-6391);
8. the root page-table address has no SNOOPED bit (`c.phys | 3`), the lower PDEs have it (`| 7`). Linux sets it for
   cached page-table memory. The tables are clflushed after CPU writes. (Corrected in the orch-27 audit: Linux creates
   page tables in VRAM or write-combined GTT, amdgpu_vm_pt.c:450-457, so normally not SNOOPED: no difference of concern.)
MTYPE confirmed from the headers: gfx11 `map_mtype` can return only 0, 1, 2 or 3; 4 is a defined encoding (C_RW_S).
None of these is shown to cause B-54.

### B-54 fence validation (2026-11-22, orch-22): source and tests only, not installed

`queueFence` accepts, per queue, only the last accepted value or a later pending submission of that queue; adoption
starts it at the value it writes. Anything else keeps the last accepted value and counts in `debug.phx_fence_rejects`.
- tests/phxbringup: submit contention 19 -> 31 scenarios, DMA lifetime 85 -> 127; all 16 test files pass. The previous
  source and eight broken variants of the check each fail at least one of the two.
- built without installing in `~/rx16-build/out/fence-validation-20261122/patched-tree` (UUID
  C07B619A-993C-3920-A8F9-2254B4CD8EE5); warnings and undefined symbols equal the unpatched build.
- limits: a bad reading equal to a pending sequence of the same queue still passes; a fence that stays invalid keeps
  memory pinned and the queue busy instead of releasing it; the counter is lost at a reboot and the flight record
  stores the validated value, not the raw one.

### B-54 fence_reject flight event (2026-11-22, orch-23): source and tests only, not installed

orch-23 approved the fence validation. The first four refused readings of each queue in a boot now write event 20:
a = queue | reader << 8 (submit, retire, hangCheck), b = the value read, c = the value kept; re-adoption does not renew
the four, every refusal still counts in `debug.phx_fence_rejects`.
- 16 test files pass (submit 40, DMA lifetime 129, decoder 7); 14 broken variants and the two earlier sources each fail
  by an assertion. The 14 readable saved records decode identically, the one unreadable snapshot is refused as before.
- built without installing: `~/rx16-build/out/fence-validation-20261122/reject-event-tree`
  (UUID 0558AFDE-363F-3FAF-BED9-B80157EC55B0), warnings and imports as the unpatched build.
- limits: the 4096-event ring can overwrite early refusals; the kext's own text view (`debug.phx_flight_prev`) names
  types up to 16 only, so decode the raw record with tools/phxctl/decode_flight.py.

### B-54 MTYPE audit of host imports (2026-11-22, orch-24; static, nothing changed)

Sources: this repository at 0001984; Linux v6.12 (`~/rx16-build/out/amdgpu-v6.12-ref-20261122`); Mesa f5cb8ee and libdrm
2.4.123 (`~/rx16-build/out/mesa-f5cb8ee-ref-20261122`). The installed RADV (UUID 30853611-A5F6-358B-A958-9EFBABDF75C1)
was disassembled, as the Cobalt64 patches it was built with are not on this machine. Values are the PTE without address
and fragment bits. "0xe" = READABLE | WRITEABLE | EXECUTABLE, MTYPE field DEFAULT.

| Path | Entry | Requested | Ours: final PTE | MTYPE | SNOOPED | Linux v6.12 equivalent | MTYPE | SNOOPED | Equivalence |
|---|---|---|---|---|---|---|---|---|---|
| A no-copy Shared, or Managed < 1 MiB | NVMTLDevice_contract.m:56 | 0xe | 0x0004000000000077 | 4 | 1 | userptr, 0x77 | 0 | 1 | determined, for anonymous memory |
| B no-copy Managed >= 1 MiB: the caller's pages as shadow (or as the buffer when the second allocation fails, :53) | NVMTLDevice_contract.m:46 | 0xe | 0x0004000000000077 | 4 | 1 | userptr, 0x77 | 0 | 1 | determined, for anonymous memory |
| C A or B over file-backed memory | same | 0xe | 0x0004000000000077 if prepare() accepts it | 4 | 1 | none: ANONONLY refuses a VMA with a file (EPERM) | - | - | **OPEN: no equivalent** |
| D IOSurface, linear image over its pages | NVMTLDevice.m:934-935 | 0xe, one mapping (the image binds the same memory, nvmtl_vk.c:7568) | 0x0004000000000077 | 4 | 1 | as userptr 0x77; as a dma-buf or native BO it follows that BO's flags | 0 or 3 | 1 or 0 | **OPEN: no single Linux equivalent** |
| E IOSurface, private image + GPU copy over its pages | NVMTLDevice.m:942, 981 | 0xe for the pages | 0x0004000000000077 | 4 | 1 | as D | 0 or 3 | 1 or 0 | **OPEN: as D** |
| F IOSurface multi-plane / unaligned / refused import | NVMTLDevice.m:966-983 | the surface's pages are not mapped (CPU copies) | none for the surface | - | - | - | - | - | not a host import |
| G no-copy refused import (copy) or NULL pointer | NVMTLDevice_contract.m:60, :27 | the pages of the caller are not mapped | none for the caller | - | - | - | - | - | not a host import |
| H IOSurface "family VRAM" | NVMTLDevice.m:946-960 | - | - | - | - | - | - | - | unreachable: `nvmtl_nvk_stage_import` is absent from the installed RADV (nvmtl_vk.c:1920) |

Our chain, the same for A-E:
1. nvmtl_vk.c:1463-1466: VkImportMemoryHostPointerInfoEXT.
2. Mesa radv_amdgpu_bo.c:836 calls va_op with bo_flags 0; :41-47 gives 0xe. Installed binary: `movl $0xe, %r9d` in
   `radv_amdgpu_winsys_bo_from_ptr`; `acd_kext_gem_va` copies the operation/flags qword unchanged to selector 5.
3. PhxBringup.cpp:3984 imports with kIODirectionInOut; :3989 wires it.
4. :4077 stores the flags in the map record; :4079 calls vmMap **without them**.
5. :2447 writes `pa | kPteSysFlags`; :1968 is 0x77 | 4 << 48. It is the only place that writes a valid leaf PTE.

Linux chain, userptr:
1. libdrm amdgpu_bo.c:581 ANONONLY | REGISTER | VALIDATE; amdgpu_ttm.c:722-724 refuses file-backed VMAs.
2. amdgpu_gem.c:445-446 creates the BO with flags 0; amdgpu_ttm.c:1117 makes it ttm_cached.
3. amdgpu_gem.c:692-694 -> gmc_v11_0.c:437-452: DEFAULT -> MTYPE_NC = 0 (navi10_enum.h:285).
4. amdgpu_vm.c:1205 -> amdgpu_ttm.c:1354-1355 SNOOPED; :1379 adds the GART default MTYPE_UC | EXECUTABLE.
5. amdgpu_vm.c:1244 -> gmc_v11_0.c:484-488 replaces EXECUTABLE and MTYPE with the mapping's (so 0, not UC). :501-504
   would force UC only for COHERENT / EXT_COHERENT / UNCACHED BOs; a userptr BO has none of them.
6. amdgpu_vm_pt.c:700-742: gmc_v11 has no override_vm_pte_flags, so MTYPE stays 0.

Result:
- for anonymous no-copy memory the only differing PTE field is MTYPE: ours 4 (C_RW_S), Linux 0 (C_RW_US). SNOOPED,
  SYSTEM, VALID, R, W, X are equal;
- for IOSurface and file-backed memory Linux has no single equivalent (rows C, D, E): no target value follows from it;
- vmMap drops every requested flag. Imports lose nothing today except DEFAULT -> 0. For other BOs a requested UC
  (GL2_BYPASS, 0x80 in the installed RADV) or a read-only mapping (WRITEABLE absent) becomes MTYPE 4 and writable;
- not shown: that 4 is wrong on this hardware or causes B-54. Runtime flags were not captured; the plugin was read from
  the source, not from the installed binary (md5 b7ef9312418538bafa32e4fdd94585e4).

### B-54 / B-61 write permission (2026-11-22, orch-25): source and tests only, not installed

orch-25 approved the MTYPE table. doGemVa now passes WRITEABLE to vmMap and only bit 6 of the leaf PTE follows it:
0xe -> 0x0004000000000077 (as before), 0xa -> 0x0004000000000037.
- DMA lifetime 129 -> 183 scenarios, all 16 test files pass; ten broken variants and the previous source each fail by
  an assertion. Built without installing: `~/rx16-build/out/fence-validation-20261122/write-permission-tree`
  (UUID 78E523C4-7469-3842-B7CA-C7372091AD6E), warnings and imports as the unpatched build.
- callers: RADV (0xe, or 0xa for read-only BOs and the guard page) and tools/iosurf/import_test.c (0xe). RADV creates
  read-only: command buffers, gfx init, descriptor pools, the queue descriptor, border colours, the zero page, shader
  arenas.
- after an install a GPU write to those becomes a write-protection fault: the context register enables it (0x01fffe07,
  bits 19/20) and the hub redirects it to the dummy page (debug.phx_vm_fault_redirect = 1 by default). Read from the
  sources; not seen on the GPU. Faults that were silent writes until now may therefore appear.

Open, found while checking the callers: RADV creates command buffers with 0xd2 (CPU_ACCESS | GL2_BYPASS |
NO_INTERPROCESS_SHARING | READ_ONLY; installed binary, radv_amdgpu_cs_create / _grow), which its va_op turns into 0x8a:
READABLE | EXECUTABLE | MTYPE_UC. Linux maps them UC (3); we map them MTYPE 4. The submission fence writes GL2 back but
does not invalidate it, and the CPU reuses these buffers. That the CP can fetch stale commands this way is a hypothesis.

### B-61 UC request (2026-11-22, orch-26): source and tests only, not installed

orch-26 approved 505c9bc. vmMap now takes the GEMVA flags: `(flags & 0x1e0) == 0x80` writes MTYPE 3, every other request
keeps 4. 0x8a -> 0x0003000000000037, 0x8e -> 0x0003000000000077, 0x0a / 0x0e unchanged from 505c9bc, 0xaa -> 4.
- DMA lifetime 183 -> 406 scenarios, all 16 test files pass; 13 broken variants and two earlier sources each fail by an
  assertion. Built without installing: `~/rx16-build/out/fence-validation-20261122/uc-request-tree`
  (UUID 473B995E-1935-3E1F-B952-2BB2736815FC), warnings and imports as the unpatched build.
- the unpatched tree rebuilds to the loaded kext's UUID (6C550A97-6A1B-3052-891C-D74371141BDF, 00cc3cc), so a candidate
  from this tree differs from what runs now by b49d6e8, 0001984, 505c9bc and this commit only. A copy of the installed
  kext is in `~/rx16-build/out/claude-b63walk-20261121-171324/PhxBringup-b63.kext`.

### B-54 VM flush / HDP ordering audit (2026-11-22, orch-27; static, nothing changed)

PhxBringup at 30a58ac (line numbers below are its), Linux v6.12 in `~/rx16-build/out/amdgpu-v6.12-ref-20261122`,
bare-metal x86-64 APU, gfx context. The Linux ring sequence (base, request, ACK) is the `!ring->is_mes_queue` branch of
gfx_v11_0_ring_emit_vm_flush, a kernel ring like ours; a MES queue invalidates by another path (gfx_v11_0.c:5744-5745).

**Case A: a PTE changes under a VMID the context already has**

| # | Step | PhxBringup | Linux v6.12 |
|---|---|---|---|
| 1 | Write the entries | CPU into system RAM, clflush each (:2056, :2455-2456); UNMAP only after the client's work retired | SDMA job for gfx contexts (amdgpu_vm.c:2449, :2702-2705); a clear waits for the VM's submissions (:1168) |
| 2 | Order the write | mfence (:2078) | the CS depends on the update fence (amdgpu_cs.c:1127, :1138, :1170) |
| 3 | HDP for the page tables | none; system RAM, not written through BAR0 | none: skipped on this APU (amdgpu_device.c:6389-6391) |
| 4 | Invalidate | at once, by MMIO on engine 17, also while the VMID has work running (:2471, :2498; deferred while parked :2149) | on the ring of the next job, only if needed: clear / moved / freed table (amdgpu_vm.c:1452, :1225, amdgpu_vm_pt.c:949; amdgpu_ids.c:380). A fresh MAP needs none |
| 5 | Before the invalidation takes effect | no wait for the queue | pipeline sync on the previous fence, waited by PFP on gfx (amdgpu_vm.c:618, :690) |
| 6 | Wait for the ACK | CPU polls bit vmid (:2086-2092) | the CP waits, PFP engine on gfx (gmc_v11_0.c:369-372, gfx_v11_0.c:6078-6081) |
| 7 | PFP_SYNC_ME | none on either queue | gfx ring only, after every vm_flush (gfx_v11_0.c:5750-5753); compute has no PFP |
| 8 | HDP for the ring | WC drain + read back, HDP flush, wptr, HDP flush, mfence (:2662-2677) | none: the CPU reaches the carve-out by its physical address (gmc_v11_0.c:690-692) |
| 9 | First IB fetch possible | after the doorbell (:2679), so after the ACK | after vm_flush in ring order (amdgpu_ib.c:217, :264, :310) |

**Case B: the VMID goes to another context**

| # | Step | PhxBringup | Linux v6.12 |
|---|---|---|---|
| 1 | Old user finished | lastSeq <= retired over both queues, decided by the CPU (:2158, :2167) | an idle VMID (amdgpu_ids.c:423), then pipeline sync on the ring (amdgpu_vm.c:690) |
| 2 | New tables ready | already clflushed at MAP | update fences, as in A.2 |
| 3 | Table base | MMIO lo, hi, CNTL, range (:2183-2189) | WRITE_DATA on the ring, engine 1 on gfx (gmc_v11_0.c:361-367, gfx_v11_0.c:6052) |
| 4 | Invalidate + ACK | mfence, MMIO, CPU poll (:2190) | write + wait on the ring (gmc_v11_0.c:369-372) |
| 5 | PFP_SYNC_ME | none | gfx ring only |
| 6 | Flush fence | none | a fence after the flush becomes id->last_flush (amdgpu_vm.c:713, :721) |
| 7 | IB | packets written after vmBind returns (:2608, :2633), HDP flush, doorbell | IB packets after the flush fence, same commit |

**HDP.** Two separate rules: the ring lives in VRAM and is written through BAR0 here, so its MMIO flush is needed and
present (remap dword 3607 live). Linux skips job HDP flushes on this APU, but its *direct* invalidation path still
flushes HDP first (gmc_v11_0.c:229 calls the HDP function without the APU check); vmFlushTlb does not.

**What the ACK proves, from the sources:** PER_VMID_INVALIDATE_ACK was read as 1 after a request naming L1 PTE, L2 PTE
and PDE0..2 (gcvm_invalidate_fields.h), over the whole address range: bring-up programs the engines' ranges
(mesboot.c:175, as gfxhub_v3_0.c:344-349). Nothing more. The crash boot's logged `ack17=0x1` is the answer to bring-up's
VMID 0 request (mesboot.c:190-194); it says nothing about the client VMIDs 8..15 at the time of the crash.

**Guarantees the sources do not give (OPEN)**
1. that the ACK also covers translations or command data the PFP already fetched. Linux's only statement is the comment
   at gfx_v11_0.c:5751, "otherwise we might get invalid PFP reads";
2. that the ACK waits for accesses already issued with the old translation, or touches GL2 data. Memory release relies
   on the fence before it, not on the ACK;
3. that an MMIO invalidation is reliable with GFXOFF. Linux sends direct flushes through MES/KIQ "for GFXOFF to function
   properly" (gmc_v11_0.c:231-239). gfxAwake goes on after a refused DisallowGfxOff or a 50 ms wake timeout (:3235-3243);
4. that the range registers keep their values across GFXOFF: never read back;
5. that adding VMID 0 to every request is harmless (:2079). Its ACK is never awaited, so the next request on engine 17
   may be written while it is pending. Linux sets one bit (gfxhub_v3_0.c, get_invalidate_req).

**Defect visible in the source (B-62):** :2087 accepts an all-ones read of the ACK register (a failed MMIO read) as an
acknowledgement; bits 17..31 are not defined in that register. Pages are then released. Not seen in any record.

### B-62 TLB ACK (2026-11-22, orch-28): source and tests only, not installed

The request is 0x00F80000 | 1 << vmid. An acknowledgement is a reading with that bit set and bits 17..31 clear; SEMAPHORE
and other VMIDs' bits do not matter. Anything else keeps polling up to the same 100 ms, then failDma with pages held.
- DMA lifetime 406 -> 650 scenarios, all 16 test files pass; eleven broken variants and the previous source each fail by
  an assertion. Nothing in the kext changes VMID 0's translations; bring-up (mesboot) sends its own VMID 0 request.
- built without installing: `~/rx16-build/out/fence-validation-20261122/tlb-ack-tree`
  (UUID 58E1B338-FF0E-3A20-84C7-64EA2D303EBC), warnings and imports as the unpatched build.
This closes the orch-22..28 source round: five driver patches, none installed, none run on the GPU, none shown to be the
cause of B-54.

### Install package for 0b1ea2a (2026-11-22, orch-29..30): prepared, not installed

`~/rx16-build/out/phx-install-0b1ea2a-20261122` (manifest SHA-256 a7b3f4c6148e3d00422f91f991cfada1a18bfd8f94d830a69f9e8071fc1d676b). The build in
`phxbringup-candidate-0b1ea2a` is unsigned (build.sh does not sign) and is not the package to install; the package is
ad-hoc signed, same UUID 58E1B338-FF0E-3A20-84C7-64EA2D303EBC, binary SHA-256
92617d14dffbff6bae919fde1fef0edf7310d550438724bb0fcb30581ed664d3.
- `run.sh check|apply|rollback`, `verify.sh after|before`, `ROLLBACK.txt` (for a Tahoe that does not boot: two folder
  renames from CachyOS). Replaces EFI/OCT-SLEEP/Kexts/PhxBringup.kext only; the 6C550A97 build stays as PBWALK63.
- orch-31: reserved directory names compare without case (FAT32).
- tests: installer 15 (APFS and a FAT32 image), scripts 16 with fake commands. The ESP was not mounted.
- EFI write and reboot need the user's explicit consent; a GPU test needs a separate one.

### 0b1ea2a installed (2026-11-22 11:02:16): EFI only, before the first boot with it

The user chose "Kurulumu onaylıyorum" for backup, install, a reboot with acceleration off, and rollback if needed (not a
GPU test). `run.sh check`, then `run.sh apply`: exit 0. Re-read from a read-only mount: UUID 58E1B338, binary
92617d14..., signature valid, PBWALK63 = 56c1409c... (6C550A97), config.plist unchanged, no ._ files. Independent copy
in `live-before` matches. The menu entries named in ROLLBACK.txt exist. Next: reboot, `verify.sh after`.

### 0b1ea2a first boot (2026-11-22 11:04:16, boot 3A7AB012-3401-49FC-BB4A-E4D108735931, GPU not initialized)

`verify.sh after` passed: UUID 58E1B338, IONDRVFramebuffer active, no PhxAMDFB / NMXAccel, phxboot-off present, nothing
armed, TLB timeouts / DMA stop / VM faults / quarantine / fence rejects 0, gpu_state 64. Orderly restart (previous
shutdown cause 5, no valid machine-check bank, no panic report, no matching corruption line in the kernel log).
One new report: the shutdown stall of the previous boot (still the old kext), B-31, 43rd kept on this install. Decoded
with `spindump -i`: none of its 775 kernel frames lies in the address ranges of PhxBringup, PhxAccel or PhxCPPC.
This boot shows only that the kext loads and stays idle. None of the five fixes has run: no queue, mapping or
invalidation happens with the GPU off.

### Headless compute test package (2026-11-22, orch-32): prepared, not run

`~/rx16-build/out/headless-compute-0b1ea2a-20261122` (manifest SHA-256 b08fb031447da98197833db215be9b424221aee6e53ec29cb9bbe7bdceafa07d), pinned to boot 3A7AB012 and the installed
tool / plugin hashes.
- `runner.py check`: read-only (passed). `run`: preflight, observer, one `rx16_headless_test.py --run`, one argument-less
  mtlprobe, 120 s of 1 Hz counters, kernel corruption lines and new reports, at most 600 s; the first deviation stops new
  work; a root guard reboots on completion, a dead runner or the deadline. `post`: verdict PASS / FAIL / INCOMPLETE from
  the live result, flight_prev (fence progress, bad events), reset reason, reports, allow list.
- orch-33: fence progress counts only for a submission attributable to this mtlprobe (time window + a client opened and
  closed by it; addresses are reused, so opens and closes pair in order); only verified samples count, by when they began;
  the guard starts nothing after a STOP; the allow list is restored only on a verified GPU-off boot from a matching
  backup; unreadable report directories and failed reboot commands are reported (also fixed in tools/phxctl/crashwatch.py).
- orch-34: a submission is the probe's only when its client is the only one open then; post needs a read, valid, different
  boot UUID before it writes. The bring-up flight ring holds 4096 events and SMU telemetry writes 4 a second, so it is
  full 17 min after boot: instead of refusing a wrapped ring, the runner takes a registry census (0 native clients) just
  before mtlprobe and the judge requires a record reaching back to before the run.
- orch-35: approved; only empty ioreg output is a census of 0, anything unrecognised stops before mtlprobe. (The "eight
  mutations checked" in that report was written before their result: 7 of 8 failed by assertion then, 10 of 10 now.)
- 48 tests with a fake machine, 20 of 20 rounds on two pythons, 12 broken variants caught; the probe judge accepts eight
  saved real outputs; the flight judge passes the clean 11-21 headless record and fails the 06:32 one.
- A PASS would show one compute job with the desktop off, not that B-54 is gone.

### Headless compute test of 0b1ea2a: PASS (2026-11-22 12:33:25 - 12:36:36, boot 3A7AB012; orch-32..35, user consent)

`~/rx16-build/out/headless-compute-0b1ea2a-20261122/run` (package manifest b08fb031..., flight_prev.bin SHA-256
af93a075129b05c40b6a07b643b8d7ac1c2f485aabec5edacee5431a7019a754). One bring-up, one mtlprobe, then the guard's reboot.
- 12:34:33 probe, 0.715 s: 780M / NVMTL, status 4, 4096/4096. Watched 121.8 s after it; 190.3 s in all.
- 190 verified samples, largest gap 1.008 s: fence rejects, VM faults, hang kills, DMA stop, TLB timeouts, quarantine and
  kernel text hits 0 in every one; gpu_state 64, then 67; headless 1, display gates 0 once published.
- flight record: census 0 clients before the probe; its one client made submissions 1 and 2, **both on the gfx queue**;
  gfx_fence_done 2, recorded after them; no bad event, no drop of events.
- next boot 51F6C2C3: `verify.sh after` passed, shutdown cause 5, no valid machine-check bank, no kernel corruption line,
  no crash, allow list identical. The shutdown-stall report (B-31) has 0 of its 686 kernel frames in our three kexts,
  this time with the new kext and the GPU up at shutdown.

What ran: the fence check accepted real values on gfx; at least one TLB ACK passed the new rule (no submission is
published without it); the job completed with command buffers that RADV requests read-only + UC, with no fault (from the
installed RADV's flags, PTEs not read back).
What did not run: any submission on the compute queue, every reject path, VMID reuse, host / IOSurface imports,
concurrent clients, render, sustained load, the accelerated desktop. A PASS of one job does not say that B-54 is gone:
the earlier long headless loads (E1, E6, E7) were clean on the old driver too.

### Host-import test package (2026-11-22, orch-36b / orch-37): prepared without the GPU, not run

`~/rx16-build/out/headless-import-0b1ea2a-20261122` (SHA-256 of SHA256SUMS 07d63bd2cdaef0f366c6df5557649c806596b4a3e2023f5dd1a8c16bfcce877b),
pinned to the GPU-off boot 51F6C2C3. Built from the approved compute package; guard, helper, crashwatch, decoder and
verify.sh unchanged. One bring-up, one compute job whose 16384-byte output is the probe's own pages, then a reboot.
- import path as read: plugin `newBufferWithBytesNoCopy` (its only fallback is its own logged copy), installed RADV
  selector 21 with the caller's address (by disassembly, no bounce branch), kext `withAddressRange` + prepare, PTEs from
  that descriptor's physical segments. The kext writes no flight event for an import.
- the probe submits only if the plugin log holds both import lines once each, whole, with its pid, address and size,
  and no other import line; only ENOENT counts as "no STOP". The pages are held to exit (B-60: the deallocator's
  arguments are not used). A copy, an unclear path or an unseen release within 5 s is INCOMPLETE, with no second attempt.
- watcher: own process, libSystem only, 512 MiB filled once, wired, read-only, one pass a second: three passes before
  the bring-up, one before the probe, every pass within 3 s of the one before, one after the last 120 s. A difference
  (time, offset, expected, first read) stops new work and is FAIL; a lost watcher is INCOMPLETE. Clean covers only that
  region and time (~3 % of RAM).
- found while testing: a STOP written in place could be read empty, which turned a difference into INCOMPLETE and could
  end the watcher before its record; now renamed into place, and a difference wins after any earlier stop.
- found by orch-37: the probe's own log check took substrings, and a fresh pass could hide the gap before it. Both fixed;
  orch-37 asked for no further review after passing tests.
- 82 tests on Python 3.9.6 and 3.15.2 (fake inputs, the packaged probe source on a fake Metal device, the real watcher
  with injected damage); 46 of 46 broken variants fail by assertion; 140 s watcher rehearsal max gap 1.014 s, no swap;
  `runner.py check` PASS. None of this touched the GPU.

### Host-import test of 0b1ea2a: PASS (2026-11-22 16:02:00 - 16:05:13, boot 51F6C2C3; orch-36b / orch-37, user consent)

`~/rx16-build/out/headless-import-0b1ea2a-20261122/run` (package manifest 07d63bd2..., flight_prev.bin SHA-256
4881de423744cf4ea98b359cad6961ef16aac56ff6052babcb6b5171c128ce9c). One bring-up, one job, then the guard's reboot.
- probe 0.623 s: status 4, 4096/4096, again 4096/4096 after the buffer's release. The plugin logged a direct import of
  exactly the probe's 16384 bytes before submission, no copy or refusal.
- watcher: 192 passes over 191.6 s of its 512 MiB, no difference, largest gap 1.030 s; 3 passes before the bring-up.
- 193 samples, every safety counter 0, largest gap 1.006 s; watched 120.1 s after the probe.
- flight record: census 0, two submissions, **both on the gfx queue**, gfx_fence_done 2; no bad event, no event drop.
- next boot 6EAF6A62: `verify.sh after` passed, shutdown cause 5, no valid machine-check bank, no kernel corruption line,
  no crash, allow list identical. Shutdown-stall report (B-31): 0 of its 658 kernel frames in our kexts.

It shows one host-import job without a fault and no change in the watched region (~3 % of RAM) for that time. It does
not show that B-54 is gone: the corruption was only ever seen under the accelerated desktop, which has not been run on
0b1ea2a. The owner asked on 2026-11-22 to stop adding headless tests and get to an on-screen test.

### E25 on-screen test package (2026-11-22, orch-38 / orch-39): prepared, not installed, not armed

`~/rx16-build/out/screen-e25-r2-0b1ea2a-20261122` (SHA-256 of SHA256SUMS 6d207092c6b8a1c1fb610757f3440e4bc00f9a9dcc8388a3964d3bf7ed9bb6fa; the
first package without `-r2` is superseded). One accelerated desktop boot of 0b1ea2a with E24's display settings: up to
30 min of the owner's normal use from "Hazır", no synthetic input, always ended by a reboot to the GPU-off boot.
- stops: 512 MiB watcher, eight counters, kernel log, both report directories, WindowServer pid, a gap over 5 s in the
  observation, the owner. A static screen is recorded, not a stop.
- three independent ends: the runner (only on a verified E25 boot), its guard process, and phxboot's one-shot timer
  (8 min without "Hazır", else 40 min; no GPU before its child answers). The root script is installed only with the
  owner's consent and restored afterwards with its digest checked.
- preconditions: a read-back-verified backup on another disk of the folders the owner chooses, every commit and the
  uncommitted work (this Mac had none), then the owner's explicit consent. A clean run is recorded as
  "30 dakikada bozulma gözlenmedi", not as fixed.
- orch-39 found four defects in the first package (automated load, timer reported success early, wall clock and weak
  post, an empty backup record passed); fixed, no further review asked. Rehearsed without the GPU: 19 + 26 tests.

First backup attempt for E25 (2026-11-22 16:45:20 - 16:47:01): **failed**, B-64 (USB host system error, volume lost
mid-write). No verification record was written, so E25's check still refuses. Nothing was installed or armed.
orch-40: one retry on that stick (another port, screen awake), verified only after eject + replug + read-back against the
source hashes; B-64 alone does not block E25. Package r2 resealed with that backup tool (21 tests, manifest da3d5aabab964b5c3b476945a71e368c58b3a0bab28505ca0cf3147fcd324a7e).

Second B-64 (17:50:09): hashing the replacement stick before any write (read only, 25 s) ended in the same XHC0 system
error. Nothing was written by the test or deleted; no backup exists yet. XHC0 is function 3 of the GPU's PCI device,
so orch-40's "B-64 alone does not block E25" (made on one failure) goes back to the orchestrator.

B-64 split (orch-41 / orch-42, 19:12:48 - 19:18:52): on XHC3 the Verbatim stick passed fsck_exfat -n and a full read of
its 64 files (9.48 GB, hashes saved), with no disconnect and no controller error; XHC0 had failed twice within a few
hundred MB. The E25 backup goes to that stick on XHC3 and counts only after eject, replug and read-back. The CachyOS ISO
was moved to the stick's Trash in Finder before the check; it is left there.

Third B-64 (19:19:41, XHC3): the backup write on the "good" controller ended in the same system error after 16 s; no
record, no backup. **Correction:** the XHC3 read that passed used F_NOCACHE, while the three failing transfers were
cached, so it did not separate the controllers. By orch-41's own condition E25 is postponed. The stick takes no more
writes (orch-40); it was ejected, nothing was deleted.

Linux check of B-64 (orch-44, 2026-11-22): the owner read the Windows ISO from a read-only mount in the same XHC3
socket. The SHA-256 was correct. The same boot also logged eight `sdb` read errors at 77.3 and
79.49 s. Their read is unknown: the grep we gave did not select reset, disconnect or hostbyte lines. The photos do not
show the macOS 0x20 error in Linux and do not exclude it; this is not a clean run and does not unlock E25.

Memory map from that boot's e820 against macOS: System RAM 12682514432 bytes against Conventional 12682510336, one page apart.
0x340000000-0x43fffffff lies in an e820 reserved range, as do the fixed physical mappings found on our GPU-off path
(flight record, FCH/watchdog MMIO). For macOS only totals were compared, so this comparison cannot determine whether macOS gives these addresses to the page cache.
It also says nothing about the IOMMU state under macOS or about dynamic DMA addresses.

Owner's addition to the Linux check (orch-46): there were two runs. The stick was pulled by accident during the first;
it stayed in for the second, whose hash was correct. The pull can explain the eight errors, but the photos do not show
which run they belong to. The journal is optional and the backup does not wait for it: next is a verified backup to a
non-USB target the owner picks. An uncached-write trial on an empty stick would need its own consent.

IOMMU hypothesis (orch-51, 2026-11-22, unproven): the IVRS table's IVinfo is 0x203043. Bit 1 is set, which as we read
the AMD IOMMU spec means the firmware signals preboot DMA protection and may leave the IOMMU enabled at handoff with its
own device-table entries. Linux takes the IOMMU over (default domain Translated); macOS has no AMD IOMMU driver and never
touches it. NVMe works, so a restriction would have to be per device (xHCI counted as external-facing). The GPU sits
behind the same IOMMU, so a link to B-54 is possible but not shown. The control register (0xfd200018) cannot be read
from user space. orch-51 chose, in order: an uncached-write trial on an empty stick (owner consent given), then a
read-only measurement of the IOMMU state if the error persists; a BIOS toggle of DMA protection / IOMMU only with
separate consent. E25 needs a fix applied in macOS under which the cached read and write that failed before pass at
least twice on a separate test stick with matching read-back, plus a verified backup and new consent.

OpenCore logs (81 files, 2026-11-09 - 13, kept outside the repo): DevirtualiseMmio frees 0xE0000000 (0x10000 pages) and
0x440000000 (0x20200 pages) and skips 0xFD000000, 0xFEE00000 and 0xFEE01000, matching Linux's MMIO removals.

Backup (2026-11-22 23:28): an unencrypted staging copy on the internal disk's Desktop, 3.0 GB, `SHA256SUMS.txt` beside
it; the 110 files that may hold the serial or network secrets stay out. The tool flagged one difference: Finder's
`.DS_Store` on the Desktop changed one second after the folder was made there; the 33 Desktop members match, the git
bundle verifies. The owner copies it to the stick in Finder (a cached write, so also a B-64 test); we then compare the
stick copy against the sums with uncached reads, nothing written by us. orch-52 (for the empty-the-stick route, not
used yet): list the contents first and stop on any file not agreed; verify the device and partition before touching it;
after the 3 GB trial and after the backup, eject, replug and check every expected file; the backup alone does not
unlock E25.

Fourth and fifth B-64 (2026-11-23 01:19:12 and 01:26:40, XHC3 through the dock's USB 2 hub): the owner's Finder copies
of the staging backup (cached writes) ended in the same 0x20 system error, 23 s after mount the first time; every device
on the hub (keyboard, LAN adapter) was torn down and recovery re-enumerated the stick. Count: six failures, all through
the page cache.

Uncached route (orch-53 / orch-54): the stick's identity checked (Volume UUID of 22 Nov), only the trashed CachyOS ISO
deleted to make room, then a 1 GB F_NOCACHE write (495 s) with no controller error; after the owner's replug at 11:59
the uncached read-back matched (998244352 bytes). The owner's retried Finder copy turned out complete: after the same
replug, uncached reads of all 14 files (13 sums + the sums file, 3175840360 bytes) matched the Desktop source, no extra or
missing files, no kernel USB error since 01:35. orch-55: this is the verified USB backup; the uncached trial passed, but
B-64 is not shown fixed. Next (orch-55, separate consent): the owner records the BIOS value and turns only IOMMU off; GPU
off, on a separate stick with no important data (not Ventoy, not the rescue stick), a cached read and write twice, each
read back after a replug; revert the setting on failure.

IOMMU off (2026-11-23 12:11 boot): the owner turned IOMMU off in BIOS setup. Evidence from IOPCIFamily's boot scan: on
2026-11-22 21:56 it found `0:0:2 (0x1022:0x14e9) class-code 0x080600 cmd 0x0004` (the AMD IOMMU, bus mastering on);
in the 12:11 boot bus 0 goes from 0:0:0 to 0:1:0 and no 0:0:2 exists. GPU off (kill switch), no one-shot armed, no
USB controller error in this boot. This macOS build does not publish the ACPI tables in the registry, so the IVRS table
could not be checked here. The orch-56 test (cached read of the GParted ISO against the hash of the clean uncached read
of 22 Nov, cached 1 GB write to a new folder, uncached read-back after a replug, twice, then the 14 backup files
again) waits for the owner to plug Ventoy in and say start.

B-64 test with IOMMU off (orch-56, 2026-11-23, GPU off, Ventoy on XHC3 through the dock hub): two rounds, each a cached
read of the GParted ISO (649068544 bytes, hash equal to the clean uncached read of 22 Nov, 17 s) and a cached 1 GB write
to a new folder (141 s, 183 s), and after the owner's replug an uncached read-back that matched (12:28, 12:32). Then all
14 backup files matched again. No `hardwareExceptionThreadCallGated` in the whole boot; one READ error at 12:19:34 came
from the stick bouncing in the socket while it was plugged in (connection lost and re-enumerated three times in 5 s).
Under the same load the controllers failed six times out of six with IOMMU on. orch-56: this supports the setting as a
workaround. B-64 is not explained (what the firmware's IOMMU blocked), and the BIOS value must stay off.

E25 backup record (orch-57): the package's `backup.py make` does not apply the 110 exclusions to the owner's folders,
so it is not used. The verified stick backup is kept as it is; an `guncelleme-*` subfolder gets a fresh git bundle and
the new or changed files under the same filter (dry run: 96 files, about 324 MB; left out 110, none beyond the approved
list). The tool writes backup.py's own `written` record from the real member lists and hashes; then eject by script,
replug, `backup.py verify`, eject again, E25's check, and only then the consent question (it must name IOMMU off, the
temporary phxboot install, the one accelerated boot and the data-loss risk). The staging copy moved from the Desktop to
`~/RX16-yedek-staging`. No commit between the update and E25 (the record pins the repository state).

## E25 (2026-11-23, package r2 fixed by orch-58, IOMMU off in BIOS)

Attempt 1 (12:56 accelerated boot): the E25 load did not start. `e25.py run` refused ("phxboot did not start an E25
boot") because `System.boot_log()` split the log on `\n== ` and the bring-up writes its own `== ... ==` section lines;
the tests had stubbed the parser. phxboot's 480 s timer rebooted GPU-off. The owner used the desktop about 5 minutes:
no freeze, no visible corruption; it feels like 30 Hz (scan-out is the BAR copy). Fixed: the boot's part starts at the
last dated `== YYYY-MM-DD HH:MM:SS phxboot` header with `boot_sec() <= at <= now`; tests for bring-up sections, a header
60 s older than the boot and a future header (22/22); resealed (SHA256SUMS sha cc676715...). `attempt-1.json` and
`armed-1.json` kept.

Attempt 2 (13:11 accelerated boot, GO at the owner's "Hazır" 13:14:49): **verdict HATA after 304 s of use**. At
13:19:52.748 the kernel logged `apfs_announce_hash_mismatch: disk1s8 Data hash mismatch for 16384 bytes at offset 1982464
in compressed data stream ... of inode 1152921500312575936` (= /usr/sbin/bluetoothd on the sealed system snapshot),
`decmpfs_pagein_compressed: Verification failed with error 94` (valid_pages 2/3, invalid 2/1), then `apfs_pagein ... error
94 (bluetoothd)`; one process exited by a signal. The runner stopped on it and the machine rebooted GPU-off (13:20:25).
Post: boot ok, APFS verify of `/` and Data clean, no machine-check bank. The file reads back whole at 13:2x with the GPU
off (sha256 579bb5f5...), so the bytes on disk are fine: the page-in buffer was changed in RAM after the NVMe read.
Counts of APFS page-in errors per boot today: GPU-off 12:11, 13:05, 13:20: 0; GPU-on 12:56: 0; GPU-on 13:11: 1. The
earlier event of the same kind (2026-11-21 22:06:04, E18's boot) was the same file at another offset (3653632), with
another wrong hash: no fixed bad spot. With IOMMU off, B-54's corruption still happens on the accelerated desktop, and
no freeze occurred in either session (5 + 5 min).

After E25 (2026-11-23 13:2x): old phxboot restored (digest b816cce5 checked), kill switch present, nothing armed.
Review without Codex (the orch-59 consult was blocked; see the session notes), read-only so far:
- Buffer lifetime in PhxBringup: freed BOs that the GPU may still use become zombies and are released only after their
  seq has retired and their dead mappings are unmapped (TLB invalidated); a context's memory is held until retirement +
  invalidation. No early release found on these paths.
- VM context: CNTL 0x01fffe07 = 4 levels (depth 3), block size 9, as gfxhub_v3_0; PDEs child|7; leaf PTE 0x77 | MTYPE.
- The scan-out copy writes whole pixels (l10r forces alpha with the colour), so it does not make a byte-3-only change.
- The 13:19:52 page-in failed twice within a millisecond on the same 16 KB (invalid pages 2 of 4, then 1 of 4): the
  writer was active at that moment, not one late write.
- run/samples.jsonl: of 19 sampled counters only `nvaccel_iop_ok` (304 -> 8940) and `phx_mem_bytes` (148 -> 582 MB)
  moved; no GPUVM fault, TLB timeout, fence reject or deferred release. The copies average about 19 per second over
  460 s, which matches the owner's "feels like 30 Hz".

Static against fresh pages (2026-11-23): in E25 the runner's watcher held 512 MiB wired with a pattern and found no
change, while a 16 KB page-in buffer was changed. Writes spread over all RAM would have hit 512 MiB long before a 16 KB
buffer, so the writer lands on pages that were just taken from the free list (or a small set of addresses), not on
memory held all along. Next trap, `tools/b54trap/recycler.c` (no Metal, no IOKit): keeps 1 GiB as 1 MiB chunks of fresh
anonymous pages, each filled with a pattern unique to the chunk, checked at the end of a ~20 s life and given back;
50 chunks per second. On the first difference it records the page (offset, changed words, byte lanes, old and new
words, the whole page in hex) and writes `STOP` with `"event":"difference"`, which the sealed E25 runner already halts
on (CORRUPTION). Self-test `tools/b54trap/test_recycler.sh`: clean run finds nothing; an injected byte-3 change in a
live chunk is found with the right page, offset, word count and lane.

E25 with the recycler trap (2026-11-23, package r2 as fixed by orch-58, IOMMU off, owner's consent each time):
- 15:00 boot: watcher + recycler ran, but no "Hazır" within 470 s: LOST, the timer rebooted GPU-off. Idle accelerated
  desktop: 16 recycler passes, about 17.2 GB of fresh pages checked, no difference; no kernel corruption sign. post
  said BELIRSIZ with a TypeError in coverage() (no use window, `using_up` None): cosmetic, the package was not changed.
- 15:26 boot, GO 15:32:37: **"30 dakikada bozulma gözlenmedi"**: 1800 s of the owner's use, no stop; the watcher's
  512 MiB and the recycler's 1 GiB of fresh pages (93184 chunks, about 97.7 GB checked) unchanged; post: boot ok, APFS
  verify of / and Data clean, no signal exit, no machine-check bank, no WindowServer report; no hash mismatch, error 94,
  text-page corruption or DMA stop in the kernel log. Copies 29.2 per second over the use window; GPU memory 240 -> 461
  MB; no safety counter moved.
Reading: one clean 30-minute run against one HATA at 304 s (13:11 boot). The corruption is intermittent and is not
fixed; the recycler changes memory use (1 GiB more, fresh-page churn), which may itself change which pages get hit. No
freeze in any of today's three accelerated sessions (B-47).

E26 plan (orch-60, approved): one accelerated boot, E25 with only `nvaccel_iop_sse=1` changed (B-56, 60 Hz), package r3
(`screen-e26-r3-0b1ea2a-20261123`: CONFIG sse=1; INFO adds copy_us, copy_us_max, copy_us_sum, gap1..gap4; 22/22 tests;
the experiment file written to match, the old one kept and restored afterwards); watcher, recycler and stop rules as in
E25; backup refreshed and verified, stick ejected; separate consent naming E23's panic and the data-loss risk. Report:
continuous-motion intervals (target 55-60 copies/s there), gap1 share and mean copy time from counter differences, and
the 30 minutes without error on their own. A panic alone does not show its cause.

E26 (2026-11-23 17:00 boot, GO 17:02:39, owner's consent; E25 with `nvaccel_iop_sse=1`, IOMMU off): **"30 dakikada
bozulma gözlenmedi"**: 1800 s of use, no stop, no panic (no PHYSMAP message), watcher clean, recycler clean (78848
chunks, about 82.7 GB of fresh pages), APFS verify of / and Data clean, no signal exit, no machine-check bank, no
WindowServer report. Copy rate from counter differences: one continuous-motion interval of 787 s (>= 20 copies/s every
second): **59.6 copies/s, mean copy 11.13 ms, gap1 100 %** (every copy one refresh after the previous); the whole
window 26.2/s with idle stretches (median 0, p90 60 copies/s), largest single copy 56.6 ms. The source-lifetime fix
(PhxAccel 5C2F6F29) ran with SSE for 30 minutes without E23's panic; one run, not proof. Old phxboot and the old
experiment file to be restored with the owner's sudo.

B-64 with IOMMU off (2026-11-23 18:30:53, GPU-off boot of 17:33): the fourth backup update (cached write to Ventoy on
XHC3 through the dock hub) ended in the same `hardwareExceptionThreadCallGated: 0x00000020 (system error)`, WRITE(10)
I/O error, recovery re-enumerated the stick. The AMD IOMMU function 0:0:2 is absent in this boot, so the setting was
still off. Clean with IOMMU off before it: two cached read+write test rounds, three backup updates (~0.4 GB each) and
three full verifies (~3.6 GB each). IOMMU off is not the cure; the earlier backups are untouched, the partial folder
`guncelleme-20261123-183023` stays on the stick.

E26 attempt 2 (2026-11-23 18:47 boot, owner's consent; package r3 unchanged): **LOST, no Hazır from the owner** within
the 470 s limit, so no use window started and the runner rebooted GPU-off at 18:55 as designed. The recycler ran while
waiting: 16 passes, about 17.2 GB of fresh pages, clean. Nothing judged. Old phxboot (b816cce5) and the old experiment
file (da5d5e91) restored 2026-11-24 with the owner's sudo. The owner missed this window twice (15:00 and 18:47 boots),
so the next run puts a `HAZIR.command` on the Desktop (touches `run/GO` only while a run waits; removed afterwards):
a double-click on the panel replaces typing Hazır in the chat.

B-64 again (2026-11-24 01:41:03, GPU-off boot, IOMMU off): a cached backup update (Pictures.tar) to Ventoy on XHC3 ended
in the 0x20 system error. update.py now writes the stick only uncached (F_NOCACHE, whole 8 MiB pieces, the git bundle
made on the internal disk and copied); the same update written that way at 01:43 was clean and verified (20814 files)
after a software replug (unmount, USB re-enumeration of the stick, uncached read-back), so the owner no longer replugs.

E26 run 3 (2026-11-24, boot 02:37, r3, SSE=1, IOMMU off, recycler on): GO 02:39:01 by the Desktop HAZIR button; 876 s of
use; at 02:53:37 the owner closed the Terminal window that ran the Claude session, and the runner (its child) got SIGHUP,
halted as OWNER and rebooted GPU-off. Recycler 40 passes, 42.9 GB clean; watcher clean; APFS verify clean; no machine
check, no WindowServer report. post: BOZULMA for the shutdown: decmpfs verification of bluetoothd failed at 02:53:39.12
(f_offset 3653632, 1 valid / 3 invalid, 3 valid / 1 invalid on the retry 1 ms later; WindowServer still logging at
02:53:39.33) and the kernel logged `Text page corruption detected in dying process 162` (bluetoothd).
Log search (kept logs reach 2026-11-23): the same failure, same inode and offset 3653632, six times 12:04:50-12:05:48 on
2026-11-23 in the GPU-off boot of 2026-11-22 21:56 (kill switch, no GPU initialization), always 3 valid / 1 invalid.
orch-62 (Codex): the bluetoothd failure is a separate bug (B-65), the GPU is not needed for it; e25.py keeps halting on
it; next a GPU-off Bluetooth on/off comparison (15 min each, USB storage ejected, same BIOS, normal shutdowns); SSE=1
stays test-only until one full repeat with the runner detached from the Terminal and the owner's stop kept. The runner
is now started by `~/rx16-build/out/b54trap/start_detached.py` (own session, no terminal; tested with a stand-in).

B-65 Bluetooth comparison (2026-11-24, GPU-off by the kill switch, IOMMU off, Ventoy ejected at login, ordinary Apple menu
restarts; three narrow kernel predicates up to the next boot, so each shutdown is included): Bluetooth on, boot 02:54:05,
use from 03:05:08, restart 03:21: 0 page-in failures, 0 text-page corruption, 0 USB 0x20. Bluetooth off (State: Off from
03:24:58), boot 03:21:34, restart 10:41 (about 7 h 20 min): 0 / 0 / 0. The kept logs show bluetoothd failures in 3 of the 16
boots since 2026-11-22 21:56 (plus E18), so two clean runs decide nothing. orch-63 (Codex): B-65 stays an open S1 without
more owner time; go on with the E26 full repeat (restore first, fresh verified backup, Ventoy physically removed, the
owner's consent, start_detached.py). e25.py keeps halting on an integrity failure and records a verified bluetoothd event
as "integrity failure, B-65"; if it comes only in the shutdown the completed 30 minutes count, the run is not called clean
and the event is not tied to B-54.
Package r4 (`screen-e26-r4-0b1ea2a-20261124`): r3 with only e25.py and test_e25.py changed (e25.py 488b2762, tests
2858a7fb). post/judge split out B-65: an `apfs_pagein ... error 94 (bluetoothd)` line and the text-page corruption the same
kernel thread logs within 2 s after it give the verdict "BÜTÜNLÜK HATASI — B-65" (never clean, never BOZULMA unless other
corruption evidence is there too); the note says whether the 30 minutes were complete with the event only after the use
window. A corruption line without that bluetoothd anchor stays BOZULMA. The runner still halts on every such line.
Re-judged, E26 run 3 gives B-65 with an incomplete window (owner stop at 876 s). 24 tests pass.

E26 full repeat, first try with r4 (2026-11-24, boot 11:12:29, consent and sudo from the owner, Ventoy physically
removed, runner started by start_detached.py): the owner clicked HAZIR before the runner was up, so GO came from his
chat "Hazır" at 11:14:47. At 11:15:44 (boot + 195 s) the runner halted ERROR "report updated:
mediaanalysisd-2026-11-24-014534.000.ips" after 58 s of use and rebooted GPU-off. Cause: macOS set analytics xattrs
(SubmissionPolicy, SubmissionSkipped) on old reports in bulk, which changes only their ctime; crashwatch compared mtime
and ctime. GPU counters clean (fence_rejects, hang_kills, ktext_hits, vm_faults all 0). post: HATA for the report
updates only. Recorded per orch-69 as "stopped early because of report metadata"; r4's records kept. r4's post first
crashed (TypeError): the new records() was shadowed by post's local `records` (flight decode); renamed kernel_records().

Package r5 (`screen-e26-r5-0b1ea2a-20261124`, orch-69/70): crashwatch compares mtime, size and the `Multiple` xattr
(getxattr through ctypes; none only for ENOATTR, other errors fail the snapshot, a value that grows or vanishes between
the two calls is read again), not ctime; an end-to-end post() test with a fake machine (it fails on the r4 code).
38 tests. The Desktop HAZIR now waits up to 5 minutes for the runner.

E26 r5 (boot 11:27:36, SSE=1, IOMMU off, recycler on): GO 11:29:35 by the owner's HAZIR; **30 minutes clean**: live
CLEAN, used 1800 s; post "30 dakikada bozulma gözlenmedi" (0 signal exits, APFS / and Data clean, no machine-check bank,
flight clean, no kernel corruption line, no B-65 event, no USB 0x20, other boots none). Recycler 78 passes. Frame copies
in the window: 44338, average 24.7/s, p50 25.1, p90 28.1, p99 58.9, only 35 s above 55/s, mean copy 14.2 ms (E26 run 1:
p50 0, p90 60.2, 747 s above 55/s, mean 11.1 ms): this run sat near 25/s, which looks like 25 fps content.
orch-71 (Codex): SSE=1 becomes the default of the one-shot accelerated test boots (each armed with the owner's consent;
the everyday boot stays GPU-off, B-54 stays open). Restore the old phxboot and experiment file now (owner's sudo),
remove the Desktop HAZIR/DUR (done), keep r5's records. Next E27: one hour of ordinary use with the same settings, with
two minutes of a 60 fps animation verified on the panel at the start and at the end; target 55-60 copies/s in those
stretches, copy time and missed refreshes measured. If it holds: Metal in one app and its latency; if not: the copy path.

Everyday accelerated desktop (B-66, 2026-11-24). The owner wants acceleration every day (orch-72: conditional yes;
E27 dropped as a separate experiment). He agreed to an automatic GPU-off reboot on integrity evidence and to keeping
the Ventoy stick plugged in (ejected). Design and nine review rounds (orch-73..82, KABUL at orch-82):
- phxboot.sh: with /Users/Shared/gpu/phxboot-daily, a phxboot-daily-next made by the guard overrides the kill switch
  for one boot. It is accepted only when its token equals /var/db/phxguard.armed and the guard journal's last entry
  (armed true, same boot and token), no block file exists and the profile is exactly the five E26 lines. The boot then
  takes the one-shot path without the timer: b63, runtime files, safety counters 0, the guard started and ready before
  any GPU work, every profile value and phxfb_alias=0 read back before the release, Metal for WindowServer only, any
  WindowServer report -> m2_fail. Daily mode without the kill switch puts it back. NVRAM clears are verified (forced
  sync, "data was not found"); an unverified clear writes a block and a per-boot marker, and allows one reboot in a row
  at most (no loop). GPU-off boots log "NVRAM verified clear" only when that holds.
- phxguard.py (root LaunchDaemon local.phxguard, started by phxboot): kernel log stream and safety counters; integrity
  evidence (B-65 included) on an accelerated boot -> daily mode off, arming cleared, one GPU-off reboot; on a GPU-off
  boot -> block. Gaps, a damaged journal, a restart within the boot, an unproven NVRAM state of the boot -> no arming.
  At SIGTERM it watches while it waits for kern.willshutdown, 5 s more, then arms: daily-next, NVRAM (read back),
  journal "prepared", re-check, armed record, journal "armed". Blocks travel in the journal until an arming the owner
  asked for (Desktop button, his file with this boot id) is confirmed by the next accelerated boot.
- phxdaily.py: status, install (with put_back on any failure), watch-now (only a verified GPU-off boot), disable,
  uninstall. backup_reminder.sh: a notification when the verified USB backup is older than 24 h.
Tests (fake machines): test_desktop_once 26 (unchanged), test_daily_boot 21, test_phxguard 44, test_phxdaily 9.
Unknown until the first real shutdown: whether kern.willshutdown turns 1 before launchd's SIGTERM. If it does not, no
boot is ever armed (safe) and a controlled-restart button is the next design step.
First real restart (2026-11-24 15:24, boot 461C786C, GPU-off, daily mode on): kern.willshutdown did read 1 (shutdown
true), but launchd removes com.apple.diagnosticd in the same BOOTOUT_ACTIVE_SERVICES batch as local.phxguard
(15:24:10.918 vs .922; diagnosticd exited 11.039), so `log stream` ended right after SIGTERM and the guard recorded a
gap: no arming, a block (safe). The persisted kernel log of that boot ends at 15:24:11.568887, 0.65 s into the
shutdown, a second holding 1.18 M smbfs reconnect lines and no integrity line. No kernel-log watch, live or persisted,
sees more than ~0.6 s past SIGTERM. orch-83..87 (KABUL at orch-87):
- SIGTERM and the stream's EOF are timed when they happen (journal: term, stream_end {at, code, after_term}). The
  stream counts as closed by the shutdown only with a clean EOF (every delivered line handled) after SIGTERM, exit code
  in STREAM_EXIT_OK and kern.willshutdown 1; otherwise a gap. STREAM_EXIT_OK is (0,) until the first ordinary GPU-off
  shutdown records the real code (-15 not accepted). Counters stay watched to the armed record.
- Every 60 s the persisted log of the boot is read up to 10 s ago (log show ndjson; every event must carry a valid
  boot UUID, timestamp, process and message, and the output its full count): integrity lines -> found(); the point
  reached is the last verified point (verified_to).
- An accelerated boot, before ready, reads every pending window (/var/db/phxguard.pending; the previous boot's from
  its last verified point to this boot's kern.boottime is added first): that boot's integrity lines -> found() (daily
  off, one GPU-off reboot); then that boot's own shutdown line, timed inside the window, must be there; a window leaves
  the record only when verified, so a GPU-off boot in between does not lose it; unreadable -> never ready (GPU-off).
  Measured on 461C786C (5-minute window with the smbfs flood): 7.1 s; phxboot waits 30 s. The time after the previous
  boot's last persisted kernel line goes into the journal (prev_unobserved_after, or unknown), in the background.
Tests: test_phxguard 67, the rest unchanged.
First everyday accelerated boot (2026-11-24 16:39). Install 16:35 (the first attempt at 16:18 had failed safely: the
bootstrap came while the old guard was still SIGTERMed; phxdaily now waits for the unload, orch-88/89). GPU-off boot
B2196932: guard ready (off), first persisted scan 16:38. The owner's button, Restart: SIGTERM 16:39:04.10, stream EOF
16:39:04.21 exit 0 (the code is 0: STREAM_EXIT_OK holds), kern.willshutdown 1, armed 16:39:09. Boot 8F471620: daily
branch, the previous boot's window 16:38:04-16:39:34 clean with its shutdown line, guard ready 16:39:44, armed and
released 16:39:53, WindowServer frames on the panel, done 16:41:25, the guard confirmed the E26 profile, counters 0.
The previous boot's last persisted kernel line was 16:39:04.570 (0.47 s after SIGTERM). Every shutdown on this Mac
also leaves a shutdown_stall report, before the daily mode too (48 since 2026-11-2x): not from the guard.

## GPU panel copy on RX16 (2026-11-26)

On macOS 25G342 the first GPU-off boot loaded PhxBringup `FF517B66` and PhxAccel
`B19F054D` at 03:16 CET. Boot `A51EDE98` had the firmware framebuffer, GPU
state 64, kernel text checks on and zero fault, timeout, DMA and quarantine
counters. Before installation, 14 archives containing 21,659 file entries and
the Git bundle were verified after USB re-enumeration. The first installation
rolled back because the caller's umask made the staged PhxAccel unreadable.
Repeating the unchanged installation with the normal 022 mask succeeded.

The single requested accelerated boot began at 03:19:54 CET (`874DDE62`).
The guard accepted the previous boot's shutdown and reported `daily ready`.
Daily mode was disabled for subsequent boots. Both queues were adopted, the
copy used BAR, PM was 250 ms, CG state was 1, and async, SSE, vsync and
surface GPU were enabled. The standalone copy self-test passed before panel
setup. After enabling GPU panel copies, a 12-second plain moving window took
the GPU count from 676 to 1,325 (+649), with CPU copies at 2,288 throughout.
Those CPU copies accumulated before the switch. The boot ID and WindowServer
PID 203 stayed the same.

Local history comparison against `origin/main` at `8aba872`: the CPU alias
display path was already present upstream (`98e9c7b`). On this branch,
`6178400` (build 39) changed BO free to hold pages while immediately
removing mappings. The B-49 tests and `1af6eba` identify and correct that
ordering defect. E10 still reset on b63 with no retained VM fault, and the
November 25 trial on `93DC2ED8` failed around 18 minutes with the GPU caught
up and a CPU in the panel copy. These records do not identify a first bad
commit for the hard reset. The new path changes who writes each eligible
panel frame, allowing the CPU-copy hypothesis to be tested independently.

Boot receipts, the install and rollback logs, raw panel samples, and window
counter readings are in `~/rx16-build/out/phx-install-67eaa72-20261126/`.

**Stability outcome: kernel panic at 450.804 s uptime (7 min 31 s).** The
last panel sample was at 03:27:23.599 CET. Across 162 enabled samples spanning
332.86 s the GPU count rose from 57 to 7,159 and the CPU count stayed at
2,288. Both GPU copy counters agreed in the last sample. No refusal, copy
failure, VM fault, DMA safety stop, TLB timeout, kernel text hit or late-write
hit was sampled. WindowServer remained PID 203. Driver BO usage ranged from
approximately 252 to 264 MiB in this interval. The system recorder still saw
zero fault and late-write counts at 03:27:24.190, with 443,422 released pages
checked. No video workload was part of this trial.

The panic report says “Write fault on compressor map” in `kernel_task` during
scheduler maintenance at `_compute_averages+0x26a`. It records shutdown as
not begun, with 0% of the compressor limits used and swap space OK. The
November 25 invalid-opcode panic hit the same function at +0x2b in the same
kernel UUID. The installed boot collection's embedded kernel UUID matches the
panic. At +0x26a its instruction writes to a fixed RIP-relative destination.
Using the reported kernel collection slide gives expected page
`0xffffff800bbf6000`; the reported fault page was `0xffffff8053bf6000`.
The report has no instruction bytes from the faulting instant. This is a
concrete discrepancy to investigate; which component caused it is unresolved.

The retained flight's last submission was 48,222 with 48,220 observed complete.
The last 25 submissions had a maximum gap of 3. The last active PhxAccel slot
was phase 0x201 (surface producer wait), in a different thread from the one
that panicked. No VM fault or kill appears in the retained event rings. The
FCH flags were 0x00080800 with CF9=6, and no machine-check bank was valid.
The sampler was interrupted. Recovery boot `BE604AA4` began at 03:27:52
CET and passed the firmware-framebuffer and disarming checks with state 64.
The full previous-flight buffer and SHA-256, panic excerpt and digest,
matching-kernel analysis, and trial telemetry are in the package's
`trial-loss-BE604AA4/` directory.

The panel-copy acceptance check passed. Moving the observed panel copies
onto the GPU was insufficient to prevent a system panic. The next diagnostic
question is whether the scheduler code page or its translation changed before
the fault. Two panics in that routine and zero sampled integrity hits leave
this open. The single authorized trial is closed.

### Native client completion notifications (2026-11-26)

The RX16 branch inherited one pending user-fence slot per client from
`d9e7f22` (October 20). On the unmodified `ea9c63a` source, two valid
submissions requested writes to different offsets in the same buffer.
After the first job retired, a wait for it returned success while its
destination still held zero. The regression fails at that assertion.
The same test passes on the working tree. [Upstream fix](https://github.com/luuumi-dev/nullarc/commit/7017335da92656bf2135cdb601a5520e3493e7fe)

The RX16 implementation holds each original descriptor until publication
or client close. Each client can hold 128 pending notifications. A full
queue returns `kIOReturnBusy` before dispatching another job that needs
a notification. The tests cover handle reuse, partial retirement, queue
wraparound, close and quarantine, and publication before the late-write
guard can take the buffer. The recorder reads the five new
`phx_user_fences_*` counters. In particular, `queued` counts accepted
requests and `overlap` counts those accepted while an older notification
was still pending after checking retirement.

All 22 PhxBringup test files passed, including 675 DMA lifetime scenarios.
The isolated baseline and candidate kext builds produced the same seven
warnings. Build 63 was kept and the candidate was only built locally.
The 03:27 panic capture predates the counters and cannot establish whether
this path was active. B-74 tracks the notification defect separately from
the open cause of B-47/B-54.

### Scheduler panics and GPU page validation (2026-11-26)

**Archived evidence.** Both panic reports name the 25G342 kernel UUID. Their
code locations land in the same 4 KiB page, at offset `0xa0000` within
kernel text, after independently applying the slide for each boot. On
November 25 the saved instruction pointer is two bytes into the four-byte
instruction at `_compute_averages+0x29` in the boot collection. On November
26 the trap backtrace points to the store at `+0x26a`. Its expected virtual
destination page and the one in the panic differ by `0x48000000`. The linked
store in the Boot KC has a different displacement from the standalone kernel
despite their matching kernel UUID. Both comparisons above use the Boot KC.
Neither report contains the executing bytes. Eight readable archived flight
buffers, including both panic captures, predate the scheduler observation.
The GPU-off buffer examined from November 25 had no valid flight header.

Apple's public x86 trap handler takes the page-fault address from saved CR2.
The VM code panics on a kernel write fault in the compressor range, and the
scheduler function does write the load averages. A change to the destination's
physical backing by itself would leave the instruction's computed virtual
address unchanged. The open questions include the instruction bytes, control
flow and captured trap state. The public source tag is a reference from the
same kernel family. The installed binary establishes the instruction layout.
[x86 trap handler](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/i386/trap.c#L696)
[VM fault check](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/vm/vm_fault.c#L4994)
[Scheduler](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/kern/sched_average.c#L286)

**Comparable drivers.** The TongFang 7840HS/780M project identifies its
driver as a build from the 760M fork of nullarc. That fork's `5cc233b`
reports a fix for startup spin in the wait loop. RX16 already uses adaptive
waits, and the fork's general `vmMap` still ignores the segment length.
NootRX's maintainers identify different hardware abstraction requirements
for RDNA3. None of these reports establishes a fix for the two RX16 panics.
[TongFang](https://github.com/kevin8717/TongFang-7840HS-Hackintosh)
[760M fork source](https://github.com/nerux-real/nullarc-760M/blob/5cc233be9b162219bd100ece0c2d28f73888fb43/src/phxbringup/PhxBringup.cpp)
[NootRX 780M discussion](https://github.com/ChefKissInc/NootRX/issues/86)

Linux amdgpu builds GART entries from DMA addresses. Nullarc upstream also
calls for using the held surface's device-visible addresses and retaining
the display mapping through completion. The local `vmMap` currently uses
CPU physical segments. B-75 checks that each segment supplies a complete,
aligned, representable page. Device-to-CPU address equivalence remains a
separate question. E25 already recorded corruption with the IOMMU disabled.
[Linux GART implementation](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/amdgpu_gart.c)
[Upstream display analysis](https://github.com/luuumi-dev/nullarc/commit/3497d87b229e4839d8d2a03ebe9127f2a30f332b)
[Apple DMA interface](https://developer.apple.com/documentation/kernel/iodmacommand)

**Working-tree results.** B-75 rejects a bad segment before creating its leaf
entry and uses the existing rollback and TLB policy for any earlier entries.
The GEM regression covers short, empty, misaligned and unrepresentable
segments on the second page, then retries the same VA with a valid descriptor.
The scheduler observer uses the existing nominal 500 ms tick and committed
flight ring on 25G342. Event 24 records changes to the boot copy of the fixed
page, the two instruction windows, and its software physical-page mapping.
It also records whether the boot windows matched the reference KC, flags
seen since initialization, the first observed change and the last fully clean
sample. A missing or unstable mapping makes the byte sample indeterminate.
The observer publishes no physical addresses. A clean sample describes one
CPU-side observation. Transient changes between samples and instructions
fetched by another core remain outside its coverage.

All 22 PhxBringup test files passed, including 679 DMA lifetime scenarios.
Both added regressions failed at their intended assertions on the previous
working-tree source. Control and candidate produced the same seven compiler
warnings. The local build-63 candidate has UUID
`1B3C5800-257B-3A90-B8E6-D9E1CB74E2E8`. The read-only check of boot
`80B25ECF` found GPU state 64, the existing text guard active and the
candidate counters absent. The boot history records shutdown at 03:33 and
the next boot at 11:57. No new hardware trial was run.

**Decision order**

1. **Completed offline.** Reconcile both reports with the linked kernel,
   run the mapping and observer regressions, build the candidate and resolve
   its two mapping-lookup symbols against the installed boot collection.
   The evidence package is `~/rx16-build/out/rx16-scheduler-audit-20261126/`.
2. **Before a hardware comparison**, verify that the chosen candidate and
   recorder are active on a firmware-framebuffer boot. Check that the named
   `debug.phx_ktext_sched_clean_ns` reading advances across intervals. This
   requires the boot reference, page contents and software mapping to match.
   At the next normal boot, compare those times with committed flight events.
   The November 26 accelerated trial remains closed.
3. **If another incident is captured**, compare the newest sample time with
   the trap uptime and retained heartbeat. A site or mapping change gives
   an interval to correlate with buffer maps and display copies. A clean
   last sample with a gap leaves the cause open. A rejected GPU segment
   identifies a real caller for B-75 without attributing the panic to it.
4. **Choose the next repair from that evidence.** For a rejected segment,
   audit the supplying descriptor and its device DMA mapping. For a code-page
   anomaly on a GPU-off boot, prioritize platform memory and CPU-side
   integrity. If the anomaly appears with acceleration, correlate the affected
   page with the lifetime of GPU-writable buffers. A subsequent comparison
   needs the same workload, a matched baseline and repeated observation
   before assigning a stability improvement.

**Firmware validation preparation.** On boot `80B25ECF` the existing signed
driver `FF517B66` and PhxAccel `B19F054D` passed their firmware-framebuffer
and disarming checks. GPU state was 64 and the VM-fault, DMA-unsafe, hang-kill
and TLB-timeout counters were zero. The observer timestamp was unavailable on
this build. The package at `~/rx16-build/out/rx16-scheduler-gpuoff-20261126/`
contains the signed candidate `1B3C5800`, the previous signed driver and
recorder, and a boot-specific observation script. Signing preserved the UUID
and all eight file-backed Mach-O sections. Fifteen install/rollback tests and
four observation tests passed. The observer declined the preparation boot.
The on-device acceptance measurement is pending.

**Candidate installation.** On boot `80B25ECF` the approved firmware-only
installation passed the read-only ESP preflight, staged signature and file
checks, and installed the candidate and recorder. The installer preserved
the prior signed driver and checked the boot configuration hash. The
independent copy of the installed predecessor matched the expected files,
the new recorder matched its package hash and ownership, and the ESP was
unmounted. The loaded driver on this boot was still `FF517B66`. The new
driver's observation belongs to the subsequent boot.

### Firmware observation on 25G342 (2026-11-26)

The requested restart was recorded at 16:08 CET. Boot `4905429C` began at
16:08:44 and its postboot receipt passed at 16:08:54. The last panic report
predated this restart. PhxBringup `1B3C5800` (build 63) and PhxAccel
`B19F054D` loaded. IONDRVFramebuffer drove the display, GPU state was 64,
and the GPU startup switches were off.

The first reader used a process-relative Python 3.9 monotonic clock. It placed
its seven reads near zero while the kernel timestamp exceeded 602 seconds,
so it selected zero recorder rows. The package preserves that inconclusive
result. A separate reader used the recorder's Mach absolute clock and timebase
conversion. Its four validation tests passed, and a fresh Python process
returned a timestamp inside the parent recorder clock's before/after bounds.

At 16:21 CET the corrected reader and recorder PID 333 each captured seven
samples. Both saw the last clean scheduler-page timestamp advance by 6.518 s.
Six timestamps matched exactly between the two sources. The oldest clean
reading was 0.437 s old in the direct reads and 0.472 s old in the recorder.
The kernel text guard stayed active. Text hits, GPUVM faults, unsafe DMA
events, hang kills, TLB timeouts and rejected physical segments stayed at
zero. These observations validate the page monitor in firmware mode. The
accelerated scheduler panic remains open. Both observations are in
`~/rx16-build/out/rx16-scheduler-gpuoff-20261126/`.

At the next ordinary boot, compare committed bringup event 24 from this boot
with recorder rows in the **same uptime interval**. The finite ring may have
already overwritten the 16:21 window. Use the last overlapping recorder rows
and report any gap or invalid flight header explicitly.

**Upstream review, November 26.** PR #18 addresses buffer lifetime. RX16
already defers page and mapping retirement. E10 reset with that fix installed.
PR #32 emits a cache acquire before every compute submission. RX16 emits the
same acquire when the first indirect buffer requests it, on either queue.
The RX16 panel-copy call explicitly selects the graphics queue and requests
the acquire on every submission. PR #32 would leave that call unchanged.
The upstream author reports incorrect results on reuse of a compute command
buffer. An incorrect compute result with that flag clear would make #32
worth testing independently. The archived RX16 scheduler panics contain
no such observation. [PR #18](https://github.com/luuumi-dev/nullarc/pull/18)
[PR #32](https://github.com/luuumi-dev/nullarc/pull/32)

PR #43 restores Metal files lost in an OS update, a failure previously
recorded in B-52. The November 26 accelerated boot had already submitted
and completed GPU panel copies. PR #45 gates the Firebat fan-controller
writes. The RX16 branch's PhxAccel source lacks that fan worker and register
write. PR #14 reports a measured RX16 idle-power improvement. These three
PRs address distinct observed symptoms. [PR #43](https://github.com/luuumi-dev/nullarc/pull/43)
[PR #45](https://github.com/luuumi-dev/nullarc/pull/45)
[PR #14](https://github.com/luuumi-dev/nullarc/pull/14)

### Timing of the two scheduler panics (2026-11-26)

The archived panic reports and flight snapshots matched the hashes in the
earlier audit. The intervals below use the uptime printed in each panic
report as their endpoint. Trap-entry time is unavailable.

| Report | Last committed driver event | Gap to report uptime | Gap from driver heartbeat |
| --- | --- | ---: | ---: |
| November 25 | PhxAccel recorded a panel-copy source (`iop_src`) | 256 ms | 617 ms |
| November 26 | PhxBringup recorded a queue submission (`submit`) | 296 ms | 764 ms |

Both drivers still produced events within the final second covered by their
respective reports. On November 26 the system recorder sampled zero general
text hits 694 ms before the report uptime. Neither driver build measured
the scheduler page in that interval. The last event identifies what the
driver recorded. It cannot identify the writer of a corrupted page or
establish that the submitted work completed.

On firmware boot `4905429C`, the recorder captured 1,129 samples from
16:08:52 to 16:28:34 CET. The clean timestamp advanced on every sample.
Its maximum age was 504 ms and the largest interval between recorder rows
was 1.248 s. All 1,129 text-hit and GPUVM-fault readings were zero. One
startup row lacked GPU state and several safety counters. Each of the
remaining 1,128 rows showed GPU state 64 and zero safety counters.

The previous firmware boot (`80B25ECF`, older driver) left a valid v2
snapshot across the planned restart. Its last 4,096 bringup events overlap
969 recorder samples. Matching by Mach uptime revealed that the recorder's
wall time ran 1.591–1.610 s ahead of the flight header's estimate in that
window. The discrepancy exceeds both subsecond event gaps above. Use
boot identity and Mach uptime for the next event-24 comparison.
The evidence is in
`~/rx16-build/out/rx16-scheduler-gpuoff-20261126/retention-and-panic-timing.json`.

### Reset during accelerated startup on 25G342 (2026-11-26)

The guard accepted one request at the planned 18:12 shutdown of firmware
boot `4905429C`. On trial boot `B311FDA2`, PhxAMDFB took the panel, both
compute and graphics queues were adopted, and phxboot selected BAR, PM 250,
async, SSE, vsync and surface GPU. It released the accelerated display at
18:13:46 CET. The system recorder saw GPU state 67 in 48 samples spanning
49.19 s. WindowServer was PID 203 at 18:13:57 and 18:14:28. Its last sampled
panel count reached 900. At 18:14:55 boot `F353AE02` started on the firmware
framebuffer. The guard recorded no shutdown for the trial. The recovery
boot passed its checks and subsequent accelerated boots were disarmed.

The interruption occurred during phxboot's 90-second startup observation,
before its completion marker, the manual display-copy self-test, the switch
to GPU panel copies, or the moving-window workload. The 15-minute panel-copy
comparison therefore has no result. The reset register reported
`fch_s5=0x00800800 cpu-shutdown`; no machine-check bank was valid. No new
kernel panic or WindowServer diagnostic report was found at recovery.

The recovery receipt's SHA-256 matched the retained 1 MiB trial snapshot.
All 88 committed scheduler-page events from uptime 30.204 to 73.881 s
had clear current and cumulative flags. Both boot instruction windows
matched. All 41 overlapping system-recorder samples matched exact clean
timestamps from the ring. The final GPU progress sample at 73.884899 s had
3,960 submissions and graphics fence 3,960 complete. The latest clean
page check preceded it by 4.055 ms. The hardware reset time is unknown.
No VM fault or kill occurred in the retained ring. All 48 accelerated
telemetry rows recorded zero VM faults, unsafe DMA, hang kills, TLB
timeouts, rejected physical segments and kernel text hits. Empty active
slots have limited diagnostic value because both writers recorded slot
claim drops. BO usage peaked at 319.1 MiB during the captured boot.

The last system sample counted 3,867 user fences queued and 3,867
published, including 1,191 overlapping requests and zero discarded fences.
This verifies use of the B-74 path on hardware. The counters cannot verify
the value at each destination. The earlier firmware boot also yielded a
valid snapshot. All 646 overlapping recorder rows matched clean timestamps
among 1,366 committed page observations.

The permanent recorder on the trial lacked separate CPU and GPU panel-copy
counters. Its total frame count cannot reconstruct that split. The local
recorder now includes the copy-mode switch, CPU and GPU counts, refusals,
the display-copy self-test and state, completed copies and failures, and the
async and surface-GPU flags from its first sample. The new regression
failed on all ten missing keys and passed after the change. All eight
recorder tests and eight flight-decoder tests passed. The recovery boot
continues to run the previously installed recorder.

The two matched snapshots, telemetry, reset source and disarming receipt
are in `~/rx16-build/out/rx16-scheduler-accelerated-20261126/`. This
incident narrows the conditions needed to reproduce a reset to the
accelerated startup path, before the optional GPU panel-copy test. The
component that initiated the reset remains unknown.

### Panel source and producer waits (2026-11-26)

A SHA-256 check against the archived receipts preceded decoding. Five
captures contained 9,112 committed panel-source observations. B53 steps,
B54 daily, trial 2, and the 03:27 loss retained 2,048, 2,048, 2,047 and
2,048 cached-source events respectively. B311FDA2 retained five new and
916 cached-source events. The busy-eviction counter was zero throughout
these records. Four earlier valid captures had no committed source events.
Those four provide no coverage for this comparison.

The system recorder also captured the producer wait in GPU state 67. On
B311FDA2 its per-boot maximum rose from zero to 53,807 µs across 48
samples. On 874DDE62 it rose from zero to 61,805 µs across 414 samples.
These values establish that the waits actually ran. They do not identify
which surface waited or whether that surface was marked again before the
copy. The selected telemetry rows and hashes of the source flights are in
`~/rx16-build/out/rx16-panel-source-audit-20261126/source-and-wait.json`.

Commit `9479f69` added the initial producer-ready check. Commit
`f5613c6` rechecked the WindowServer generation when granting the panel
writer. A second command buffer from the same WindowServer can mark the
same IOSurface pending between those checks without changing generation.
The host regression exercised that ordering with the previous grant and
accepted the pending source. The working-tree candidate checks generation,
pending source ID and lost tracking together under the marks lock. It
skips the frame before the optional benchmark, CPU copy or GPU copy.
The checks add no producer wait under the panel writer lock. A mark that
arrives after the grant remains outside this check.

The same-source regression and the overflow case pass, as do all seven
PhxAccel test files and the eight recorder tests. The baseline and candidate
kexts both built with zero warnings and passed signature verification.
The recorder candidate includes `nvaccel_iop_producer_skip`, producer
mark and overflow counts, and the initial-wait and drain skip counts.
The new counter counts grant refusals, including a loss of tracking.
Neither candidate was installed. Recovery boot F353AE02 remained in state
64. B-76 has an offline reproducer. The hardware reset in B-47 is open.

### Unconfirmed Metal writes and panel copy timing (2026-11-26)

The E9 sampler recorded 15,939 panel frames at 20:36:20. At 20:36:25 it
recorded 15,986 frames, one VM fault and one hang kill. At 20:36:30 the
counts reached three faults and two kills. Frames stayed at 15,986
through the final 20:36:56 sample. WindowServer's fence wait expired at
20:36:45. Fixing how the plugin handles that timeout cannot explain E9's
initial fault. On B311FDA2 the final graphics fence was already at 3,960
of 3,960 issued. Neither archive recorded individual producer marks.

The Metal plugin imported in `2ed72d4` released a command buffer's
remaining surface marks even after an uncertain submission result.
Its error path could quarantine the part and still tell the panel the
same IOSurface was ready. Cleanup also skipped an uncertain submit-ahead
failure if the part had no fence handle. The candidate stops new
submit-ahead work on that command buffer before it examines the outstanding
parts. It transfers the affected surfaces' counted holds to quarantine
before ordinary completion releases the other surfaces. Another command
buffer finishing on the same surface cannot clear the retained mark.
That mark lasts for the disabled backend's process lifetime. The existing
kernel drain handles a successor WindowServer. The plugin continues
reporting submission failure to the caller.

For normal frames the PhxAccel candidate records the first pending mark
for the granted IOSurface before the panel writer releases its lock.
`nvaccel_iop_producer_skip` counts refusals at the grant. The new
`nvaccel_iop_producer_overlap` counts affected copy attempts after a
grant. Committed PhxAccel flight event 7 identifies the surface and
WindowServer PID. It records a producer's intent. It cannot establish
that GPU stores reached the pixels during the transfer. Both a completed
copy and an uncertain GPU return close the observation. Mark delivery and
GPU scheduling continue without waiting for the panel writer.

Offline validation exercised overlapping ownership, split submissions
with the same surface, uncertain fence and submit-ahead results, ordinary
rejection, and successful retirement. The old code failed when another
holder released the uncertain surface. The recorder and decoder distinguish
a missing counter or uncommitted event from an observed overlap. The
review binaries, checksums and test results are in
`~/rx16-build/out/rx16-panel-fence-candidate-20261126/verification.json`.
The native plugin build emitted 336 warnings on both baseline and candidate.
PhxAccel built with zero warnings and its signature verified. The candidate
is staged for review. B-47 remains open.

### Panel fence candidate stopped before GPU initialization (2026-11-27)

The first installer rolled back after `watch-now` removed the readiness file
of a guard already running on F353AE02. Launchd left that process running.
It had already written its file and did not write it again. The corrected
installation restored the bundle permissions from the original signed
bundles. The installed PhxAccel and the auxiliary kernel collection both
contained FE9E660A. The B9AF4206 Metal executable was readable by a
regular user and its bundle passed signature verification.

D8B290A6 booted at 10:45:40 CET on 25G342 after a recorded normal shutdown.
PhxBringup 1B3C5800 and PhxAccel FE9E660A were loaded, IONDRVFramebuffer
owned the panel, GPU state was 64 and the kernel code check was on. The
firmware guard reported ready at 10:48:49. Its shutdown record showed a
healthy session, an explicit request and a confirmed arming.

On 7A8813F8 at 10:49:44 phxboot accepted that request. It then found
`/var/db/phxboot.pending` and logged “previous attempt did not finish”.
The intervening firmware branch returns before the pending-marker check.
The install and arming preflights had checked the next-boot tokens but
had missed this independent marker. Its contents did not identify the
boot that created it. Phxboot consumed it, blocked automatic re-arming
and kept the firmware framebuffer. GPU state stayed at 64, with zero
kernel integrity hits, VM faults, DMA unsafe events, hang kills, TLB
timeouts and late hits at inspection. No graphics queue adoption, Metal
desktop or animated-window measurement was observed. The previous-flight
SHA-256 matched the postboot receipt and the header matched the preceding
firmware session. There is no accelerated runtime from this attempt to
compare with B311FDA2.

Evidence is in `~/rx16-build/out/rx16-panel-fence-trial-20261126/`,
including the corrected install receipt, the intermediate firmware check
and `startup-7A8813F8-A348-4D0B-A4E0-41B24FED4148/startup.json`.

The operator preflight now checks the pending marker before touching the
guard. The request button reports it before writing a request, and the
guard checks it again at shutdown. A second `watch-now` preserves an
existing ready file. It checks the service state, boot, mode and guard
journal before accepting an existing receipt. The old source reproduced
the lost receipt and accepted a pending startup at both preflight and
shutdown. The five affected and adjacent test suites passed 136 tests.
These changes are in the working tree. The boot scripts installed for the
trial are still the versions recorded by its installation receipt.

At 11:09 CET the same WindowServer PID 203 was still running on the
firmware panel. The kill switch was present, daily and one-shot request
files were absent, and NVRAM reported the graphics boot variable absent.
The final `trial-result.json` records zero seconds of accelerated workload.
B-47 remains open.

### Accelerated startup interrupted before the window test (2026-11-27)

The guard accepted one request at the ordinary shutdown of firmware boot
`1F83DABB`. On macOS 25G342, boot `66F3B3D1` reached daily ready, attached
PhxAMDFB to the panel, adopted the compute and graphics queues, and released
the display at 12:44:18 CET. At 12:44:52 the disable operation had succeeded.
Its targeted file query found WindowServer PID 203 mapping the candidate
Metal executable as text, device `0x1000009`, inode 3417201. Two independent
process samples also identified PID 203. After recovery the executable
matched the installation SHA-256, UUID B9AF4206, path and inode. The recovery
device number was `0x100000b`. A same-boot stat and a post-M2 PID check
were unavailable. The trial's unified log independently recorded 445
messages from sender UUID B9AF4206 in PID 203. At 12:44:19.748 that
image reported the AMD Radeon 780M (RADV PHOENIX) active in WindowServer.

| Startup evidence | Observation |
| --- | --- |
| GPU-active interval | 60 system-recorder samples spanned 61.28 s of Mach uptime in state 67. The complete BAR, PM 250, CG 1, async, SSE, vsync and surface-GPU profile covered 57 samples across 58.16 s. |
| Panel and timing | CPU panel copies reached 985. GPU panel copies and refusals stayed at zero. Across the complete profile, all-head panel transactions averaged 16.94/s. Synthetic VBL averaged 60.01 Hz with mean timer lateness of 85.26 µs. This was ordinary startup with variable screen activity. |
| GPU memory and fences | BO usage peaked at 201.45 MiB and ended at 178.56 MiB. The last sample recorded 4,110 user fences queued, 4,110 published and zero discarded. |
| Safety and surface ownership | Each accelerated sample reported kernel text checking enabled. VM faults, unsafe DMA, hang kills, TLB timeouts, text hits and producer grant skips and overlaps stayed at zero. The retained PhxAccel ring covered all 1,007 reserved events, including 1,006 source selections and no overlap event. |
| Planned workload and power | The M2 completion line and moving-window samples were absent. Verified workload duration was 0 s. The permanent startup recorder lacked the SMU update counter, so fresh package-power coverage was 0 s. |

The last regular telemetry row was at 12:45:17.190 CET. The independently
matched flight snapshot continued for another 0.87 s of Mach uptime past
that row. At uptime 84.382 s the periodic GPU progress counter showed
4,148 jobs issued and graphics fence 4,148 complete. At 84.856 s the
last submit issued fence 4,206 and observed 4,205 complete. The last
sequence-consistent panel source selection followed 81 µs later.
Completion of 4,206 is unknown. There was no active slot in the snapshot.
Both writers reported nested slot drops.

In this trial, B311FDA2 and 874DDE62, every retained submit was on the
graphics queue. Together the snapshots contained 11,571 submits. Each
range was contiguous and each recorded a maximum observed fence lag of
three in the final three seconds of submissions. Both startup losses
included submissions from two context handles. These observations narrow
the queue investigation to graphics for the captured intervals.

The trial's kernel log identified the panel destination as BAR 0 at
offset zero, 9,216,000 bytes. The logged BGRA IOSurfaces used 7,680 bytes
per row for 1,920 × 1,200 pixels. For that geometry the driver's last
row ends exactly at the end of the mapped range. Thirteen offline
scanout-range cases passed. This checks the byte bounds for the observed
geometry. Device address translation and page ownership are separate
questions.

The oldest retained bringup slot (sequence 681) had a matching commit
number but a timestamp of 84.883 s. Its successor was stamped at 33.362 s.
We excluded that slot from final-event ordering. The remaining 102
scheduler-page observations had clear current and cumulative flags. The
latest of these preceded the last panel source selection by 475 ms.

Recovery boot `09AF295C` began at 12:45:39 and passed the firmware
startup checks. The retained 1 MiB snapshot matched the recovery receipt
(SHA-256 `c21a2f1b…`) and the trial recorder's Mach and wall clocks.
The reset register returned `fch_s5=0x00080800 cf9=6` with no valid
machine-check bank. The guard journal and system shutdown history contained
no shutdown entry for the trial. The persisted system log for the queried
processes ended at 12:44:51, before the final telemetry. At inspection,
the public diagnostic directories held no new matching panic or
WindowServer report. The source of the reset is unknown.

This run establishes that the new surface-ownership checks, CPU panel
copies and a mapped candidate Metal driver can coexist with another
startup loss. The optional GPU panel copy and the planned moving window
were never needed to reach that failure. The next investigation can use
the startup path shared with B311FDA2, including GPU submissions and
the panel's CPU source and destination mappings. The normal-use, video,
power and sleep/wake comparisons remain outstanding.

Raw and derived evidence is in
`~/rx16-build/out/rx16-panel-desktop-20261127/trial-loss-09AF295C/`.
The package's `measurement-performance.json` records the empty workload
sample set. The previous 49.19 s on B311FDA2 also measured startup only.
The working-tree system recorder now collects head-0 presents, SMU
running state and the SMU update count from startup. The three missing
fields failed the recorder regression before the change. All eight
recorder tests and nine flight-decoder tests passed afterward. The
recovery boot continues to use the installed recorder.

### AMD IOSurface image binding on the interrupted startup (B-78)

On boot `66F3B3D1`, WindowServer PID 203 logged eight direct image imports for
seven distinct 1920×1200 surfaces with a 7,680-byte pitch (IDs 1–6 and 13).
The messages came from Metal image `B9AF4206` on the Radeon 780M.
The same process selected GPU buffer transfers for surfaces 68, 69 and 22,
and the CPU path for both logged planes of surface 17. The time-ordered
records are in `rx16-panel-desktop-20261127/host-import-review/surface-routes.json`.

Commit `554b2ae` introduced the direct IOSurface path on 21 October.
It imported populated host pages, bound that allocation to an image created
without the external handle type, and treated the pixels as synchronized.
Vulkan requires that handle type on the image at creation. Declaring it
also requires the image to start in the undefined layout. The previous
preinitialized layout cannot preserve existing IOSurface pixels under that
contract. [Vulkan image memory binding](https://docs.vulkan.org/refpages/latest/refpages/source/vkBindImageMemory.html#VUID-vkBindImageMemory-memory-02989)
and [image creation](https://docs.vulkan.org/refpages/latest/refpages/source/VkImageCreateInfo.html#VUID-VkImageCreateInfo-pNext-01443).

The candidate keeps those pages in an external transfer buffer and renders
into a private image. The existing surface synchronization copies pixels in
on first use or a seed change and publishes writes back. WindowServer's
display submission waits for worker completion when it writes a private
surface. A transfer whose fence cannot be confirmed retains its texture and
backing for the process lifetime. A WindowServer write retains a pending
surface mark when kernel marks are available. An unsupported external buffer
uses the CPU staging path.

The old factory failed the 1920×1200 regression. The new factory passed all
five cases. A native test exercised the production synchronization methods
on real 1920×1200 and padded 44×30 IOSurfaces using an in-memory queue.
It verified the initial pixels, row padding, seed changes, duplicate upload
suppression, fallback and the lost-fence outcome. Sixteen combinations checked
the WindowServer wait decision and error result. The bounds suite passed
712,882 cases. The x86_64 plugin built with the same warning count as its
local baseline (336). The before/after builds, test results and installed
identity are in `host-import-review/`.

The API defect is established. Its contribution to B-47 remains unknown.
E19 and E20 each completed a 31-minute workload with opposite host-import
settings. Neither the October commit date nor the API violation dates the
onset of the more frequent resets. Boot `66F3B3D1` ended before M2 completed
and before the planned moving window started. Its zero workload samples
leave head-0 presents/s, synthetic VBL, timer lateness and updated-SMU
power coverage unmeasured for that workload.

The current package has consumed its single accelerated request. A separate
hardware comparison would keep the kexts and display profile fixed, change
the Metal candidate, and verify its loaded UUID, M2 completion and surface
route first. The moving-window stage should measure frame pacing, BO growth
and package power from fresh SMU updates. The private image requires additional
backing and can add full-surface transfers. Video/input, sleep/wake and
longer daily use are later stages.

Two x86_64 SwiftShader libraries with different file hashes subsequently
executed the candidate's transfer routine on a Vulkan 1.3 CPU device.
Both report that `VK_EXT_external_memory_host` is unavailable. The complete
plugin also requires 64-bit shader addresses and declined initialization on
both drivers. The standalone fixture used the unchanged transfer routine,
a Vulkan-allocated coherent buffer, a private image and real queue fences.
Each driver completed 18 transfers and verified 28,346,400 bytes including
row padding and guards. The cases covered 1920×1200, 44×30 and 1876×30.
Unaligned or out-of-range requests issued zero submissions. These measurements
cover copy commands and layouts. AMD host import and display timing still
require hardware.

The staged bundle `CB03EF47` passed deep, strict signature verification and
loaded in a user process. Its only changed bundle file is the Metal executable.
The eight companion files and the linked libraries match the installation.
All 32 file-backed Mach-O sections of the local before-build match the
corresponding sections of installed `B9AF4206`. The companion readiness check
matches the WindowServer PID and a positive panel-frame count from the same
completed M2 section, then compares the mapped file's device and inode against
the candidate on that boot. Seven archived completed M2 sections passed the
parser and the interrupted trial was rejected. Receipts are in
`host-import-review/software-vulkan-verification.json` and
`host-import-review/staged-metal/receipt.json`.

### 28 November follow-up on the interrupted panel trial

The accelerated request from `1F83DABB` was consumed on `66F3B3D1`.
The guard reached daily ready in that boot. Its last matching PhxBoot
section ends after the release at 12:44:18 CET, before M2 completion.
The panel workload recorded zero seconds. The later sections, in order,
belong to firmware boots `09AF295C`, `071AE974` and `C168E1AC`.
The shutdown history records shutdowns at 17:05 and 17:08 CET on
27 November, on either side of the 17:06 firmware boot. The next boot
started on 28 November at 12:02:12 CET. These entries establish
distinct shutdowns and do not identify who requested them.

The postboot receipt at 12:02:21 CET matched `C168E1AC`. Its previous
flight area contained 1,048,576 zero bytes with SHA-256 `30e14955…`.
The preserved flight from the accelerated trial still hashes to
`c21a2f1b…`. The live system reported GPU state 64, kernel text checking
enabled, and zero VM faults, hang kills, unsafe DMA, TLB timeouts, late
hits and kernel text hits. The one-shot and daily markers were clear.
The installed Metal executable was `B9AF4206`; the loaded kexts were
`FE9E660A` and `1B3C5800`.

The package performance reader previously raised a file error when called
on this confirmed pre-workload interruption. It also counted the interval
between the launch baseline and the first visible window in a regression
fixture. The reader now reproduces the empty report from the interruption
record, requires a visible unlocked workload window at both ends of each
measured interval, and integrates package power only when each endpoint
has an observed SMU update. The fixture covers changes of boot, compositor,
polling period, missing window, stale counters and a truncated final sample.
Running the reader against this trial returned zero seconds of head-0, VBL
and fresh-power coverage. The startup-only VBL and timer values above remain
the only timing measurements for this boot. The machine-readable attribution
is in `rx16-panel-desktop-20261127/postboot-review-C168E1AC.json`.
