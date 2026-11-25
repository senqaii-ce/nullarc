// Where the scan-out surface may be mapped (orch-119). PhxAMDFB writes every copied frame into the console surface
// through a CPU mapping; the console's address comes from the platform expert (a kernel VA matched against the BARs, or
// early in boot a physical address with flag bits). The whole surface (rowBytes * height from its first byte) must lie
// in the GPU's VRAM aperture, the largest of its memory BARs, never in the doorbell or register BAR and never past an
// aperture's end. Overflow-checked. Plain C++: tests/phxaccel compiles it.
#pragma once
#include <stdint.h>

struct PhxBarRange { uint64_t start, length; };

// true: [base, base + bytes) lies inside bar[*index] at *offset, and that BAR is the largest one (the VRAM aperture)
static inline bool phxScanoutInVram(uint64_t base, uint64_t bytes, const PhxBarRange *bar, unsigned count,
                                    unsigned *index, uint64_t *offset)
{
    if (!bar || !count || !bytes)
        return false;
    unsigned largest = 0;
    for (unsigned i = 1; i < count; i++)
        if (bar[i].length > bar[largest].length)
            largest = i;
    const PhxBarRange &v = bar[largest];
    if (!v.length || base < v.start)
        return false;
    const uint64_t off = base - v.start;
    if (off > v.length || bytes > v.length - off)
        return false;
    if (index)
        *index = largest;
    if (offset)
        *offset = off;
    return true;
}
