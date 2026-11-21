"""Run the production text guard against two bounded, userspace copies of kernel text."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
source = Path(os.environ.get('PHX_KTEXT_SOURCE', ROOT / 'src/phxbringup/PhxBringup.cpp')).read_text()
guard = source.split('// ---- kernel text guard', 1)[1].split('// ---- hang watchdog', 1)[0]
guard = guard[guard.index('\n'):]
start = guard.index('static uint64_t ktextPhys(')
end = guard.index('static void ktextCheck()', start)
guard = guard[:start] + 'static uint64_t ktextPhys(uint64_t) { return 0; }\n' + guard[end:]
guard = guard.replace('reinterpret_cast<const uint8_t *>(&IOLog)', 'imageIOLog')

harness = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <strings.h>
#include <vector>
#define SYSCTL_INT(...)
#define SYSCTL_STRING(...)
using vm_offset_t = uintptr_t;
static const uint8_t *imageIOLog;
static const char *kernelUUID;
static size_t allocated;
static bool failAllocation;
static uint32_t reported;
static void *IOMalloc(size_t n) { allocated = n; return failAllocation ? nullptr : malloc(n); }
static int sysctlbyname(const char *key, void *out, size_t *size, void *, size_t) {
    assert(!strcmp(key, "kern.uuid"));
    if (!kernelUUID) return -1;
    const size_t n = strlen(kernelUUID) + 1;
    assert(n <= *size);
    memcpy(out, kernelUUID, n);
    *size = n;
    return 0;
}
static void IOLog(const char *, ...) {}
extern "C" void vm_kernel_unslide_or_perm_external(vm_offset_t, vm_offset_t *out) { *out = 0; }
static constexpr int kFltEvHang = 10;
static uint64_t fltNs() { return 0; }
static void fltEvent(int, uint32_t offset, uint64_t, uint64_t) { reported = offset; }
'''
tests = r'''
int main() {
    const uint8_t textHead[] = {0x55,0x48,0x89,0xe5,0x53,0x41,0x54,0x41,0x55,0x41,0x56,0x41,0x57,0x56,0x51,0x48};
    const uint8_t logHead[] = {0x55,0x48,0x89,0xe5,0x41,0x56,0x53,0x48,0x81,0xec,0,2,0,0,0x48,0x89,0xfb,0x48,0x89,0xb5,0xf8,0xfd,0xff,0xff};
    struct Fixture { const char *uuid; size_t logOffset, length; };
    for (const Fixture &f : {
            Fixture{"39CC2C26-3F72-3565-89C4-94DFE36DFDF2", 0x79b9d0, 0x8ce1c0},
            Fixture{"28267FD5-3E1E-3686-8A1C-E73E2466FCFB", 0x79e570, 0x8d1190}}) {
        std::vector<uint8_t> image(f.length);
        memcpy(image.data(), textHead, sizeof(textHead));
        memcpy(image.data() + f.logOffset, logHead, sizeof(logHead));
        kernelUUID = f.uuid;
        imageIOLog = image.data() + f.logOffset;
        allocated = 0;
        ktextInit();
        assert(gKtOn && gKtLive == image.data() && allocated == image.size());
        ktextCheck();
        assert(gKtHits == 0);
        image.back() ^= 1;
        ktextCheck();
        assert(gKtHits == 1 && reported == image.size() - 1);
        ktextCheck();
        assert(gKtHits == 1);
        free(gKtCopy);
        gKtCopy = nullptr;
        gKtLive = nullptr;
        gKtOn = gKtHits = 0;

        allocated = 0;
        image.front() ^= 1;
        ktextInit();
        assert(!gKtOn && !allocated);
        image.front() ^= 1;
        image[f.logOffset] ^= 1;
        ktextInit();
        assert(!gKtOn && !allocated);
        image[f.logOffset] ^= 1;
        failAllocation = true;
        ktextInit();
        assert(!gKtOn && !gKtCopy && allocated == image.size());
        failAllocation = false;
    }
    imageIOLog = nullptr;  // no address may be read before an exact, available UUID
    allocated = 0;
    const char *bad[] = {nullptr, "", "00000000-0000-0000-0000-000000000000"};
    for (const char *uuid : bad) {
        kernelUUID = uuid;
        ktextInit();
        assert(!gKtOn && !allocated);
    }
}
'''
with tempfile.TemporaryDirectory() as tmp:
    cpp = Path(tmp) / 'guard.cpp'
    binary = cpp.with_suffix('')
    cpp.write_text(harness + guard + tests)
    subprocess.run(['clang++', '-std=c++17', '-fsanitize=address,undefined', str(cpp), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True, timeout=15)
print('PASS: both kernel profiles, final partial page, changed signatures, allocation failure and unknown UUID')
