#!/usr/bin/env python3
"""B-54: the production vmWalk/ptTable bodies against fake page-table chunks (no kext, no GPU).

At a GPUVM fault the driver records the four entries the walker reads for the faulting VA. Checks a full walk, a walk
that stops at a missing directory, a PTE whose target is page-table memory, and the lock discipline.
"""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / 'src/phxbringup/PhxBringup.cpp').read_text()


def method(signature):
    start = SOURCE.index(signature)
    end = SOURCE.index('{', start) + 1
    depth = 1
    while depth:
        depth += (SOURCE[end] == '{') - (SOURCE[end] == '}')
        end += 1
    return SOURCE[start:end]


PRELUDE = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
static int locks, unlocks;
void IOLockLock(void*) { assert(locks == unlocks); ++locks; }
void IOLockUnlock(void*) { ++unlocks; assert(locks == unlocks); }
static constexpr uint64_t kPtAddrMask = 0x0000FFFFFFFFF000ull;
struct Chunk { alignas(4096) uint8_t bytes[64 << 10]; void *getBytesNoCopy() { return bytes; } };
using IOBufferMemoryDescriptor = Chunk;
class PhxBringup {
public:
 static constexpr uint32_t kPtChunkBytes = 64u << 10, kPtChunks = 256, kMaxCtx = 2;
 struct VmCtx { IOBufferMemoryDescriptor *chunk[kPtChunks]{}; uint64_t chunkPhys[kPtChunks]{}; uint64_t phys = 0; };
 VmCtx vm[kMaxCtx];
 void *gpuLock = reinterpret_cast<void*>(1);
 uint64_t *ptTable(const VmCtx &c, uint64_t phys) const;
 uint32_t vmWalk(uint32_t handle, uint64_t va, uint64_t out[4]);
};
'''

TESTS = r'''
static uint64_t *table(PhxBringup::VmCtx &c, uint64_t phys) {
 return reinterpret_cast<uint64_t*>(c.chunk[0]->bytes + (phys - c.chunkPhys[0]));
}
int main() {
 static Chunk a, b;
 PhxBringup p;
 auto &c = p.vm[0];
 c.chunk[0] = &a; c.chunkPhys[0] = 0x10000000; c.phys = 0x10000000;
 p.vm[1].chunk[0] = &b; p.vm[1].chunkPhys[0] = 0x20000000; p.vm[1].phys = 0x20000000;
 const uint64_t va = 0x8001102d2000ull;
 // root -> 0x10001000 -> 0x10002000 -> 0x10003000 (PTB), PTE -> data page 0x55555000
 table(c, 0x10000000)[(va >> 39) & 511] = 0x10001000 | 7;
 table(c, 0x10001000)[(va >> 30) & 511] = 0x10002000 | 7;
 table(c, 0x10002000)[(va >> 21) & 511] = 0x10003000 | 7;
 table(c, 0x10003000)[(va >> 12) & 511] = 0x55555000 | 0x77 | (4ull << 48);
 uint64_t w[4];
 assert(p.vmWalk(1, va, w) == 4);
 assert(w[0] == (0x10001000 | 7) && w[1] == (0x10002000 | 7) && w[2] == (0x10003000 | 7));
 assert(w[3] == (0x55555000 | 0x77 | (4ull << 48)));
 // a PTE that points into page-table memory (this context's or another's) is flagged
 table(c, 0x10003000)[(va >> 12) & 511] = 0x20000000 | 0x77;
 assert(p.vmWalk(1, va, w) == (4 | 0x100));
 table(c, 0x10003000)[(va >> 12) & 511] = 0x10002000 | 7;      // a PDE value where a PTE belongs
 assert(p.vmWalk(1, va, w) == (4 | 0x100) && w[3] == (0x10002000 | 7));
 // a missing directory stops the walk and reports the invalid entry
 table(c, 0x10001000)[(va >> 30) & 511] = 0;
 assert(p.vmWalk(1, va, w) == 2 && w[1] == 0 && w[2] == 0 && w[3] == 0);
 // no context / unknown handle: nothing read
 assert(p.vmWalk(0, va, w) == 0 && p.vmWalk(3, va, w) == 0);
 PhxBringup q; assert(q.vmWalk(1, va, w) == 0);
 assert(locks == unlocks && locks == 5);   // invalid handles return before locking
 printf("fault walk: full, into-page-tables, PDE-as-PTE, missing directory, no context (production bodies).\n");
}
'''

with tempfile.TemporaryDirectory(prefix='phx-walk-') as folder:
    src = Path(folder) / 'walk.cpp'
    exe = Path(folder) / 'walk'
    src.write_text(PRELUDE + method('uint64_t *PhxBringup::ptTable(') + '\n' + method('uint32_t PhxBringup::vmWalk(') + TESTS)
    subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                    str(src), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
