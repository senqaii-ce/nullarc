// The GPU copy of a finished WindowServer frame into the scan-out (orch-120, B-47). Until now the CPU stored every frame
// into the scan-out through a write-combined BAR mapping, and every cpu-shutdown with a recorded slot had a CPU inside
// that copy. The GPU copies instead: CP DMA_DATA packets in a kernel-owned GPU context that maps the frame's pages
// (read-only) and the scan-out (the only writable destination, registered once and validated here). Plain C++, no kernel
// calls: tests/phxbringup compiles it.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace phxdc {

// GPU addresses inside the display-copy context (all canonical, below 2^47)
static constexpr uint64_t kIbVa = 0x0000000000100000ull;     // the command buffer
static constexpr uint64_t kIbBytes = 256u << 10;             // room for ~9300 per-row packets
static constexpr uint64_t kDstVa = 0x0000001000000000ull;    // the scan-out
static constexpr uint64_t kSrcVa = 0x0000002000000000ull;    // the frame being copied
static constexpr uint64_t kTestVa = 0x0000003000000000ull;   // the self-test's two buffers
static constexpr uint32_t kMaxPacketBytes = (1u << 26) - 4096;   // BYTE_COUNT is 26 bits; kept a page multiple
static constexpr uint32_t kPacketDw = 7;

// PM4 DMA_DATA (gfx11, as Mesa's si_cp_dma / radv_cp_dma): source and destination addresses through TC/L2 in the
// context's VM; CP_SYNC on the last packet makes the CP wait for the copy before the job's closing RELEASE_MEM.
static constexpr uint32_t kDmaDataHeader = 0xC0055000u;            // PACKET3(DMA_DATA = 0x50, count 5)
static constexpr uint32_t kDmaDataControl = (3u << 29) | (3u << 20);   // SRC_SEL SRC_ADDR_TC_L2, DST_SEL DST_ADDR_TC_L2
static constexpr uint32_t kDmaDataCpSync = 1u << 31;

// The scan-out region (offset into VRAM, width x height at pitch, 32 bpp) may be registered only page-aligned, its
// page-rounded range (what gets mapped) inside `vramBytes` (what both the VRAM aperture and the carve-out cover) and
// clear of [avoidOff, avoidOff + avoidLen) (the flight record). *bytes: pitch * height rounded up to whole pages.
static inline bool regionOk(uint64_t off, uint32_t width, uint32_t height, uint32_t pitch, uint64_t vramBytes,
                            uint64_t avoidOff, uint64_t avoidLen, uint64_t *bytes)
{
    if (!width || !height || width > 16384 || height > 16384 || pitch < static_cast<uint64_t>(width) * 4 || (pitch & 3) ||
        (off & 4095))
        return false;
    const uint64_t b = (static_cast<uint64_t>(pitch) * height + 4095) & ~4095ull;   // < 2^46 + 4095: no overflow
    if (off > vramBytes || b > vramBytes - off)
        return false;
    if (avoidLen && off < avoidOff + avoidLen && avoidOff < off + b)
        return false;
    *bytes = b;
    return true;
}

static inline void packet(uint32_t *ib, uint32_t at, uint64_t src, uint64_t dst, uint32_t count, bool last)
{
    ib[at + 0] = kDmaDataHeader;
    ib[at + 1] = kDmaDataControl | (last ? kDmaDataCpSync : 0u);
    ib[at + 2] = static_cast<uint32_t>(src);
    ib[at + 3] = static_cast<uint32_t>(src >> 32);
    ib[at + 4] = static_cast<uint32_t>(dst);
    ib[at + 5] = static_cast<uint32_t>(dst >> 32);
    ib[at + 6] = count;   // BYTE_COUNT; SAS/DAS memory, write confirm on
}

// DMA_DATA packets copying `height` rows of `rowBytes` from src (pitch srcPitch) to dst (pitch dstPitch). Equal pitches:
// the whole block in packets of at most kMaxPacketBytes; otherwise one packet per row. Returns the dwords written, 0 when
// the arguments are unusable or the packets do not fit in capDw.
static inline uint32_t buildIb(uint32_t *ib, uint32_t capDw, uint64_t src, uint32_t srcPitch, uint64_t dst,
                               uint32_t dstPitch, uint32_t rowBytes, uint32_t height)
{
    if (!ib || !height || !rowBytes || (rowBytes & 3) || rowBytes > srcPitch || rowBytes > dstPitch || rowBytes > kMaxPacketBytes)
        return 0;
    uint32_t dw = 0;
    if (srcPitch == dstPitch) {
        const uint64_t total = static_cast<uint64_t>(srcPitch) * (height - 1) + rowBytes;   // stops at the last row's end
        const uint64_t packets = (total + kMaxPacketBytes - 1) / kMaxPacketBytes;
        if (packets * kPacketDw > capDw)
            return 0;
        for (uint64_t done = 0; done < total;) {
            const uint32_t n = static_cast<uint32_t>(total - done < kMaxPacketBytes ? total - done : kMaxPacketBytes);
            packet(ib, dw, src + done, dst + done, n, done + n == total);
            dw += kPacketDw;
            done += n;
        }
        return dw;
    }
    if (static_cast<uint64_t>(height) * kPacketDw > capDw)
        return 0;
    for (uint32_t y = 0; y < height; y++) {
        packet(ib, dw, src + static_cast<uint64_t>(y) * srcPitch, dst + static_cast<uint64_t>(y) * dstPitch, rowBytes,
               y + 1 == height);
        dw += kPacketDw;
    }
    return dw;
}

}  // namespace phxdc
