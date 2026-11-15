#!/usr/bin/env python3
"""Exercise production GART register/PTE generation without accessing the GPU."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
source = (ROOT / 'tools/phxctl/mesboot.c').read_text()

def function(name):
    start = source.index('static ', source.index(name) - 30)
    brace = source.index('{', start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]

defines = '\n'.join(line for line in source.splitlines() if line.startswith('#define ') and
                    line.split()[1].split('(')[0] in
                    {'VRAM_MC', 'FB_PA', 'GART_VA', 'GART_PT', 'GART_N', 'DEFAULT_PAGE', 'SEG0', 'SEG1'})
harness = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <map>
static uint64_t vram_mc, fb_pa, fb_size;
static std::map<uint64_t, uint32_t> memory, regs;
static uint32_t ack = 1;
static void vw(uint64_t off, uint32_t val) { memory[off] = val; }
static uint32_t wr(uint32_t reg, uint32_t val) { regs[reg] = val; return val; }
static uint32_t rd(uint32_t reg) { return reg == 0x1260 + 0x16bd + 17 ? ack : regs[reg]; }
static void usleep(int) {}
static int env_on(const char *) { return 0; }
'''
harness += defines + '\n' + function('valid_layout(') + '\n' + function('gart(void)')
harness += r'''
int main(int argc, char **argv) {
    assert(valid_layout(0x8000000000ull, 0x340000000ull, 0x100000000ull));
    assert(!valid_layout(0, 0x340000000ull, 0x100000000ull));
    assert(!valid_layout(0x8000000000ull, 0, 0x100000000ull));
    assert(!valid_layout(0x8000000000ull, 0x340000001ull, 0x100000000ull));
    assert(!valid_layout(0x8000000000ull, 0x340000000ull, 0x0f000000ull));
    assert(!valid_layout(0x8000000000ull, (1ull<<44)-0x1000000, 0x100000000ull));
    assert(!valid_layout((1ull<<48)-0x1000000, 0x340000000ull, 0x100000000ull));
    assert(!valid_layout(0x8000000000ull, 0x340000000ull, 1ull<<41));
    vram_mc = 0x8000000000ull;
    fb_pa = argc > 1 && argv[1][0] == 'o' ? 0x6a0000000ull : 0x340000000ull;
    fb_size = argc > 1 && argv[1][0] == 'o' ? 0x180000000ull : 0x100000000ull;
    if (argc > 1 && argv[1][0] == 't') ack = 0;
    gart();
    for (uint64_t i = 0; i < GART_N; i++) {
        uint64_t pte = memory.at(GART_PT+i*8) | (uint64_t(memory.at(GART_PT+i*8+4))<<32);
        assert(pte == ((fb_pa+i*4096) | (getenv("PTE_SYS") ? 0x77 : 0x71)));
        assert((pte & ~0xfffull) >= fb_pa && (pte & ~0xfffull) < fb_pa+fb_size);
    }
    assert(regs.at(SEG0(0x16f3)) == uint32_t((fb_pa+GART_PT)|1));
    assert(regs.at(SEG0(0x16f4)) == uint32_t((fb_pa+GART_PT)>>32));
    assert(regs.at(SEG0(0x167d)) == (vram_mc>>18));
    assert(regs.at(SEG0(0x167e)) == ((vram_mc+fb_size-1)>>18));
    uint64_t page = (fb_pa+DEFAULT_PAGE)>>12;
    for (auto reg : {0x15a8, 0x15cb}) {
        assert(regs.at(SEG0(reg)) == uint32_t(page));
        assert(regs.at(SEG0(reg+1)) == uint32_t(page>>32));
    }
    for (uint64_t off=DEFAULT_PAGE; off<DEFAULT_PAGE+4096; off+=4) assert(memory.at(off)==0);
    assert(memory.size() == GART_N*2+1024);
    puts("PASS: layout validation, every GART PTE, root, aperture and reserved default page");
}
'''
with tempfile.TemporaryDirectory() as tmp:
    src, binary = Path(tmp) / 'test.cpp', Path(tmp) / 'test'
    src.write_text(harness)
    subprocess.run(['clang++', '-std=c++17', '-fsanitize=address,undefined', '-g', str(src), '-o', str(binary)], check=True)
    for layout in ('rx16', 'old'):
        subprocess.run([str(binary), layout], check=True)
    import os
    subprocess.run([str(binary)], env={**os.environ, 'PTE_SYS': '1'}, check=True)
    timeout = subprocess.run([str(binary), 'timeout'], capture_output=True, text=True)
    assert timeout.returncode == 1 and 'not acknowledged' in timeout.stderr, timeout
    print('PASS: missing invalidation ACK aborts setup')

# Run only the actual shell address calculation and raw-command construction.
# Never execute the script's hardware calls, reboot timer or shutdown cancellation.
bootstrap = (ROOT / 'tools/phxctl/bringup5.sh').read_text()
calculation = bootstrap[bootstrap.index('layout=$('):bootstrap.index('echo "== watchdog:')]
commands = '\n'.join(line.replace(' >/dev/null', '') for line in bootstrap.splitlines()
                     if line.startswith('P raw '))
with tempfile.TemporaryDirectory() as tmp:
    tool = Path(tmp) / 'phxctl/mesboot'
    tool.parent.mkdir()
    tool.write_text('#!/bin/bash\nprintf "%s\\n" "$FAKE_LAYOUT"\n')
    tool.chmod(0o755)
    shell = 'SUDO=""\nP(){ printf "%s\\n" "$*"; }\n' + calculation + commands
    for pa, mc in [(0x340000000, 0x8000000000), (0x6a0000000, 0x8100000000)]:
        layout = f'VRAM MC={mc:#x} physical={pa:#x} size=0x100000000'
        result = subprocess.run(['/bin/bash', '-c', shell], env={**os.environ, 'G': tmp, 'FAKE_LAYOUT': layout},
                                capture_output=True, text=True, check=True)
        words = [[int(word, 0) for word in line.split()[1:]] for line in result.stdout.splitlines()]
        assert words == [[0x20, (mc+0x4000000)&0xffffffff, (mc+0x4000000)>>32, 0x900, 0, 0, 0],
                         [5, (mc+0x8000000)&0xffffffff, (mc+0x8000000)>>32, 0x4000000, 2,
                          (pa+0x8000000)&0xffffffff, (pa+0x8000000)>>32]], words
    result = subprocess.run(['/bin/bash', '-c', shell], env={**os.environ, 'G': tmp, 'FAKE_LAYOUT': 'missing'},
                            capture_output=True, text=True)
    assert result.returncode == 1 and not result.stdout
    print('PASS: bootstrap TOC/TMR physical and MC words; missing layout aborts before hardware writes')
