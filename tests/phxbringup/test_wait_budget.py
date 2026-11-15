"""Compile production wait policy/loop with deterministic fake time and fences."""
from pathlib import Path
import subprocess
import tempfile
ROOT = Path(__file__).resolve().parents[2]
s = (ROOT/'src/nmplugin/nvmtl_vk.c').read_text()
budget = s[s.index('static long nvmtl_gpu_wait_budget_ms(void)'):s.index('static size_t g_alloc_bytes;')]
start = s.index('    const long budget_ms =', s.index('int nvmtl_vk_submit_finish'))
loop = s[start:s.index('    pt[5] =', start)]
failure_start = s.index('    if (wr != VK_SUCCESS || g_state != 1)', start)
failure = s[failure_start:s.index('    if (c->wseq', failure_start)]
harness = r'''
#include <cassert>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <climits>
#include <initializer_list>
using VkResult = int;
static const int VK_SUCCESS=0, VK_TIMEOUT=2, VK_TRUE=1;
static const char *program="WindowServer";
static uint64_t now, largest, ready_at;
static int calls, outcome=VK_TIMEOUT, g_state=1, g_dev=0, fence=0;
#define getprogname fake_getprogname
static const char *fake_getprogname() { return program; }
#define CLOCK_MONOTONIC_RAW 1
static uint64_t clock_gettime_nsec_np(int) { return now; }
static void nvlog(const char *, ...) {}
static int pvkWaitForFences(int,int,int*,int,uint64_t ns) {
 assert(ns>0); if(ns>largest)largest=ns; now+=ns; ++calls; return ready_at && now>=ready_at ? VK_SUCCESS : outcome;
}
'''+budget+'\nstatic long run() {\n'+loop+'\nreturn waited_ms;\n}\n'+'static int finish() {\n'+loop+failure+'\nreturn 0;\n}\n'+r'''
int main() {
 unsetenv("NVRM_FLUSH_TIMEOUT_MS"); assert(nvmtl_gpu_wait_budget_ms()==20000);
 assert(run()==20000 && calls==80 && largest==250000000);
 setenv("NVRM_FLUSH_TIMEOUT_MS","999999999999999999999999",1);
 assert(nvmtl_gpu_wait_budget_ms()==20000);
 setenv("NVRM_FLUSH_TIMEOUT_MS","1",1); calls=0; largest=0; now=0;
 assert(run()==1 && calls==1 && largest==1000000);
 setenv("NVRM_FLUSH_TIMEOUT_MS","12junk",1); assert(nvmtl_gpu_wait_budget_ms()==20000);
 setenv("NVRM_FLUSH_TIMEOUT_MS","-1",1); assert(nvmtl_gpu_wait_budget_ms()==20000);
 outcome=0; calls=0; assert(run()==250 && calls==1);
 outcome=-4; calls=0; assert(run()==250 && calls==1);
 outcome=VK_TIMEOUT; g_state=-1; calls=0; assert(run()==250 && calls==1);
 // Execute the production failure branch too: timeout disables this process's backend.
 // It returns before success-only witness/resource retirement, not a transparent recovery.
 unsetenv("NVRM_FLUSH_TIMEOUT_MS"); g_state=1; outcome=VK_TIMEOUT;
 assert(finish()==-2 && g_state==-1);
 for(uint64_t delay: {6000000000ull,12000000000ull,19750000000ull}) {
  now=0;ready_at=delay;g_state=1;outcome=VK_TIMEOUT;
  assert(finish()==0 && g_state==1 && now==delay);
 }
 ready_at=0;
 g_state=1; outcome=-4; assert(finish()==-2 && g_state==-1);
 g_state=1; outcome=VK_SUCCESS; assert(finish()==0 && g_state==1);
 outcome=VK_TIMEOUT;
 program="mtlprobe"; g_state=1; unsetenv("NVRM_FLUSH_TIMEOUT_MS");
 assert(nvmtl_gpu_wait_budget_ms()==60000); assert(run()==600000);
}
'''
with tempfile.TemporaryDirectory() as tmp:
 p=Path(tmp); (p/'test.cpp').write_text(harness)
 subprocess.run(['clang++','-std=c++17','-fsanitize=address,undefined',str(p/'test.cpp'),'-o',str(p/'test')],check=True)
 subprocess.run([str(p/'test')],check=True)
print('PASS: real wait loop, WS 20 s deadline and 6/12/19.75 s delayed completion, slice clamp, invalid/overflow overrides, success/device-loss, timeout disables backend before retirement, other-process policy')
