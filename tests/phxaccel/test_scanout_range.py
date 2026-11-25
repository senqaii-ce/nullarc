#!/usr/bin/env python3
"""orch-119: where PhxAMDFB may map the scan-out (src/phxaccel/accel/phx_scanout_range.h).

With this machine's GPU BARs (VRAM aperture 0x440000000 / 256 MiB, doorbell 0x450000000 / 2 MiB, registers 0xFC700000 /
512 KiB): the console at the aperture's start is accepted; a surface running past the aperture's end, one in the doorbell
or register BAR, one outside every BAR (as the 0x820000000 seen on another machine), one whose end wraps 64 bits, an
empty one and no BARs at all are refused; the aperture is found by size whatever the BAR order. The driver is checked to
map a sub-range of that BAR and no free physical range. No kext, no GPU.
"""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
ACC = ROOT / 'src/phxaccel/accel'
FB = (ACC / 'phxfb.cpp').read_text()

HARNESS = r'''
#include "phx_scanout_range.h"
#include <cassert>
#include <cstdio>
int main() {
    const PhxBarRange bars[3] = {{0x440000000ull, 256ull << 20}, {0x450000000ull, 2ull << 20}, {0xFC700000ull, 512ull << 10}};
    const uint64_t frame = 7680ull * 1200;   // 1920x1200 BGRA
    unsigned i = 9; uint64_t off = 9; int n = 0;
    assert(phxScanoutInVram(0x440000000ull, frame, bars, 3, &i, &off) && i == 0 && off == 0); n++;
    assert(phxScanoutInVram(0x440000000ull + (256ull << 20) - frame, frame, bars, 3, &i, &off) && off == (256ull << 20) - frame); n++;
    assert(!phxScanoutInVram(0x440000000ull + (256ull << 20) - frame + 4096, frame, bars, 3, &i, &off)); n++;   // runs past the end
    assert(!phxScanoutInVram(0x440000000ull + (256ull << 20), 4096, bars, 3, &i, &off)); n++;               // starts at the end
    assert(!phxScanoutInVram(0x450000000ull, 4096, bars, 3, &i, &off)); n++;                                 // doorbell BAR
    assert(!phxScanoutInVram(0xFC700000ull, 4096, bars, 3, &i, &off)); n++;                                  // register BAR
    assert(!phxScanoutInVram(0x820000000ull, frame, bars, 3, &i, &off)); n++;                                // in no BAR
    assert(!phxScanoutInVram(0x43FFFF000ull, frame, bars, 3, &i, &off)); n++;                                // starts below
    assert(!phxScanoutInVram(0x440001000ull, ~0ull - 0x1000, bars, 3, &i, &off)); n++;                       // end wraps
    assert(!phxScanoutInVram(0x440000000ull, 0, bars, 3, &i, &off)); n++;                                    // empty
    assert(!phxScanoutInVram(0x440000000ull, frame, nullptr, 0, &i, &off) && !phxScanoutInVram(0x440000000ull, frame, bars, 0, &i, &off)); n++;
    const PhxBarRange shuffled[3] = {bars[2], bars[1], bars[0]};
    assert(phxScanoutInVram(0x440010000ull, frame, shuffled, 3, &i, &off) && i == 2 && off == 0x10000); n++;  // found by size
    const PhxBarRange wrapping[1] = {{~0ull - 0xFFF, ~0ull}};
    assert(!phxScanoutInVram(0x1000, 4096, wrapping, 1, &i, &off)); n++;
    printf("PASS: %d scan-out range cases\n", n);
    return 0;
}
'''


def source_checks():
    bad = []
    start = FB[FB.index('bool PhxAMDFB::start(IOService *provider)'):]
    start = start[:start.index('\n}\n')]
    if 'IODeviceMemory::withRange(fBase' in start:
        bad.append('start() still maps the console as a free physical range')
    if 'phxScanoutInVram(base, bytes, bars, n, &bi, &off)' not in start or 'IODeviceMemory::withSubRange(dms[bi], off, bytes)' not in start:
        bad.append('start() does not check the VRAM aperture and map a sub-range of it')
    check = start.index('phxScanoutInVram(base, bytes, bars, n, &bi, &off)')
    if start.find('return false;', check) > start.find('withSubRange(dms[bi]', check):
        bad.append('a surface outside the aperture is not refused before mapping')
    return bad


def main():
    bad = source_checks()
    for b in bad:
        print('source:', b)
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'r.cpp', Path(d) / 'r'
        c.write_text(HARNESS)
        subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined', '-I', str(ACC),
                        str(c), '-o', str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout + r.stderr[-1500:], end='')
        return 1 if (r.returncode or bad) else 0


if __name__ == '__main__':
    sys.exit(main())
