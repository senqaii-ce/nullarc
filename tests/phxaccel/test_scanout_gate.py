#!/usr/bin/env python3
"""orch-113: scan-out writers against PhxAMDFB::stop (no kext, no GPU).

The gate (src/phxaccel/accel/phx_scanout_gate.h) is compiled into a harness with real threads: writers enter, store into
a fake scan-out buffer and leave, while a stopper closes the gate, waits for the writers and then "releases" the
mapping. No writer may be inside, or store, after the release; no writer may enter once the stopper saw the gate idle;
a writer that never leaves keeps the mapping. The sources are checked to use the gate the same way: the framebuffer's
scan-out request counts writers that ask with NVRM_VRAM_SCANOUT_WRITE (refusing while stopping), NVRM_VRAM_FN_SCANOUT_DONE
lets them out, stop() closes the gate before waiting and releases both CPU views only when idle, and both copy paths
(performTransaction, nvAccelCopyToScanout) ask as writers and hold NVScanoutHold until they return.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
ACC = ROOT / 'src/phxaccel/accel'
FB = (ACC / 'phxfb.cpp').read_text()
NV = (ACC / 'nvrm-accel.cpp').read_text()


def func(text, signature):
    start = text.index(signature)
    end = text.index('{', start) + 1
    depth = 1
    while depth:
        depth += (text[end] == '{') - (text[end] == '}')
        end += 1
    return text[start:end]


def source_checks():
    bad = []
    stop = func(FB, 'void PhxAMDFB::stop(IOService *provider)')
    close, wait = stop.find('phxScanoutClose(&fScanoutGate)'), stop.find('phxScanoutIdle(&fScanoutGate); i++) IOSleep(1)')
    if close < 0 or wait < 0 or close > wait:
        bad.append('stop() does not close the gate before waiting for the writers')
    idle = stop.find('if (phxScanoutIdle(&fScanoutGate)) {')
    for m in ('OSSafeReleaseNULL(fAliasMap)', 'OSSafeReleaseNULL(fSurfMap)'):
        if stop.count(m) != 1 or idle < 0 or not (idle < stop.find(m) < stop.find('} else {', idle)):
            bad.append('stop() releases %s outside the idle branch' % m.split('(')[1].rstrip(')'))
    cpf = func(FB, 'IOReturn callPlatformFunction(const OSSymbol *fn, bool wait, void *p1, void *p2, void *p3, void *p4) override')
    scan = cpf[cpf.index('NVRM_VRAM_FN_SCANOUT)'):cpf.index('NVRM_VRAM_FN_SCANOUT_DONE')]
    enter, view = scan.find('phxScanoutEnter(&fScanoutGate)'), scan.find('getVirtualAddress()')
    if 'NVRM_VRAM_SCANOUT_WRITE' not in scan or enter < 0 or enter > view:
        bad.append('the scan-out request hands out the CPU view before counting the writer')
    if not re.search(r'if \(!fSurfMap \|\| fStopping\) \{ if \(writer\) phxScanoutLeave\(&fScanoutGate\); return', scan):
        bad.append('a refused scan-out request does not let its writer out')
    if 'NVRM_VRAM_FN_SCANOUT_DONE)) { phxScanoutLeave(&fScanoutGate)' not in cpf:
        bad.append('NVRM_VRAM_FN_SCANOUT_DONE does not let the writer out')
    hold = func(NV, 'struct NVScanoutHold {')
    if 'doneFramebufferScanout(fb)' not in hold:
        bad.append('NVScanoutHold does not end the writer')
    for name, sig in (('performTransaction', 'IOReturn NVDisplayPipe::performTransaction(IOAccelDisplayPipeTransaction2 *txn)'),
                      ('nvAccelCopyToScanout', 'static bool nvAccelCopyToScanout(IOAccelResource2 *res)')):
        body = func(NV, sig)
        ask = body.find('askFramebufferForScanout(&q')
        if body.find('q.flags = NVRM_VRAM_SCANOUT_WRITE') < 0 or not (0 <= body.find('NVScanoutHold scanHold;') < ask):
            bad.append('%s does not ask as a writer with its hold in scope' % name)
        if not re.search(r'if \(ret == kIOReturnSuccess\) \{ scanHold\.a = a; scanHold\.fb = [^;]+; scanHold\.held = true; \}', body[ask:]):
            bad.append('%s does not take the hold right after a successful request' % name)
        first_store = body.find('movnti') if name == 'performTransaction' else body.find('dp[x] = sp[x]')
        if first_store < ask:
            bad.append('%s stores before asking' % name)
    copy = func(NV, 'static bool nvAccelCopyToScanout(IOAccelResource2 *res)')
    if '(unsigned long long)h * pitch > vm->fBytes' not in copy:
        bad.append('nvAccelCopyToScanout reads its source without checking h * pitch against its bytes')
    return bad


HARNESS = r'''
#include "phx_scanout_gate.h"
#include <atomic>
#include <cassert>
#include <chrono>
#include <cstdio>
#include <thread>
#include <vector>
int main() {
    int rounds = 0, refusedTotal = 0, enteredTotal = 0, timeouts = 0;
    for (int it = 0; it < 300; it++) {
        PhxScanoutGate g;
        static std::atomic<unsigned> buffer[4096];   // the fake scan-out (writers may overlap, as concurrent copies do)
        std::atomic<bool> released{false}, idleSeen{false}, start{false};
        std::atomic<int> inside{0}, entered{0}, refused{0}, lateEnter{0};
        std::vector<std::thread> w;
        for (int t = 0; t < 6; t++) w.emplace_back([&, t] {
            while (!start) {}
            for (int k = 0; k < 400; k++) {
                if (!phxScanoutEnter(&g)) { refused++; break; }   // a refused copy returns; its next frame is refused too
                if (idleSeen) lateEnter++;          // entered after the stopper saw the gate idle
                inside++; entered++;
                for (int x = 0; x < 64; x++) { assert(!released); buffer[(t * 64 + x + k) & 4095].store(k, std::memory_order_relaxed); }
                assert(!released);
                inside--;
                phxScanoutLeave(&g);
            }
        });
        std::thread stopper([&] {
            while (!start) {}
            std::this_thread::sleep_for(std::chrono::microseconds(50 + (it * 37) % 400));
            phxScanoutClose(&g);
            // stop() waits 2 s; under TSan and a loaded machine a preempted writer can need longer, and a stop that gives
            // up keeps the mappings (safe), which would only skip this round's release check: wait up to 10 s here
            const auto t0 = std::chrono::steady_clock::now();
            while (!phxScanoutIdle(&g) && std::chrono::steady_clock::now() - t0 < std::chrono::seconds(10))
                std::this_thread::sleep_for(std::chrono::microseconds(200));
            if (!phxScanoutIdle(&g)) { timeouts++; return; }   // stop() keeps the mappings then
            idleSeen = true;
            assert(inside == 0);
            released = true;                       // the mapping goes
        });
        start = true;
        for (auto &t : w) t.join();
        stopper.join();
        assert(lateEnter == 0 && inside == 0 && phxScanoutIdle(&g));
        assert(!phxScanoutEnter(&g));             // closed for good
        refusedTotal += refused; enteredTotal += entered; rounds++;
    }
    {   // a writer that never leaves: stop never sees idle, the mapping is kept
        PhxScanoutGate g; assert(phxScanoutEnter(&g)); phxScanoutClose(&g);
        assert(!phxScanoutIdle(&g) && !phxScanoutEnter(&g)); phxScanoutLeave(&g); assert(phxScanoutIdle(&g));
    }
    printf("gate: %d rounds, %d writes entered, %d refused after close, %d stop timeouts; never inside after release\n",
           rounds, enteredTotal, refusedTotal, timeouts);
    return timeouts != 0;
}
'''


def main():
    bad = source_checks()
    for b in bad:
        print('source:', b)
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'gate.cpp', Path(d) / 'gate'
        c.write_text(HARNESS)
        subprocess.run(['clang++', '-std=c++17', '-O1', '-Wall', '-Wextra', '-Werror', '-pthread', '-fsanitize=thread',
                        '-I', str(ACC), str(c), '-o', str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout + r.stderr[-2000:], end='')
        return 1 if (r.returncode or bad) else 0


if __name__ == '__main__':
    sys.exit(main())
