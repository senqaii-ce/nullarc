// Overflow-checked range arithmetic for memory the GPU may address (orch-107/108, B-54 audit).
// The import of an IOSurface as host memory, a linear image over a buffer and the GPU copies between a private image
// and imported pages all bound what the GPU can reach by a product like row * (h - 1) + w * bpp. Computed in plain
// size_t such a product can wrap and pass the check; these helpers refuse instead. Plain C: used by the plugin and by
// tests/nmplugin/test_surface_import_bounds.py.
#pragma once
#include <stddef.h>
#include <stdint.h>

// row * (h - 1) + w * bpp: the bytes a linear 2D image addresses from its first texel. 0 for an empty image or when
// the arithmetic overflows.
static inline int nvmtl_linear_span(size_t row, uint32_t w, uint32_t h, size_t bpp, size_t *out)
{
    size_t rows, last;
    if (!w || !h || __builtin_mul_overflow(row, (size_t)(h - 1), &rows) || __builtin_mul_overflow((size_t)w, bpp, &last)
        || __builtin_add_overflow(rows, last, out))
        return 0;
    return 1;
}

// [offset, offset + len) lies inside [0, size).
static inline int nvmtl_range_fits(size_t offset, size_t len, size_t size)
{
    return offset <= size && len <= size - offset;
}

// n rounded up to the power-of-two alignment al. 0 when al is not a power of two or the result does not fit.
static inline int nvmtl_round_up(size_t n, size_t al, size_t *out)
{
    if (!al || (al & (al - 1)) || __builtin_add_overflow(n, al - 1, out))
        return 0;
    *out &= ~(al - 1);
    return 1;
}

// Whether a single-plane IOSurface is imported as host memory for a w x h image of bpp-byte texels (0: 4) at row
// pitch `row`: its base on the import alignment `al`, the image inside the surface (h <= surface height sh, texels of
// a row inside the row, the addressed bytes inside the allocation `alloc`), rows a multiple of 32 bytes. *span: the
// allocation rounded up to the import alignment, the whole pages the surface's mapping covers.
static inline int nvmtl_surface_import_span(uintptr_t base, size_t al, size_t alloc, uint32_t w, uint32_t h, uint32_t bpp,
                                            size_t row, size_t sh, size_t *span)
{
    const size_t tb = bpp ? bpp : 4;
    size_t texels, addressed;
    if (!base || !al || (base & (al - 1)) || !alloc || __builtin_mul_overflow((size_t)w, tb, &texels) || texels > row
        || h > sh || row % 32 || !nvmtl_linear_span(row, w, h, tb, &addressed) || addressed > alloc
        || !nvmtl_round_up(alloc, al, span))
        return 0;
    return 1;
}
