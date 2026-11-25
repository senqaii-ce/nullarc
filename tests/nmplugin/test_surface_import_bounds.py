#!/usr/bin/env python3
"""orch-107/108: the GPU-writable range of an IOSurface imported as host memory against the surface's real size.

The plugin's range checks live in src/nmplugin/nvmtl_bounds.h (overflow-checked). This test compiles that header into a
C harness and checks, for many surface shapes including edge and 64-bit wrap cases, that every accepted import keeps
the bytes an image or a GPU copy can address inside the surface's allocation, the imported span inside whole pages of
that allocation and a multiple of the import alignment. It also checks that the plugin sources use these helpers
(the import, the linear image over a buffer, its bind, the host copy and the buffer-texture copy path), and replays the
2026-11-25 case: a 896x176 sub-rect at offset 7868416 of a 9216000-byte buffer (pitch 7680) whose image size, 1351680,
runs 4096 B past the buffer and must now be refused for the bind. No GPU, IOSurface or Vulkan call is made.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
NM = ROOT / 'src/nmplugin'
DEV = (NM / 'NVMTLDevice.m').read_text()
VK = (NM / 'nvmtl_vk.c').read_text()
OBJ = (NM / 'NVMTLObjects.m').read_text()


def between(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


def uses():
    """The places that bound GPU-addressable bytes call the overflow-checked helpers, not open-coded products."""
    problems = []
    imp = between(DEV, 'static int nvmtl_surface_image_create(', 'static char nvmtl_surface_cache_key')
    if 'nvmtl_surface_import_span(' not in imp:
        problems.append('NVMTLDevice.m: the surface import does not use nvmtl_surface_import_span')
    if re.search(r'row \* \(h - 1\)', imp):
        problems.append('NVMTLDevice.m: an open-coded row * (h - 1) is left in the import')
    alias = between(VK, 'static int nvmtl_vk_image_create_buffer_alias_lifetime_body(uint32_t w, uint32_t h, uint32_t vkfmt, '
                        'uint32_t bpp, int a8, int storage, int render,\n                                       const nvk_buffer *b, '
                        'size_t offset, size_t row_pitch, nvk_image *out)\n{', 'typedef struct { size_t off, len; } pool_range;')
    if 'nvmtl_linear_span(row_pitch, w, h, bpp, &addressed)' not in alias:
        problems.append('nvmtl_vk.c: the alias overrun check does not use nvmtl_linear_span')
    bind = alias[alias.index('pvkGetImageMemoryRequirements'):alias.index('pvkBindImageMemory')]
    if 'nvmtl_range_fits(offset, (size_t)mr.size, part)' not in bind or 'return -1;' not in bind:
        problems.append('nvmtl_vk.c: the image is bound without refusing a size past the buffer\'s backing')
    xfer = between(VK, 'int nvmtl_vk_image_host_xfer(', 'nvk_cmdbuf c;')
    if 'nvmtl_linear_span(row_bytes, img->w, img->h, bpp, &addressed)' not in xfer:
        problems.append('nvmtl_vk.c: the host copy check does not use nvmtl_linear_span')
    buftex = between(OBJ, '- (id<MTLTexture>)newTextureWithDescriptor:(MTLTextureDescriptor *)d offset:(NSUInteger)offset',
                     't->_q = nvmtl_device_queue();')
    if 'nvmtl_linear_span(bpr, (uint32_t)w, (uint32_t)h, bpp, &addressed)' not in buftex:
        problems.append('NVMTLObjects.m: the buffer-texture copy path does not use nvmtl_linear_span')
    for name, text in (('NVMTLDevice.m', DEV), ('nvmtl_vk.c', VK), ('NVMTLObjects.m', OBJ)):
        if '#include "nvmtl_bounds.h"' not in text:
            problems.append('%s does not include nvmtl_bounds.h' % name)
    return problems


HARNESS = r'''
#include <stdio.h>
#include <stdlib.h>
#include "nvmtl_bounds.h"
static int fails, n;
#define BAD(...) do { if (fails++ < 20) { printf(__VA_ARGS__); printf("\n"); } } while (0)
static void check(uintptr_t base, size_t al, size_t alloc, uint32_t w, uint32_t h, uint32_t bpp, size_t row, size_t sh) {
    size_t span = 0; n++;
    if (!nvmtl_surface_import_span(base, al, alloc, w, h, bpp, row, sh, &span)) return;
    const unsigned __int128 tb = bpp ? bpp : 4;
    const unsigned __int128 extent = (unsigned __int128)row * (h ? h - 1 : 0) + (unsigned __int128)w * tb;   /* exact */
    if (!h || !w) BAD("accepted an empty image %ux%u", w, h);
    if (extent > alloc) BAD("addressable %llu:%llu (high:low) > allocation %zu (w %u h %u bpp %u row %zu)",
                            (unsigned long long)(extent >> 64), (unsigned long long)extent, alloc, w, h, bpp, row);
    if (h > sh) BAD("image taller than the surface");
    if ((unsigned __int128)w * tb > row) BAD("row texels past the row");
    if (span < alloc || span % al || span - alloc >= al) BAD("span %zu for allocation %zu at alignment %zu", span, alloc, al);
    if (base % al) BAD("unaligned base %#lx accepted", (unsigned long)base);
    size_t a = 0;   /* the linear image over the imported buffer and the GPU copy use the same bound */
    if (nvmtl_linear_span(row, w, h, (size_t)tb, &a) && nvmtl_range_fits(0, a, span) && a != (size_t)extent)
        BAD("linear span %zu differs from the exact extent", a);
}
static void wrap(size_t row, uint32_t w, uint32_t h, size_t bpp, size_t size) {
    size_t a = 0; n++;
    const unsigned __int128 exact = (unsigned __int128)row * (h ? h - 1 : 0) + (unsigned __int128)w * bpp;
    const int ok = nvmtl_linear_span(row, w, h, bpp, &a) && nvmtl_range_fits(0, a, size);
    if (ok && exact > size) BAD("wrapped span accepted: row %zu w %u h %u bpp %zu size %zu", row, w, h, bpp, size);
}
int main(void) {
    static const size_t aligns[] = { 4096, 16384, 65536 };
    static const uint32_t bpps[] = { 0, 1, 2, 4, 8, 16 };
    static const uint32_t ws[] = { 1, 7, 31, 64, 896, 1024, 1919, 1920, 2560, 4096, 16384 };
    static const uint32_t hs[] = { 1, 2, 3, 30, 176, 1024, 1199, 1200, 1600, 16384 };
    for (size_t a = 0; a < sizeof aligns / sizeof *aligns; a++)
    for (size_t b = 0; b < sizeof bpps / sizeof *bpps; b++)
    for (size_t i = 0; i < sizeof ws / sizeof *ws; i++)
    for (size_t j = 0; j < sizeof hs / sizeof *hs; j++) {
        const size_t al = aligns[a], tb = bpps[b] ? bpps[b] : 4, w = ws[i], h = hs[j];
        const size_t rows[] = { w * tb, (w * tb + 31) & ~(size_t)31, (w * tb + 255) & ~(size_t)255, (w * tb + 63) & ~(size_t)63, w * tb + 32 };
        for (size_t r = 0; r < 5; r++) {
            const size_t row = rows[r], full = row * h;
            const size_t allocs[] = { full, full - 1, full - row + w * tb, full - row + w * tb - 1, (full + 4095) & ~(size_t)4095,
                                      full + 1, full / 2 + 1, 4096, al };
            for (size_t k = 0; k < sizeof allocs / sizeof *allocs; k++)
                for (uintptr_t base = 0x100000000ull; base < 0x100000000ull + 2 * al; base += al / 2) {
                    check(base, al, allocs[k], (uint32_t)w, (uint32_t)h, bpps[b], row, h);
                    check(base, al, allocs[k], (uint32_t)w, (uint32_t)h, bpps[b], row, h + 7);
                }
        }
    }
    const int realistic = n, realistic_fails = fails;
    /* products and sums that do not fit in 64 bits */
    const size_t big_rows[] = { (size_t)1 << 33, ((size_t)1 << 40) + 32, (size_t)1 << 63, SIZE_MAX & ~(size_t)31 };
    const uint32_t big_h[] = { 0x80000001u, 0x01000001u, 0xffffffffu, 3, 2 };
    for (size_t r = 0; r < 4; r++) for (size_t j = 0; j < 5; j++) {
        check(0x100000000ull, 4096, 1 << 20, 1, big_h[j], 4, big_rows[r], big_h[j]);
        check(0x100000000ull, 4096, (size_t)1 << 40, 1, big_h[j], 4, big_rows[r], big_h[j]);
        wrap(big_rows[r], 1, big_h[j], 4, 1 << 20);
        wrap(big_rows[r], 1, big_h[j], 4, SIZE_MAX);
    }
    wrap(64, 0xffffffffu, 1, (size_t)1 << 62, 1 << 20);
    wrap(SIZE_MAX - 3, 1, 2, 8, SIZE_MAX);   /* row * 1 + 8 wraps the sum */
    size_t s = 0;
    if (nvmtl_round_up(SIZE_MAX - 100, 4096, &s)) BAD("round-up past SIZE_MAX accepted (%zu)", s);
    if (nvmtl_round_up(1, 3000, &s)) BAD("non-power-of-two alignment accepted");
    if (!nvmtl_round_up(4097, 4096, &s) || s != 8192) BAD("round-up of 4097 to 4096 gave %zu", s);
    if (nvmtl_range_fits(5, 1, 5) || !nvmtl_range_fits(5, 0, 5) || nvmtl_range_fits(6, 0, 5) || nvmtl_range_fits(1, SIZE_MAX, SIZE_MAX))
        BAD("range_fits edge cases");
    /* 2026-11-25 WindowServer: "image size 1351680 runs 4096 B past the buffer's 9216000 at offset 7868416" */
    size_t addr = 0;
    if (!nvmtl_linear_span(7680, 896, 176, 4, &addr) || !nvmtl_range_fits(7868416, addr, 9216000))
        BAD("the logged sub-rect's texels should fit its buffer (they end exactly at its end)");
    if (addr != 9216000 - 7868416) BAD("the logged sub-rect addresses %zu B, expected %d", addr, 9216000 - 7868416);
    if (nvmtl_range_fits(7868416, 1351680, 9216000)) BAD("the logged image size must not fit for the bind");
    printf("%d realistic shapes, %d failures; %d cases in all, %d failures\n", realistic, realistic_fails, n, fails);
    return fails != 0;
}
'''


def main():
    problems = uses()
    for p in problems:
        print('source:', p)
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'h.c', Path(d) / 'h'
        c.write_text(HARNESS)
        r = subprocess.run(['cc', '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror', '-I', str(NM), '-o', str(exe), str(c)],
                           capture_output=True, text=True)
        if r.returncode:
            print(r.stderr[-3000:])
            return 2
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout, end='')
        return 1 if (r.returncode or problems) else 0


if __name__ == '__main__':
    sys.exit(main())
