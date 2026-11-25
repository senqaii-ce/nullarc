#!/usr/bin/env python3
"""orch-120 (B-47): the display pipe hands BGRA IOSurface frames to PhxBringup's GPU copy and copies with the CPU only
when that is off, refused or failed, each counted (a trial of the GPU path needs nvaccel_iop_cpu_copies == 0).
Source checks on performTransaction and nvAccelGpuCopy; no kext, no GPU.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
NV = (ROOT / 'src/phxaccel/accel/nvrm-accel.cpp').read_text()


def func(sig):
    start = NV.rindex(sig)   # the definition, after any forward declaration
    end = NV.index('{', start) + 1
    depth = 1
    while depth:
        depth += (NV[end] == '{') - (NV[end] == '}')
        end += 1
    return NV[start:end]


def main():
    bad = []
    pt = func('IOReturn NVDisplayPipe::performTransaction(IOAccelDisplayPipeTransaction2 *txn)')
    gpu = pt.find('const int g = nvAccelGpuCopy(a, q, srcHold.r->md, w, h, pitch);')
    cpu = pt.find('flt.phase(phxflt::kIopCopy | 4); // copying pixels')
    if gpu < 0 or cpu < 0 or gpu > cpu:
        bad.append('the GPU copy is not tried before the CPU copy')
    if 'if (gIopGpu && !fromRes && !l10r && srcHold.r && srcHold.r->md) {' not in pt:
        bad.append('the GPU path is not limited to BGRA IOSurface frames with a held source')
    guard = pt[pt.index('if (gpuCopied) OSAddAtomic64(1, &gCntIopGpuCopies);'):cpu]
    if 'else {' not in guard or 'OSAddAtomic64(1, &gCntIopCpuCopies);' not in guard:
        bad.append('the CPU copy is not skipped after a GPU copy, or is not counted')
    sfence = pt.index('__asm__ __volatile__("sfence"')
    if pt.rfind('    }\n', cpu, sfence) < 0:
        bad.append('the CPU copy block does not close before the sfence')
    if pt.find('srcHold') < 0 or pt.index('NVIopSrcHold srcHold;') > gpu:
        bad.append('the source hold does not cover the GPU copy')
    g = func('static int nvAccelGpuCopy(')
    if 'gIopGpuSetup == 2' not in g or 'if (rr == kIOReturnNotReady) return kNvGpuNotDone;' not in g or 'gIopGpuSetup = 2;' not in g:
        bad.append('setup: refusal not final, or "not ready" not retried')
    if 'return rc == kIOReturnSuccess ? kNvGpuCopied : rc == kIOReturnTimeout ? kNvGpuUncertain : kNvGpuNotDone;' not in g:
        bad.append('the copy result is not three-way (copied / uncertain / nothing submitted)')
    # orch-121: off until enabled by hand after the self-test; unfinished producers skip; an uncertain copy locks
    if 'static int gIopGpu = 0;' not in NV:
        bad.append('the GPU copy is on by default')
    if 'if (!nvSurfWaitReady(s->getSurfaceID())) { OSAddAtomic64(1, &gCntIopNotReadySkip); return kIOReturnSuccess; }' not in pt:
        bad.append('a frame whose producer did not finish is still copied')
    lock = pt.find('if (!gIopWriters.begin()) { OSAddAtomic64(1, &gCntIopLockedSkip); return kIOReturnSuccess; }')
    if lock < 0 or lock > gpu:
        bad.append('a locked scan-out is not checked before any copy')
    unc = pt[gpu:cpu]
    if 'if (g == kNvGpuUncertain) {' not in unc or 'gIopWriters.end(true);' not in unc or 'return kIOReturnSuccess;' not in unc:
        bad.append('an uncertain GPU copy does not lock the scan-out and skip the CPU copy')
    call = func('static IOReturn nvAccelDcCall(')
    if 'return rr != kIOReturnSuccess ? rr : (IOReturn)r->status;' not in call:
        bad.append('the call result ignores the request status')
    for name in ('nvaccel_iop_gpu', 'nvaccel_iop_gpu_copies', 'nvaccel_iop_cpu_copies', 'nvaccel_iop_gpu_refused'):
        if NV.count('sysctl_register_oid(&sysctl__debug_%s)' % name) != 1:
            bad.append('%s not registered once' % name)
    for b in bad:
        print('source:', b)
    if not bad:
        print('PASS: GPU copy path ordering, counting and setup rules')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
