"""Execute the real hang-check state machine and compare its default timing to the Metal deadline."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
s = (ROOT/'src/phxbringup/PhxBringup.cpp').read_text()
a = s.index('void PhxBringup::hangCheck()')
b = s.index('// gfx_v11_0_ring_soft_recovery:', a)
hang = s[a:b]
s = (ROOT/'src/nmplugin/nvmtl_vk.c').read_text()
budget = s[s.index('static long nvmtl_gpu_wait_budget_ms(void)'):s.index('static size_t g_alloc_bytes;')]
harness = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
static uint64_t now;
static int gHangMs=3000;
static const unsigned kFltEvHang=10,kFenceHangCheck=2;
static uint64_t mach_absolute_time(){return now;}
static void nanoseconds_to_absolutetime(uint64_t n,uint64_t *v){*v=n;}
static void fltEvent(unsigned,unsigned,uint64_t,bool){}
static int progressUpdates=0;
static void fltProgress(unsigned,uint64_t,uint64_t){++progressUpdates;}
static void IOLog(const char*,...){}
static int gpuDepth;
static void IOLockLock(void*){assert(!gpuDepth);++gpuDepth;}
static void IOLockUnlock(void*){assert(gpuDepth==1);--gpuDepth;}
#define getprogname test_getprogname
static const char *test_getprogname(){return "WindowServer";}
struct Kill {uint64_t time;unsigned vmid;bool all;};
class PhxBringup {
public:
 struct GpuQueue {
  bool ready=true,gfx=true;uint32_t head=0,tail=1;
  uint64_t fseq[64]={1},lastDone=0,lastProgress=0,killedSeq=0;
  uint32_t fvmid[64]={8};bool killedAll=false;
 } gq[1];
 bool mmio=true,suspended=false,isSleeping=false,safe=true;uint64_t done=0;
 void *gpuLock=reinterpret_cast<void*>(1);
 uint64_t gSeq=0;
 bool dmaSafe() const{return safe;}
 std::vector<Kill> kills;
 uint64_t queueFence(const GpuQueue&,unsigned reader) const{assert(reader==kFenceHangCheck);return done;}
 void killWaves(unsigned vmid,bool all){assert(gpuDepth==1);kills.push_back({now,vmid,all});}
 void hangCheck();
};
''' + hang + budget + r'''
int main(){
 unsetenv("NVRM_FLUSH_TIMEOUT_MS");
 PhxBringup p;
 for(now=0;now<=12000000000ull;now+=500000000ull)p.hangCheck();
 assert(p.kills.size()==2 && !p.kills[0].all && p.kills[0].vmid==8 && p.kills[1].all);
 assert(p.kills[0].time==3000000000ull);
 // Existing outer progress gate delays the second stage to 6 s, not 4.5 s.
 assert(p.kills[1].time==6000000000ull);
 assert(p.kills[1].time+500000000ull < uint64_t(nvmtl_gpu_wait_budget_ms())*1000000);
 PhxBringup idle;idle.done=1;
 for(now=0;now<=30000000000ull;now+=500000000ull)idle.hangCheck();
 assert(idle.kills.empty());
 for(int reason=0;reason<3;reason++) {
  PhxBringup blocked;blocked.suspended=reason==0;blocked.isSleeping=reason==1;blocked.safe=reason!=2;
  now=12000000000ull;blocked.hangCheck();assert(blocked.kills.empty()&&!gpuDepth);
 }
 printf("PASS: actual default wave-kill stages at %.1f / %.1f s, WindowServer deadline %ld ms; idle queue untouched\n",
   p.kills[0].time/1e9,p.kills[1].time/1e9,nvmtl_gpu_wait_budget_ms());
}
'''
with tempfile.TemporaryDirectory() as tmp:
    p=Path(tmp);(p/'test.cpp').write_text(harness)
    subprocess.run(['clang++','-std=c++17','-Wall','-Wextra','-Werror','-fsanitize=address,undefined',str(p/'test.cpp'),'-o',str(p/'test')],check=True)
    subprocess.run([str(p/'test')],check=True)
