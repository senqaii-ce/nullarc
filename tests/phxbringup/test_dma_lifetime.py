#!/usr/bin/env python3
"""Run actual driver method bodies with fake fences, registers and memory descriptors.
No kext is loaded and no GPU or privileged interface is accessed.
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
# PHX_DMA_SOURCE can point at an older snapshot to check that these scenarios reject it.
SOURCE = Path(os.environ.get('PHX_DMA_SOURCE', ROOT / 'src/phxbringup/PhxBringup.cpp')).read_text()

def method(signature):
    start = SOURCE.index(signature)
    brace = SOURCE.index('{', start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (SOURCE[end] == '{') - (SOURCE[end] == '}')
        end += 1
    return SOURCE[start:end]

methods = [
    'void PhxBringup::failDma(', 'bool PhxBringup::vmFlushTlb(',
    'uint32_t PhxBringup::vmidAlloc(', 'uint32_t PhxBringup::vmBind(',
    'bool PhxBringup::clearVmLocked(', 'bool PhxBringup::holdVmMemory(',
    'bool PhxBringup::reapQuarantined(', 'void IOAccelPhxNativeClient::closeVm(',
    'IOReturn PhxBringup::setPowerState(', 'IOReturn PhxBringup::adoptQueue(',
    'IOAccelPhxNativeClient::Bo *IOAccelPhxNativeClient::findBo(',
    'IOReturn IOAccelPhxNativeClient::clientMemoryForType(',
    'bool PhxBringup::hasQuarantinedVm(', 'bool PhxBringup::vmidFree(', 'IOReturn PhxBringup::vmMap(', 'IOReturn PhxBringup::vmUnmap(',
    'void IOAccelPhxNativeClient::freeAll(', 'IOReturn IOAccelPhxNativeClient::clientClose(',
    'void IOAccelPhxNativeClient::free(',
    'IOReturn IOAccelPhxNativeClient::doBoFree(', 'bool IOAccelPhxNativeClient::boUnmapAll(',
    'void IOAccelPhxNativeClient::reapZombies(', 'void IOAccelPhxNativeClient::boRelease(',
    'IOReturn IOAccelPhxNativeClient::doGemVa(',
]
# B-49 (b63): deferred unmapping; absent from older sources, which the deferred-unmap scenarios then reject
methods += [m for m in ['bool IOAccelPhxNativeClient::reapDeadMaps(', 'bool IOAccelPhxNativeClient::waitRetired(',
                        'void IOAccelPhxNativeClient::dropDeadCount(']
            if m in SOURCE]

# The fence_reject declarations as the driver has them; older sources have neither them nor the reader argument.
if 'static constexpr uint16_t kFltEvFenceReject' in SOURCE:
    fence_events = SOURCE[SOURCE.index('static constexpr uint16_t kFltEvFenceReject'):SOURCE.index('gFenceRejectLogged[2];')] + 'gFenceRejectLogged[2];'
    fence_decl, reader_arg = 'uint64_t queueFence(const GpuQueue &q, uint32_t reader) const;', ',kFenceRetire'
else:
    fence_events = ('constexpr uint16_t kFltEvFenceReject=kFltEvHang+10;\n'
                    '[[maybe_unused]] constexpr uint32_t kFenceSubmit=0,kFenceRetire=1,kFenceHangCheck=2,kFenceRejectEvents=4;\n'
                    '[[maybe_unused]] static uint32_t gFenceRejectLogged[2];')
    fence_decl, reader_arg = 'uint64_t queueFence(const GpuQueue&) const;', ''

# Leaf PTE bits, page flags and vmMap's shape as the driver has them; older sources take no permission.
ABI = (ROOT / 'src/phxbringup/PhxNativeABI.h').read_text()
page_flags = '\n'.join(l for l in ABI.splitlines() if l.startswith('#define PHX_AMDGPU_VM_'))
pte_consts = '\n'.join(l for l in SOURCE.splitlines() if l.startswith('static constexpr uint64_t kPte'))
vm_map_decl = ('IOReturn vmMap(uint32_t,uint64_t,IOMemoryDescriptor*,uint64_t,uint64_t,uint32_t pageFlags=0xe);'
               if 'uint64_t size, uint32_t pageFlags) {' in SOURCE else
               'IOReturn vmMap(uint32_t,uint64_t,IOMemoryDescriptor*,uint64_t,uint64_t,bool writable=true);'
               if 'uint64_t size, bool writable) {' in SOURCE else
               'IOReturn vmMap(uint32_t,uint64_t,IOMemoryDescriptor*,uint64_t,uint64_t);')
ack_consts = '\n'.join(l for l in SOURCE.splitlines() if l.startswith('static constexpr uint32_t kInvAck'))

PRELUDE = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <initializer_list>
using SInt32 = int32_t;
using UInt32 = uint32_t;
using IOOptionBits = uint32_t;
using IOReturn = int;
using IOByteCount = uint64_t;
using addr64_t = uint64_t;
constexpr int kIOReturnSuccess=0, kIOReturnNotReady=1, kIOReturnTimeout=2,
 kIOReturnBadArgument=3, kIOReturnNotFound=4, kIOReturnNoResources=5, kIOReturnNoMemory=6, kIOReturnVMError=7,
 kIOReturnBusy=8, kIOReturnUnsupported=9;
#define PHX_AMDGPU_VA_OP_MAP     1u
#define PHX_AMDGPU_VA_OP_UNMAP   2u
#define PHX_AMDGPU_VA_OP_CLEAR   3u
#define PHX_AMDGPU_VA_OP_REPLACE 4u
PAGE_FLAGS
struct phxn_gem_va {
    uint32_t handle, _pad, operation, flags;
    uint64_t va_address, offset_in_bo, map_size;
    uint64_t vm_timeline_point;
    uint32_t vm_timeline_syncobj_out, num_syncobj_handles;
    uint64_t input_fence_syncobj_handles;
};
static volatile int32_t gMemRefMaps;
static void memRefused(volatile int32_t *c, const char*, uint64_t) { ++*c; }
VA_HELPERS
constexpr int IOPMAckImplied=0;
constexpr uint32_t PHXN_MAX_BOS=8, PHXN_PLACED_HI_POOL=1;
constexpr int kMaxMaps=8;
constexpr uint32_t kFirstUserVmid=8, kRegInvEng17Req=1, kRegInvEng17Ack=2, kFltEvHang=100, kFltEvAdopt=7;
constexpr uint32_t kFltEvPower=6;
constexpr uint32_t kNumUserVmids=8, kRegCtx0BaseLo=3, kRegCtx0Cntl=4, kRegCtx0StartLo=5, kRegCtx0EndLo=6;
constexpr uint64_t kPtAddrMask=0xfffff000;
PTE_CONSTS
constexpr int kIOMemoryMapperNone=0;
static volatile SInt32 gDmaUnsafe, gTlbTimeouts, gMemQuarantined, gMemCloseBusy, gMemDeferred;
static volatile SInt32 gMemQuarantineTotal, gMemReclaimed;
static volatile SInt32 gGpuFreezes, gGpuResumes;
static volatile SInt32 gVmFaultMode;   // orch-109: setPowerState marks the fault setup unverified
volatile SInt32 gMemDeadMaps, gMemDeadTotal, gMemMapWaits, gMemMapRefused;
static bool gWdtSuspended;
static uint64_t gAliveNs;
static void wdtStop(const char*){}
class IOService {};
static constexpr uint32_t kTlbTimeoutUs = 100000;
ACK_CONSTS
static volatile SInt32 gTlbSlowAcks, gTlbMaxUs, gFenceRejects;
static uint64_t timeNs, readCostNs;
static uint64_t fltNs() { return timeNs; }
static int sleeps, delays, regWrites, tlbRequests, releases, completes, failures, metadataFrees;
static int gpuDepth, clientDepth;
static uint64_t uncharged;
static void (*sleepHook)() = nullptr;
static void (*unlockHook)() = nullptr;
static void (*releaseHook)() = nullptr;
void IOSleep(int) { ++sleeps; if(sleepHook) sleepHook(); }
void IODelay(int us) { ++delays; timeNs += uint64_t(us) * 1000; }
void IOLockLock(void *p) {
 if(p==reinterpret_cast<void*>(1)){assert(!gpuDepth);++gpuDepth;}
 if(p==reinterpret_cast<void*>(2)){assert(!gpuDepth&&!clientDepth);++clientDepth;}
}
void IOLockUnlock(void *p) {
 if(p==reinterpret_cast<void*>(1)){
  assert(gpuDepth==1);--gpuDepth;
  if(unlockHook){auto h=unlockHook;unlockHook=nullptr;h();}
 }
 if(p==reinterpret_cast<void*>(2)){assert(clientDepth==1);--clientDepth;}
}
void IOLockFree(void*) {}
void IOLockWakeup(void*,void*,bool) {assert(gpuDepth==1);}
void IOFree(void *p, size_t) {assert(!gpuDepth);++metadataFrees;std::free(p);}
void flushLine(void*) {}
FENCE_EVENTS
static int rejectEvents[2];
void fltEvent(uint32_t type,uint32_t a,uint64_t,uint64_t) {
 if(type==kFltEvFenceReject){assert((a&0xff)<2);++rejectEvents[a&0xff];}
}
unsigned fltBegin(uint32_t,uint32_t) {return 0;}
void fltEnd(unsigned) {}
void IOLog(const char*, ...) {}
void memUncharge(uint64_t n) { uncharged+=n; }
int OSIncrementAtomic(volatile SInt32 *p) { return ++*p; }
int OSDecrementAtomic(volatile SInt32 *p) { return --*p; }
bool OSCompareAndSwap(int old, int n, volatile SInt32 *p) { if(*p!=old)return false;*p=n;return true; }
struct IOMemoryDescriptor {
 uint8_t bytes[4096]{};
 int failAt=-1;
 addr64_t base=0x100000;
 void *getBytesNoCopy() { return bytes; }
 addr64_t getPhysicalSegment(uint64_t off, IOByteCount *len, int) {
   *len=4096; return int(off/4096)==failAt ? 0 : base+off;
 }
 int completed=0,released=0,reads=0;
 void retain() {}
 // the reclaim probe must read before completion/release, outside gpuLock
 IOByteCount readBytes(uint64_t off, void *out, IOByteCount n) {
   assert(!gpuDepth&&!completed&&!released);++reads;
   if(off>=sizeof bytes)return 0;if(n>sizeof bytes-off)n=sizeof bytes-off;std::memcpy(out,bytes+off,n);return n;
 }
 void complete() { assert(!gpuDepth);++completed;++completes; }
 void release() { assert(!gpuDepth);if(releaseHook)releaseHook();++released;++releases; }
};
using IOBufferMemoryDescriptor=IOMemoryDescriptor;
SHARED_MEMORY_TYPES
static constexpr uint32_t kPhxMaxZombies=2;
RECLAIM_PROBE_STATE
static volatile SInt32 gReclaimProbeHits, gReclaimProbeSlots, gReclaimProbeGood;
RECLAIM_PROBE
RELEASE_HELD_MEMORY
struct IOExternalMethodArguments { uint64_t scalarInput[1]; const void *structureInput=nullptr; };
bool shape(IOExternalMethodArguments*,int,int,int,int) { return true; }
class PhxBringup {
public:
 static constexpr uint32_t kPtChunks=1, kPtChunkPages=1, kMaxCtx=2;
 struct VmCtx { IOBufferMemoryDescriptor *chunk[1]{}; uint32_t used=1; bool busy=true,quarantined=false,tlbDirty=false; uint32_t hw=8,pages=1; uint64_t phys=0x100000; PhxHeldMemory held{}; };
 struct HwVmid { uint32_t ctx=0; uint64_t lastSeq=0,lastUse=0; } hwv[8];
 VmCtx vm[2];
 uint64_t hwTick=0;
 PhxBringup() {hwv[0].ctx=1;vm[1].busy=false;vm[1].hw=0;}
 ~PhxBringup(){for(auto &c:vm){std::free(c.held.bos);std::free(c.held.zombies);}}
 struct FakeMap {
  uint64_t *words=new uint64_t[8192]{};
  ~FakeMap(){delete[] words;}
  uint64_t getLength() const {return 8192*sizeof(uint64_t);}
  uintptr_t getVirtualAddress() const {return reinterpret_cast<uintptr_t>(words);}
 } aperture,doorbells;
 FakeMap *fbAper=&aperture,*doorbellMap=&doorbells;
 bool mmio=true;uint64_t fbMcBase=0x8000000000ull,fbAperLen=65536;
 void *gpuLock=reinterpret_cast<void*>(1);
 uint64_t done=0, ptes[8]{};
 // orch-115 late-write trap: what the client offers it (the trap itself: test_late_trap.py)
 bool trapTakes=false;unsigned trapOffers=0;uint64_t trapOfferedSize=0;
 uint32_t trapHandle=0;
 bool lateTrapTake(IOMemoryDescriptor*,uint8_t *kva,uint64_t size,int,uint32_t handle){assert(kva&&!gpuDepth);++trapOffers;trapOfferedSize+=size;trapHandle=handle;return trapTakes;}
 bool ready=true, ack=true,isSleeping=false,suspended=false;
 enum : uint32_t {kFaultUnverified=0};uint32_t faultMode=1;
 bool pmResync=false,gfxOffAllowed=false,gfxPgOn=false;
 char resumeEvent=0;
 void *gfxLock=nullptr;
 uint64_t gSeq=10,retiredAtSleep=0;
 mutable int fenceReads=0;
 int ackDelay=0, ackReads=0;
 uint64_t ackAtNs=0;
 uint32_t ackMask=1u<<8;
 uint32_t lastRequest=0;
 const uint32_t *ackScript=nullptr;   // one value per reading, then ackMask
 int ackScriptLen=0;
 bool dmaSafe() const {return __atomic_load_n(&gDmaUnsafe,__ATOMIC_ACQUIRE)==0;}
 bool gpuParked() const {return suspended||isSleeping;}
 bool gpuReady() const {return ready;}
 bool gpuReadyLocked() const {assert(gpuDepth==1);return ready;}
 int published=-1;   // what debug.phx_gpu_state last saw (queue bits as one: both queues follow `ready` here)
 QUEUE_TYPE
 GpuQueue gq[2]{};
 void publishGpuStateLocked() {published=(ready?3:0)|(isSleeping?4:0)|(suspended?8:0);}
 bool realFence=false;   // retire through the driver's own fence reading and history walk, not `done`
 QUEUE_FENCE_DECL
 uint64_t realRetiredLocked() const;
 uint64_t gpuRetired() const {++fenceReads;if(realFence)return realRetiredLocked();return suspended?retiredAtSleep:done;}
 uint64_t gpuRetiredLocked() const {assert(gpuDepth==1);return gpuRetired();}
 VM_CTX_METHOD
 uint32_t hwVmidCtx(uint32_t id) {return hwv[id-8].ctx;}
 uint32_t rreg(uint32_t) {++ackReads;timeNs+=readCostNs;if(ackReads<=ackScriptLen)return ackScript[ackReads-1];
  return ack && ackReads>ackDelay && timeNs>=ackAtNs ? ackMask : 0;}
 void wreg(uint32_t reg,uint32_t v) {++regWrites;if(reg==kRegInvEng17Req){++tlbRequests;lastRequest=v;}}
 void hdpFlush() {assert(gpuDepth==1);}
 void vmFaultSetup() {assert(gpuDepth==1);}
 uint64_t *vmPte(VmCtx&,uint64_t va,bool) {return &ptes[(va/4096)%8];}
 struct GfxGuard {explicit GfxGuard(const PhxBringup*){}};
 uint64_t ptTablePhys(VmCtx&,uint32_t) {return 0x100000;}
 uint32_t vmidAlloc();
 uint32_t vmBind(uint32_t);
 bool hasQuarantinedVm() const;
 bool clearVmLocked(VmCtx &);
 bool holdVmMemory(uint32_t,uint64_t,int,PhxBo *&,PhxZombie *&,uint32_t &);
 bool reapQuarantined(bool preparingSleep=false);
 IOReturn setPowerState(unsigned long,IOService*);
 IOReturn adoptQueue(const uint64_t[6]);
 void failDma(uint32_t,const char*);
 bool vmFlushTlb(uint32_t);
 bool vmidFree(uint32_t,uint64_t);
 VM_MAP_DECL
 IOReturn vmUnmap(uint32_t,uint64_t,uint64_t);
 void releaseSession() {}
};
class IOUserClient {public: void free() {} };
class IOAccelPhxNativeClient : public IOUserClient {
public:
 using Bo=PhxBo;
 struct Map {bool used=false;uint32_t handle=0;uint64_t va=0,size=0,off=0;uint32_t flags=0;bool dead=false;uint64_t deadSeq=0;};
 using Zombie=PhxZombie;
 static constexpr uint32_t kMaxZombies=kPhxMaxZombies;
 Bo *bos=static_cast<Bo*>(std::calloc(PHXN_MAX_BOS,sizeof(Bo)));
 Map *maps=static_cast<Map*>(std::calloc(kMaxMaps,sizeof(Map)));
 Zombie *zombies=static_cast<Zombie*>(std::calloc(kMaxZombies,sizeof(Zombie)));
 uint32_t nZombies=0,vmid=1,nDead=0;
 PhxBringup *owner;
 bool closing=false,quarantined=false,sessionClaimed=false;
 void *lock=reinterpret_cast<void*>(2);
 int pid=1;const char*pname="test";
 uint64_t lastSeq=10,hostUsed=4096,gttUsed=0,hiUsed=0,visUsed=0;
 explicit IOAccelPhxNativeClient(PhxBringup *p):owner(p){}
 ~IOAccelPhxNativeClient(){std::free(bos);std::free(maps);std::free(zombies);}
 Bo *findBo(uint32_t h);
 IOReturn clientMemoryForType(UInt32,IOOptionBits*,IOMemoryDescriptor**);
 void terminate() {}
 void freeAll();
 void closeVm();
 void free();
 IOReturn clientClose();
 IOReturn doBoFree(IOExternalMethodArguments*);
 bool boUnmapAll(uint32_t);
 void reapZombies(bool);
 void boRelease(Bo&,uint32_t);
 IOReturn doGemVa(IOExternalMethodArguments*);
 bool ensureVmid() {return vmid!=0;}
 bool reapDeadMaps(uint64_t);
 bool waitRetired(uint64_t);
 void dropDeadCount();
};
void phxClientRegister(IOAccelPhxNativeClient*,bool) {}
void reset() {
 gDmaUnsafe=gTlbTimeouts=gMemQuarantined=gMemCloseBusy=gMemDeferred=0;
 gMemQuarantineTotal=gMemReclaimed=0;gGpuFreezes=gGpuResumes=0;
 gMemDeadMaps=gMemDeadTotal=gMemMapWaits=gMemMapRefused=0;
 sleeps=delays=regWrites=tlbRequests=releases=completes=failures=0;uncharged=0;sleepHook=nullptr;
 timeNs=readCostNs=0;gTlbSlowAcks=gTlbMaxUs=0;
 assert(!gpuDepth&&!clientDepth);metadataFrees=0;unlockHook=nullptr;releaseHook=nullptr;
 gWdtSuspended=false;gAliveNs=42;gFenceRejects=0;
 rejectEvents[0]=rejectEvents[1]=0;gFenceRejectLogged[0]=gFenceRejectLogged[1]=0;
}
'''

TESTS = r'''
static PhxBringup *interleavedProvider;
static void reapOnHandoff() {
 if(interleavedProvider->vm[0].held.active) {
  interleavedProvider->done=10;
  assert(interleavedProvider->reapQuarantined());
  assert(interleavedProvider->vmidAlloc()==1); // reuse before old clientClose returns
 } else unlockHook=reapOnHandoff;
}
static void checkReleaseProof() {
 assert(!interleavedProvider->vm[0].busy&&!interleavedProvider->vm[0].held.active);
 assert(interleavedProvider->hwv[0].ctx==0&&interleavedProvider->ackReads>0);
}
static IOReturn adopt(PhxBringup &p,unsigned qi) {
 const uint64_t base=qi?0x8000:0x1000;
 const uint64_t in[6]={base,256,base+0x1000,qi*8ull,0,(base+0x2000)|qi};
 return p.adoptQueue(in);
}
static void setFence(PhxBringup &p,unsigned qi,uint64_t v) {
 auto *f=reinterpret_cast<volatile uint32_t*>(p.fbAper->getVirtualAddress()+p.gq[qi].fenceOff);
 f[0]=uint32_t(v);f[1]=uint32_t(v>>32);
}
static void push(PhxBringup &p,unsigned qi,uint64_t seq) {
 auto &q=p.gq[qi];q.fseq[q.tail&63]=seq;q.tail=q.tail+1;if(seq>p.gSeq)p.gSeq=seq;
}
static uint64_t retired(PhxBringup &p) {
 IOLockLock(p.gpuLock);const uint64_t r=p.gpuRetiredLocked();IOLockUnlock(p.gpuLock);return r;
}
static IOReturn gemVa(IOAccelPhxNativeClient &c,uint32_t op,uint32_t flags,uint64_t va,uint64_t size=4096,uint64_t off=0,uint32_t h=1) {
 phxn_gem_va v{};v.handle=h;v.operation=op;v.flags=flags;v.va_address=va;v.map_size=size;v.offset_in_bo=off;
 IOExternalMethodArguments a{};a.structureInput=&v;return c.doGemVa(&a);
}
static uint32_t bind(PhxBringup &p, uint32_t handle=1) {
 IOLockLock(p.gpuLock);const uint32_t id=p.vmBind(handle);IOLockUnlock(p.gpuLock);return id;
}
int main() {
 int cases=0;
 {reset();PhxBringup p;assert(p.vmFlushTlb(8));assert(!gDmaUnsafe&&regWrites==1);++cases;}
 {reset();PhxBringup p;p.ackDelay=7;assert(p.vmFlushTlb(8));assert(delays==7&&!gTlbTimeouts);++cases;}
 {reset();PhxBringup p;p.ack=false;assert(!p.vmFlushTlb(8));assert(gDmaUnsafe&&gTlbTimeouts==1&&timeNs==100000000&&delays==100000);
  p.ack=true;assert(!p.vmFlushTlb(8));assert(regWrites==1);++cases;}
 {reset();PhxBringup p;p.ackAtNs=5000000;assert(p.vmFlushTlb(8));
  assert(!gDmaUnsafe&&!gTlbTimeouts&&gTlbSlowAcks==1&&gTlbMaxUs==5000);++cases;}
 {reset();PhxBringup p;p.ackAtNs=99999000;assert(p.vmFlushTlb(8));
  assert(!gDmaUnsafe&&gTlbSlowAcks==1&&gTlbMaxUs==99999);++cases;}
 {reset();PhxBringup p;p.ackAtNs=100001000;assert(!p.vmFlushTlb(8));
  assert(gDmaUnsafe&&gTlbTimeouts==1&&gTlbSlowAcks==0&&gTlbMaxUs==100000);++cases;}
 {reset();PhxBringup p;p.ack=false;readCostNs=10000;assert(!p.vmFlushTlb(8));
  assert(timeNs>=100000000&&timeNs<=100011000&&delays<10000&&gTlbTimeouts==1);++cases;}
 {reset();PhxBringup p;assert(!p.vmFlushTlb(9));
  assert(gDmaUnsafe&&gTlbTimeouts==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor page;p.vm[0].chunk[0]=&page;p.done=10;
  assert(p.vmidFree(1,10));assert(!p.vm[0].busy&&p.hwv[0].ctx==0&&!gDmaUnsafe);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor page;page.bytes[0]=77;p.vm[0].chunk[0]=&page;
  assert(!p.vmidFree(1,10));assert(sleeps==2000&&!gDmaUnsafe&&p.vm[0].quarantined&&p.vm[0].busy&&p.hwv[0].ctx==1);
  assert(page.bytes[0]==77&&regWrites==0&&releases==0);++cases;}
 {reset();PhxBringup p;p.done=10;p.ack=false;assert(!p.vmidFree(1,10));
  assert(p.vm[0].busy&&p.hwv[0].ctx==1&&gDmaUnsafe);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);p.done=10;
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();
  assert(c.closing&&!c.quarantined&&!p.vm[0].busy&&releases==1&&completes==1&&uncharged==4096);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();c.freeAll();
  assert(c.quarantined&&gMemQuarantined==1&&p.vm[0].busy&&releases==0&&completes==0&&uncharged==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);p.done=10;p.ack=false;
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();
  assert(c.quarantined&&gTlbTimeouts==1&&releases==0&&uncharged==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.zombies[0]={&md,4096,10,true};c.nZombies=1;c.reapZombies(false);
  assert(c.nZombies==1&&releases==0);p.done=10;c.reapZombies(false);
  assert(c.nZombies==0&&releases==1&&completes==1&&uncharged==4096);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);p.ready=false;
  c.zombies[0]={&md,4096,10,true};c.nZombies=1;c.reapZombies(false);
  assert(c.nZombies==1&&releases==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);p.done=10;gDmaUnsafe=1;
  c.zombies[0]={&md,4096,10,true};c.nZombies=1;c.reapZombies(true);
  assert(c.nZombies==1&&releases==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  c.bos[1]={&md,4096,0,0,nullptr,true};c.maps[0]={true,1,4096,4096};
  c.nZombies=2;c.zombies[0]={&md,4096,10,true};c.zombies[1]={&md,4096,10,true};
  assert(c.doBoFree(&a)==kIOReturnNoResources);assert(c.bos[1].md==&md&&c.maps[0].used&&c.hostUsed==4096);
  assert(c.nZombies==2&&releases==0&&uncharged==0&&regWrites==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  p.ack=false;p.done=10;c.bos[1]={&md,4096,0,0,nullptr,true};c.maps[0]={true,1,4096,4096};
  assert(c.doBoFree(&a)==kIOReturnTimeout);   // retired: unmapped at once, and the failed flush keeps everything
  assert(c.bos[1].md==&md&&c.maps[0].used&&c.hostUsed==4096);
  assert(gDmaUnsafe&&releases==0&&uncharged==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  c.bos[1]={&md,4096,0,0,nullptr,true};c.maps[0]={true,1,4096,4096};
  assert(c.doBoFree(&a)==kIOReturnSuccess);assert(!c.bos[1].md&&c.maps[0].used&&c.maps[0].dead&&c.nZombies==1);
  assert(releases==0&&completes==0&&uncharged==0);p.done=10;c.reapZombies(false);assert(releases==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;md.failAt=1;
  assert(p.vmMap(1,4096,&md,0,8192)==kIOReturnVMError);assert(p.ptes[1]==0&&p.ptes[2]==0&&!gDmaUnsafe);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;
  assert(p.vmMap(1,4096,&md,0,8192)==0);assert(p.ptes[1]&&p.ptes[2]);
  assert(p.vmUnmap(1,4096,8192)==0);assert(!p.ptes[1]&&!p.ptes[2]);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;p.ack=false;
  assert(p.vmMap(1,4096,&md,0,4096)==kIOReturnTimeout);assert(gDmaUnsafe);
  assert(p.vmUnmap(1,4096,4096)==kIOReturnNotReady);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.free();
  assert(c.quarantined&&p.vm[0].busy&&releases==0&&completes==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);p.ready=false;p.done=10;
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();
  assert(c.quarantined&&gDmaUnsafe&&releases==0);++cases;}
 {reset();PhxBringup p;p.ackMask=0xff00;assert(!p.vmidFree(1,10));
  assert(p.hasQuarantinedVm()&&!p.vmCtx(1)&&!bind(p,1)&&!gDmaUnsafe);
  assert(p.vmidAlloc()==2);assert(bind(p,2)==9);assert(p.hwv[0].ctx==1&&p.vm[0].hw==8);
  IOMemoryDescriptor md;assert(p.vmMap(2,4096,&md,0,4096)==kIOReturnSuccess);
  assert(p.vmMap(1,4096,&md,0,4096)==kIOReturnNotReady);
  assert(p.vmUnmap(1,4096,4096)==kIOReturnNotReady);++cases;}
 {reset();PhxBringup p;assert(!p.vmidFree(1,10));p.done=100;
  assert(!p.vmidFree(1,10)&&p.hasQuarantinedVm()&&p.vm[0].busy&&!gDmaUnsafe);
  p.vm[1].busy=true;p.vm[1].hw=0;p.ackMask=0xff00;
  for(auto &h:p.hwv){h.ctx=1;h.lastSeq=0;}
  assert(!bind(p,2));assert(p.vm[0].hw==8&&p.hwv[0].ctx==1);++cases;}
 {reset();PhxBringup p;assert(!p.vmidFree(1,10));p.ackMask=0xff00;
  assert(p.vmidAlloc()==2);assert(bind(p,2)==9);p.done=20;
  assert(p.vmidFree(2,20));assert(!gDmaUnsafe&&!p.vm[1].busy&&p.vm[0].quarantined);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md,z;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.zombies[0]={&z,4096,10,true};c.nZombies=1;
  c.clientClose();c.free();assert(!gDmaUnsafe&&gMemQuarantined==1&&releases==0&&completes==0);
  assert(p.hasQuarantinedVm());++cases;}
 {reset();PhxBringup p;const uint64_t q[6]={0x1000,256,0x2000,0,0,0x3000};
  assert(p.adoptQueue(q)==kIOReturnSuccess);assert(!p.vmidFree(1,10));
  assert(p.adoptQueue(q)==kIOReturnNotReady);p.done=100;
  assert(p.adoptQueue(q)==kIOReturnNotReady&&!gDmaUnsafe);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor host,normal,z;
  auto *c=new IOAccelPhxNativeClient(&p);
  c->bos[1]={&host,4096,0,0,nullptr,true};c->bos[2]={&normal,8192,0,0,nullptr,false};
  c->zombies[0]={&z,4096,10,true};c->nZombies=1;
  auto *bos=c->bos;auto *zombies=c->zombies;
  c->clientClose();assert(!c->bos&&!c->zombies&&!c->nZombies);
  assert(p.vm[0].held.bos==bos&&p.vm[0].held.zombies==zombies&&p.vm[0].held.nZombies==1);
  c->free();delete c;assert(releases==0&&metadataFrees==1&&gMemQuarantined==1&&gMemQuarantineTotal==1);
  p.done=10;interleavedProvider=&p;releaseHook=checkReleaseProof;
  assert(p.reapQuarantined());releaseHook=nullptr;
  assert(host.released==1&&normal.released==1&&z.released==1&&completes==2&&uncharged==16384);
  assert(metadataFrees==3&&gMemQuarantined==0&&gMemReclaimed==1&&!p.hasQuarantinedVm());
  assert(p.vmidAlloc()==1);assert(bind(p,1)==8);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md,page;IOAccelPhxNativeClient c(&p);
  page.bytes[0]=77;p.vm[0].chunk[0]=&page;c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();
  assert(!p.reapQuarantined());assert(page.bytes[0]==77&&regWrites==0&&metadataFrees==0&&releases==0);
  p.done=9;assert(!p.reapQuarantined());p.done=10;assert(p.reapQuarantined());
  assert(page.bytes[0]==0&&md.released==1&&gMemQuarantined==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();p.done=10;p.ack=false;
  assert(!p.reapQuarantined());assert(gDmaUnsafe&&gTlbTimeouts==1&&p.vm[0].held.active&&p.vm[0].busy);
  assert(gMemQuarantined==1&&!gMemReclaimed&&releases==0&&completes==0&&metadataFrees==0);
  int writes=regWrites;p.ack=true;assert(!p.reapQuarantined()&&regWrites==writes);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();p.done=10;gDmaUnsafe=1;
  int reads=p.fenceReads;assert(!p.reapQuarantined());
  assert(p.fenceReads==reads&&regWrites==0&&releases==0&&p.vm[0].held.active);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p);c.clientClose();p.ready=false;p.done=100;
  int reads=p.fenceReads;assert(!p.reapQuarantined());
  assert(!gDmaUnsafe&&p.fenceReads==reads&&regWrites==0&&p.vm[0].held.active);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p);c.clientClose();p.done=100;p.isSleeping=true;
  int reads=p.fenceReads;assert(!p.reapQuarantined()&&p.fenceReads==reads&&regWrites==0);
  assert(p.reapQuarantined(true));assert(!gMemQuarantined&&gMemReclaimed==1);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p);c.clientClose();p.done=100;p.suspended=true;
  int reads=p.fenceReads;assert(!p.reapQuarantined()&&!p.reapQuarantined(true));
  assert(p.fenceReads==reads&&regWrites==0&&gMemQuarantined==1);
  const uint64_t q[6]={0x1000,256,0x2000,0,0,0x3000};
  assert(p.adoptQueue(q)==kIOReturnNotReady);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p);p.isSleeping=true;p.done=0;
  c.clientClose();assert(!gDmaUnsafe&&gMemQuarantined==1&&sleeps==0&&regWrites==0);
  assert(!p.reapQuarantined());p.done=10;assert(p.reapQuarantined(true));++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);p.isSleeping=true;p.done=10;
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();
  assert(!c.quarantined&&!gMemQuarantined&&!gMemQuarantineTotal&&sleeps==0&&md.released==1);
  assert(regWrites==1&&!p.vm[0].busy);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p);p.suspended=true;p.done=10;
  c.clientClose();assert(!gDmaUnsafe&&gMemQuarantined==1&&sleeps==0&&regWrites==0);
  assert(!p.reapQuarantined());++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;auto *c=new IOAccelPhxNativeClient(&p);
  c->bos[1]={&md,4096,0,0,nullptr,true};c->free();delete c;
  assert(gMemQuarantined==1&&p.vm[0].held.active&&releases==0);
  p.done=10;assert(p.reapQuarantined());assert(md.completed==1&&md.released==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();c.clientClose();
  assert(gMemQuarantined==1&&gMemQuarantineTotal==1);p.done=10;assert(p.reapQuarantined());
  c.freeAll();assert(!p.reapQuarantined());c.free();
  assert(releases==1&&uncharged==4096&&gMemQuarantined==0&&gMemReclaimed==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};interleavedProvider=&p;
  sleepHook=[](){interleavedProvider->done=10;};c.clientClose();
  assert(!gMemQuarantined&&!gMemQuarantineTotal&&!p.vm[0].busy&&releases==1&&sleeps==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};assert(!p.vmidFree(1,10));p.done=10;
  assert(!p.reapQuarantined()&&p.vm[0].busy&&regWrites==0);
  c.clientClose();assert(p.reapQuarantined()&&releases==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};interleavedProvider=&p;unlockHook=reapOnHandoff;
  c.clientClose();assert(!c.bos&&!c.zombies&&c.vmid==0&&c.quarantined);
  assert(gMemQuarantined==0&&gMemQuarantineTotal==1&&gMemReclaimed==1&&md.released==1);
  assert(p.vm[0].busy&&!p.vm[0].quarantined);c.free();assert(md.released==1);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p),second(&p);c.clientClose();
  auto *original=p.vm[0].held.bos;auto *other=second.bos;
  assert(!p.holdVmMemory(1,10,2,second.bos,second.zombies,second.nZombies));
  assert(gDmaUnsafe&&p.vm[0].held.bos==original&&second.bos==other&&gMemQuarantined==1);++cases;}
 {reset();PhxBringup p;assert(!p.reapQuarantined());assert(!p.fenceReads&&!regWrites);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  p.vm[0].hw=0;p.hwv[0].ctx=0;c.lastSeq=0;
  c.bos[1]={&md,4096,0,0,nullptr,true};
  assert(p.holdVmMemory(1,0,1,c.bos,c.zombies,c.nZombies));c.vmid=0;c.quarantined=true;
  assert(p.reapQuarantined()&&regWrites==0&&md.released==1);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p),second(&p);
  second.vmid=2;p.vm[1].busy=true;p.vm[1].hw=9;p.hwv[1].ctx=2;p.ackMask=0xff00;
  c.clientClose();second.clientClose();assert(gMemQuarantined==2);p.done=100;
  assert(p.reapQuarantined()&&gMemQuarantined==1&&p.vm[1].held.active);
  assert(p.reapQuarantined()&&gMemQuarantined==0&&gMemReclaimed==2);
  assert(!p.reapQuarantined()&&!p.hasQuarantinedVm());++cases;}
 {reset();PhxBringup p;p.vm[0].busy=false;p.hwv[0].ctx=0;p.ackMask=0xff00;
  for(int i=0;i<20;i++) {
   IOAccelPhxNativeClient c(&p);IOMemoryDescriptor md;
   c.vmid=p.vmidAlloc();assert(c.vmid==1&&bind(p,c.vmid)==8);p.done=0;
   c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();assert(gMemQuarantined==1);
   p.done=10;assert(p.reapQuarantined());assert(md.released==1&&gMemQuarantined==0);
  }
  assert(gMemQuarantineTotal==20&&gMemReclaimed==20&&releases==20&&uncharged==20*4096);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p);c.clientClose();p.done=10;p.ackAtNs=5000000;
  assert(p.reapQuarantined()&&gTlbSlowAcks==1&&gTlbMaxUs==5000&&!gDmaUnsafe);++cases;}
 {reset();PhxBringup p;IOAccelPhxNativeClient c(&p);c.clientClose();p.done=10;
  const uint64_t q[6]={0x1000,256,0x2000,0,0,0x3000};
  assert(p.adoptQueue(q)==kIOReturnNotReady);assert(p.reapQuarantined());
  assert(p.adoptQueue(q)==kIOReturnSuccess);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();p.done=10;
  assert(p.setPowerState(0,nullptr)==IOPMAckImplied);
  assert(p.isSleeping&&p.suspended&&p.retiredAtSleep==10&&gWdtSuspended);
  assert(md.released==1&&!p.hasQuarantinedVm()&&gMemQuarantined==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();interleavedProvider=&p;sleeps=0;
  sleepHook=[](){interleavedProvider->done=10;};p.setPowerState(0,nullptr);
  assert(sleeps==1&&p.suspended&&md.released==1&&gMemReclaimed==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();p.setPowerState(0,nullptr);
  assert(p.suspended&&p.isSleeping&&gMemQuarantined==1&&releases==0&&regWrites==0);
  assert(p.published==(3|4|8)&&gGpuFreezes==1);
  p.done=100;p.setPowerState(1,nullptr);
  assert(!p.isSleeping&&p.suspended&&!gWdtSuspended&&gAliveNs==0&&p.pmResync);
  // B-45: after a wake without re-adoption the exported state still says "held", not "running"
  assert(p.published==(3|8)&&gGpuResumes==0);
  assert(!p.reapQuarantined()&&!p.reapQuarantined(true)&&releases==0);
  const uint64_t q[6]={0x1000,256,0x2000,0,0,0x3000};assert(p.adoptQueue(q)==kIOReturnNotReady);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();IOOptionBits options=0;IOMemoryDescriptor *out=nullptr;
  assert(!c.findBo(1));assert(c.clientMemoryForType(1,&options,&out)==kIOReturnNotReady&&!out);
  p.done=10;assert(p.reapQuarantined());assert(c.clientMemoryForType(1,&options,&out)==kIOReturnNotReady);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);p.vm[0].busy=false;
  c.bos[1]={&md,4096,0,0,nullptr,true};c.clientClose();
  assert(gDmaUnsafe&&c.quarantined&&gMemQuarantined==1&&md.released==0&&regWrites==0);++cases;}
 // debug.phx_reclaim_probe: off reads nothing; on reads only a marked buffer, before release, outside gpuLock
 for(int mode=0;mode<5;mode++){reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  const uint32_t count=15,expected=7,declared=mode==4?16:count;   // 16 slots would need 4352 of 4096 bytes
  if(mode!=2)std::memcpy(md.bytes,kReclaimMarker,16);
  std::memcpy(md.bytes+16,&declared,4);std::memcpy(md.bytes+20,&expected,4);
  for(uint32_t i=0;i<count;i++){const uint32_t v=mode==3&&i==5?6:expected;std::memcpy(md.bytes+256*(i+1),&v,4);}
  gReclaimProbe=mode?1:0;gReclaimProbeHits=gReclaimProbeSlots=gReclaimProbeGood=0;
  c.bos[1]={&md,4096,0,0,nullptr,false};c.clientClose();
  assert(gMemQuarantined==1&&md.reads==0&&md.released==0);
  p.done=10;assert(p.reapQuarantined()&&md.released==1&&gMemReclaimed==1);
  if(mode==0)assert(md.reads==0&&gReclaimProbeHits==0);
  if(mode==1)assert(md.reads==16&&gReclaimProbeHits==1&&gReclaimProbeSlots==15&&gReclaimProbeGood==15);
  if(mode==2)assert(md.reads==1&&gReclaimProbeHits==0);
  if(mode==3)assert(gReclaimProbeHits==1&&gReclaimProbeSlots==15&&gReclaimProbeGood==14);
  if(mode==4)assert(md.reads==1&&gReclaimProbeHits==0);
  gReclaimProbe=0;++cases;}
 // ---- B-49: a mapping the client drops while its work is in flight keeps its page table entries until that work
 // retires (amdgpu orders the PTE clear after the BO's fences). b62 cleared them at once: the GPU's next write there
 // was a mapping-error fault (E9: CB write, VMID 8) and the ring never moved again.
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  c.bos[1]={&md,4096,2,0,nullptr,false};c.gttUsed=4096;c.maps[0]={true,1,4096,4096};
  assert(p.vmMap(1,4096,&md,0,4096)==0);const uint64_t pte=p.ptes[1];assert(pte);
  p.done=0;c.lastSeq=10;
  assert(c.doBoFree(&a)==kIOReturnSuccess);
  assert(p.ptes[1]==pte);                       // FREE in flight: the entry stays
  assert(!c.bos[1].md&&c.nZombies==1&&releases==0&&c.gttUsed==0);
  p.done=9;c.reapZombies(false);assert(p.ptes[1]==pte&&releases==0);
  interleavedProvider=&p;releaseHook=[](){assert(interleavedProvider->ptes[1]==0);};   // entry gone before the pages
  p.done=10;c.reapZombies(false);releaseHook=nullptr;
  assert(p.ptes[1]==0&&releases==1&&c.nZombies==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor m1,m2;m2.base=0x200000;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&m1,4096,2,0,nullptr,false};c.bos[2]={&m2,4096,2,0,nullptr,false};
  phxn_gem_va v{};v.handle=1;v.operation=PHX_AMDGPU_VA_OP_MAP;v.va_address=0x11000;v.map_size=4096;
  IOExternalMethodArguments a{};a.structureInput=&v;
  assert(c.doGemVa(&a)==0);const uint64_t old=p.ptes[1];assert(old);
  c.lastSeq=10;p.done=0;
  v.operation=PHX_AMDGPU_VA_OP_UNMAP;assert(c.doGemVa(&a)==0);
  assert(p.ptes[1]==old);                       // UNMAP in flight: the entry stays
  v.handle=2;v.operation=PHX_AMDGPU_VA_OP_MAP;
  assert(c.doGemVa(&a)==kIOReturnBusy);         // never retires: the same VA is not handed to another BO
  assert(p.ptes[1]==old&&!gDmaUnsafe&&gMemMapWaits==1&&gMemMapRefused==1);
  interleavedProvider=&p;sleepHook=[](){interleavedProvider->done=10;};
  assert(c.doGemVa(&a)==0);sleepHook=nullptr;  // retires while the map waits: old entry removed, new one written
  assert(p.ptes[1]&&p.ptes[1]!=old&&gMemMapWaits==2&&gMemMapRefused==1&&gMemDeadMaps==0);
  v.operation=PHX_AMDGPU_VA_OP_UNMAP;assert(c.doGemVa(&a)==0);assert(p.ptes[1]==0);   // retired: at once
  ++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  c.bos[1]={&md,8192,2,0,nullptr,true};
  phxn_gem_va v{};v.handle=1;v.operation=PHX_AMDGPU_VA_OP_MAP;v.va_address=0x11000;v.map_size=4096;
  IOExternalMethodArguments g{};g.structureInput=&v;
  assert(c.doGemVa(&g)==0);v.va_address=0x13000;v.offset_in_bo=4096;assert(c.doGemVa(&g)==0);   // two mappings
  c.lastSeq=10;p.done=0;
  v.operation=PHX_AMDGPU_VA_OP_UNMAP;assert(c.doGemVa(&g)==0);   // one dropped in flight
  assert(c.doBoFree(&a)==0);assert(p.ptes[1]&&p.ptes[3]&&releases==0&&completes==0);
  p.done=10;c.reapZombies(false);
  assert(!p.ptes[1]&&!p.ptes[3]&&releases==1&&completes==1);   // both entries gone, pages released once
  c.reapZombies(false);assert(releases==1&&completes==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  c.bos[1]={&md,4096,2,0,nullptr,false};
  phxn_gem_va v{};v.handle=1;v.operation=PHX_AMDGPU_VA_OP_MAP;v.va_address=0x11000;v.map_size=4096;
  IOExternalMethodArguments g{};g.structureInput=&v;assert(c.doGemVa(&g)==0);
  c.lastSeq=10;p.done=0;v.operation=PHX_AMDGPU_VA_OP_UNMAP;assert(c.doGemVa(&g)==0);
  p.done=10;assert(c.doBoFree(&a)==0);             // freed after the work retired: entry first, then the pages
  assert(!p.ptes[1]&&releases==1&&c.nZombies==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  c.bos[1]={&md,4096,2,0,nullptr,false};c.maps[0]={true,1,4096,4096};
  assert(p.vmMap(1,4096,&md,0,4096)==0);c.lastSeq=10;p.done=0;
  assert(c.doBoFree(&a)==0);p.done=10;p.ack=false;c.reapZombies(false);   // the deferred TLB flush fails
  assert(gDmaUnsafe&&releases==0&&c.nZombies==1);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  c.bos[1]={&md,4096,2,0,nullptr,false};c.maps[0]={true,1,4096,4096};
  assert(p.vmMap(1,4096,&md,0,4096)==0);c.lastSeq=10;p.done=0;
  assert(c.doBoFree(&a)==0);c.clientClose();            // closed in flight: quarantine takes the held pages
  assert(c.quarantined&&releases==0&&p.ptes[1]);
  p.done=10;assert(p.reapQuarantined());assert(releases==1);c.free();assert(releases==1);++cases;}
 // Codex (b63 review): FREE in flight, the work retires, then the system sleeps. No TLB invalidation (MMIO) and no
 // release while parked; both after the queues are adopted again.
 for(int phase=0;phase<2;phase++){reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  IOExternalMethodArguments a{{1}};c.bos[1]={&md,4096,2,0,nullptr,false};c.maps[0]={true,1,4096,4096};
  assert(p.vmMap(1,4096,&md,0,4096)==0);const uint64_t pte=p.ptes[1];c.lastSeq=10;p.done=0;
  assert(c.doBoFree(&a)==0&&gMemDeadMaps==1&&gMemDeadTotal==1);p.done=10;
  if(phase==0){p.isSleeping=true;}else{p.isSleeping=true;p.suspended=true;p.retiredAtSleep=10;}
  const int writes=regWrites;c.reapZombies(false);
  assert(regWrites==writes&&releases==0&&p.ptes[1]==pte&&c.nZombies==1&&gMemDeadMaps==1);
  p.isSleeping=false;p.suspended=false;c.reapZombies(false);
  assert(p.ptes[1]==0&&releases==1&&gMemDeadMaps==0&&regWrites==writes+1);++cases;}
 // Parked and retired: an UNMAP is deferred, not refused, and its range is not reused while parked, even when it was
 // dropped before any submission (deadSeq 0).
 {reset();PhxBringup p;IOMemoryDescriptor m1,m2;m2.base=0x200000;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&m1,4096,2,0,nullptr,false};c.bos[2]={&m2,4096,2,0,nullptr,false};c.lastSeq=0;
  phxn_gem_va v{};v.handle=1;v.operation=PHX_AMDGPU_VA_OP_MAP;v.va_address=0x11000;v.map_size=4096;
  IOExternalMethodArguments g{};g.structureInput=&v;assert(c.doGemVa(&g)==0);const uint64_t old=p.ptes[1];
  p.isSleeping=true;p.suspended=true;const int writes=regWrites;
  v.operation=PHX_AMDGPU_VA_OP_UNMAP;assert(c.doGemVa(&g)==0);assert(p.ptes[1]==old&&regWrites==writes);
  v.handle=2;v.operation=PHX_AMDGPU_VA_OP_MAP;
  assert(c.doGemVa(&g)==kIOReturnNotReady);assert(p.ptes[1]==old&&regWrites==writes&&gMemMapRefused==1&&!sleeps);
  p.isSleeping=false;p.suspended=false;
  assert(c.doGemVa(&g)==0);assert(p.ptes[1]&&p.ptes[1]!=old&&gMemDeadMaps==0);++cases;}
 // the gauge of dead mappings drops with a closed client, quarantined or not
 for(int retired=0;retired<2;retired++){reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  IOExternalMethodArguments a{{1}};c.bos[1]={&md,4096,2,0,nullptr,false};c.maps[0]={true,1,4096,4096};
  assert(p.vmMap(1,4096,&md,0,4096)==0);c.lastSeq=10;p.done=0;assert(c.doBoFree(&a)==0&&gMemDeadMaps==1);
  p.done=retired?10:0;c.clientClose();assert(gMemDeadMaps==0&&c.quarantined==!retired);
  if(!retired){p.done=10;assert(p.reapQuarantined());}
  c.free();assert(releases==1);++cases;}
 // B-50 parked_map_then_adopt: MAP must work without MMIO during sleep entry, suspension, and wake before adoption.
 // Run the real adoption body in both orders; a half-adopted GPU cannot bind, and the first usable binding must ACK
 // a TLB invalidation before returning the VMID to gpuSubmit. A second use must not flush again.
 for(int phase=0;phase<3;phase++)for(unsigned first=0;first<2;first++){
  reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  p.gq[0].ready=p.gq[1].ready=true;p.done=10;c.bos[1]={&md,8192,2,0,nullptr,false};
  if(phase==0)p.isSleeping=true;else p.setPowerState(0,nullptr);
  if(phase==2)p.setPowerState(1,nullptr);
  phxn_gem_va v{};v.handle=1;v.operation=PHX_AMDGPU_VA_OP_MAP;v.va_address=0x11000;v.map_size=4096;
  IOExternalMethodArguments a{};a.structureInput=&v;
  assert(c.doGemVa(&a)==kIOReturnSuccess);
  assert(regWrites==0&&p.ackReads==0&&p.ptes[1]&&"B-50 parked_map_then_adopt: MAP touched MMIO");
  assert(bind(p)==0&&regWrites==0);
  if(phase==0)p.setPowerState(0,nullptr);
  p.setPowerState(1,nullptr);assert(p.suspended);
  assert(adopt(p,first)==0&&p.suspended);
  v.va_address=0x12000;v.offset_in_bo=4096;assert(c.doGemVa(&a)==0);
  assert(regWrites==0&&p.ptes[1]&&p.ptes[2]);assert(bind(p)==0&&regWrites==0);
  assert(adopt(p,1-first)==0&&!p.suspended&&p.vm[0].hw==0);
  assert(bind(p)==8&&tlbRequests==1&&p.ackReads>0&&!gDmaUnsafe);
  const int writes=regWrites;assert(bind(p)==8&&regWrites==writes&&tlbRequests==1);++cases;
 }
 // B-50 retained_binding_flush: if the binding survives (e.g. sleep entry canceled before queue freeze), the
 // already-bound fast path must also ACK pending MAPs. An ACK failure on either binding path keeps the BO pinned.
 for(int rebind=0;rebind<2;rebind++)for(int fail=0;fail<2;fail++){
  reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,2,0,nullptr,true};p.isSleeping=true;
  assert(p.vmMap(1,4096,&md,0,4096)==0&&regWrites==0&&p.ptes[1]);
  p.setPowerState(1,nullptr);if(rebind)assert(adopt(p,0)==0&&p.vm[0].hw==0);
  p.ack=!fail;const uint32_t id=bind(p);
  assert(tlbRequests==1&&p.ackReads>0);
  if(fail){
   assert(id==0&&gDmaUnsafe&&gTlbTimeouts==1);
   const int writes=regWrites;assert(bind(p)==0&&regWrites==writes);
   c.clientClose();assert(c.quarantined&&p.vm[0].held.active&&releases==0&&completes==0);
  }else{
   assert(id==8&&!gDmaUnsafe);const int writes=regWrites;assert(bind(p)==8&&regWrites==writes);
  }
  ++cases;
 }
 // B-50 nonoverlap_after_failed_reap: another dead range cannot make a parked MAP reach the TLB.
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,8192,2,0,nullptr,false};c.lastSeq=0;
  phxn_gem_va v{};v.handle=1;v.operation=PHX_AMDGPU_VA_OP_MAP;v.va_address=0x11000;v.map_size=4096;
  IOExternalMethodArguments a{};a.structureInput=&v;assert(c.doGemVa(&a)==0);
  p.isSleeping=true;p.suspended=true;v.operation=PHX_AMDGPU_VA_OP_UNMAP;assert(c.doGemVa(&a)==0);
  const int writes=regWrites;v.operation=PHX_AMDGPU_VA_OP_MAP;v.va_address=0x12000;v.offset_in_bo=4096;
  assert(c.doGemVa(&a)==0&&regWrites==writes&&p.ptes[1]&&p.ptes[2]&&c.nDead==1);++cases;}
 // A partial MAP failure rolls back its PTEs in RAM while parked, still without touching the TLB.
 {reset();PhxBringup p;IOMemoryDescriptor md;md.failAt=1;p.suspended=true;
  assert(p.vmMap(1,4096,&md,0,8192)==kIOReturnVMError);
  assert(p.ptes[1]==0&&p.ptes[2]==0&&regWrites==0&&!gDmaUnsafe);++cases;}
 // B-54 fence_validation: real adoption, fence reading and retirement. Work 10 is pending on the queue under test,
 // 11 on the other one; no invalid reading may release the BO, remove its entries or unpin its host pages.
 for(unsigned qi=0;qi<2;qi++)for(uint64_t bad:{uint64_t(11),uint64_t(1000),uint64_t(1)<<32,~uint64_t(0)})
 for(int path=0;path<5;path++){
  reset();PhxBringup p;p.realFence=true;p.gSeq=0;
  assert(adopt(p,0)==0&&adopt(p,1)==0&&bind(p)==8);
  IOMemoryDescriptor md,m2;m2.base=0x200000;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,2,0,nullptr,true};c.bos[2]={&m2,4096,2,0,nullptr,false};
  c.maps[0]={true,1,4096+0x10000,4096};assert(p.vmMap(1,4096+0x10000,&md,0,4096)==0);
  const uint64_t pte=p.ptes[1];assert(pte);
  push(p,qi,10);push(p,1-qi,11);c.lastSeq=10;setFence(p,qi,bad);
  IOExternalMethodArguments a{{1}};phxn_gem_va v{};v.handle=1;v.va_address=0x11000;v.map_size=4096;
  IOExternalMethodArguments g{};g.structureInput=&v;
  if(path==0||path==4){                         // FREE, open client
   assert(c.doBoFree(&a)==0);
   assert(releases==0&&completes==0&&"B-54 fence_validation: invalid reading released pages");
   c.reapZombies(false);assert(c.nZombies==1);
  }else if(path==1){                            // UNMAP, then the same VA for another BO
   v.operation=PHX_AMDGPU_VA_OP_UNMAP;assert(c.doGemVa(&g)==0);
   assert(p.ptes[1]==pte&&"B-54 fence_validation: invalid reading removed a mapping");
   v.handle=2;v.operation=PHX_AMDGPU_VA_OP_MAP;assert(c.doGemVa(&g)==kIOReturnBusy);
  }else{                                        // client close; path 3: then the sleep drain
   c.clientClose();
   assert(c.quarantined&&"B-54 fence_validation: invalid reading closed a busy context");
   assert(!p.reapQuarantined());
   if(path==3){
    p.setPowerState(0,nullptr);
    assert(p.suspended&&p.retiredAtSleep<10&&p.vm[0].held.active);
   }
  }
  assert(p.ptes[1]==pte&&releases==0&&completes==0&&!gDmaUnsafe&&gFenceRejects>0);
  if(path==3){++cases;continue;}                // frozen with work pending: held until reboot
  if(path==4){                                  // open client asleep with the bad reading: held until re-adoption
   p.setPowerState(0,nullptr);assert(p.retiredAtSleep<10);
   p.setPowerState(1,nullptr);c.reapZombies(false);assert(p.ptes[1]==pte&&releases==0);
   assert(adopt(p,qi)==0&&p.suspended);c.reapZombies(false);assert(p.ptes[1]==pte&&releases==0);
   ++cases;continue;
  }
  setFence(p,qi,10);                            // the real completion
  if(path==1){v.handle=2;assert(c.doGemVa(&g)==0&&p.ptes[1]&&p.ptes[1]!=pte);}
  else{
   if(path==0){c.reapZombies(false);assert(!p.ptes[1]);}else assert(p.reapQuarantined());
   assert(md.released==1&&completes==1&&releases==(path==0?1:2));   // a closed client gives up its second BO too
  }
  ++cases;
 }
 // B-54 fence_after_wake: re-adoption, in either order, starts each queue from the value written then.
 for(unsigned first=0;first<2;first++){
  reset();PhxBringup p;p.realFence=true;p.gSeq=0;
  assert(adopt(p,0)==0&&adopt(p,1)==0);
  push(p,0,20);push(p,1,21);setFence(p,0,20);setFence(p,1,21);assert(retired(p)==21&&gFenceRejects==0);
  p.setPowerState(0,nullptr);assert(p.retiredAtSleep==21);p.setPowerState(1,nullptr);
  setFence(p,0,~0ull);setFence(p,1,~0ull);      // the carve-out after the power cycle
  assert(adopt(p,first)==0&&p.suspended&&retired(p)==21&&gFenceRejects==0);
  assert(adopt(p,1-first)==0&&!p.suspended&&retired(p)==21&&gFenceRejects==0);
  for(unsigned qi=0;qi<2;qi++){
   const uint64_t seq=22+qi;push(p,qi,seq);assert(retired(p)==seq-1);
   for(uint64_t bad:{uint64_t(0),uint64_t(20),seq+1,~uint64_t(0)}){
    const int before=gFenceRejects;setFence(p,qi,bad);
    assert(retired(p)==seq-1&&"B-54 fence_after_wake: stale or invalid reading accepted");
    assert(gFenceRejects==before+1);
   }
   const int before=gFenceRejects;setFence(p,qi,seq);assert(retired(p)==seq&&gFenceRejects==before);
  }
  ++cases;
 }
 // B-54 fence_reject: re-adoption (here after a sleep) does not renew a queue's four events
 for(unsigned qi=0;qi<2;qi++){
  reset();PhxBringup p;p.realFence=true;p.gSeq=0;
  assert(adopt(p,0)==0&&adopt(p,1)==0);
  for(unsigned i=0;i<3;i++){setFence(p,qi,100+i);retired(p);}
  assert(rejectEvents[qi]==3);
  setFence(p,qi,0);p.setPowerState(0,nullptr);p.setPowerState(1,nullptr);
  assert(adopt(p,0)==0&&adopt(p,1)==0&&!p.suspended);
  for(unsigned i=0;i<3;i++){setFence(p,qi,200+i);retired(p);}
  assert(rejectEvents[qi]==4&&rejectEvents[1-qi]==0&&gFenceRejects==6&&"B-54 fence_reject: re-adoption renewed the limit");
  ++cases;
 }
 // B-54 write_permission: the leaf's write bit (6) is the mapping's WRITEABLE request. 0xe is what RADV asks for a
 // writable BO, 0xa for a read-only one.
 constexpr uint64_t kRw=0x0000000000000077ull,kRo=0x0000000000000037ull;   // orch-114: MTYPE NC (0), as amdgpu
 const uint32_t MAP=PHX_AMDGPU_VA_OP_MAP,UNMAP=PHX_AMDGPU_VA_OP_UNMAP;
 // 0xa against 0xe, every page, host import and ordinary BO: nothing but the write bit differs
 for(int host=0;host<2;host++){
  uint64_t got[2][2];
  for(int w=0;w<2;w++){
   reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);c.lastSeq=0;
   c.bos[1]={&md,8192,2,0,nullptr,host==1};
   assert(gemVa(c,MAP,w?0xe:0xa,0x11000,8192)==0);
   for(int i=0;i<2;i++)got[w][i]=p.ptes[1+i];
  }
  for(int i=0;i<2;i++){
   const uint64_t pa=0x100000+i*4096;
   assert(got[1][i]==(pa|kRw)&&"B-54 write_permission: a writable mapping changed");
   assert(got[0][i]==(pa|kRo)&&"B-54 write_permission: a read-only mapping is writable or lost another bit");
   assert((got[0][i]^got[1][i])==0x40&&"B-54 write_permission: more than the write bit differs");
  }
  ++cases;
 }
 // two VAs of one BO, either order: each keeps its own permission through the other's map, unmap and remap
 for(int first=0;first<2;first++){
  reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);c.lastSeq=0;
  c.bos[1]={&md,4096,2,0,nullptr,false};
  const uint32_t f1=first?0xe:0xa,f2=first?0xa:0xe;
  const uint64_t e1=0x100000|(first?kRw:kRo),e2=0x100000|(first?kRo:kRw);
  assert(gemVa(c,MAP,f1,0x11000)==0&&p.ptes[1]==e1);
  assert(gemVa(c,MAP,f2,0x12000)==0);
  assert(p.ptes[1]==e1&&p.ptes[2]==e2&&"B-54 write_permission: mappings of one BO share a permission");
  assert(gemVa(c,UNMAP,0,0x11000)==0&&!p.ptes[1]&&p.ptes[2]==e2);
  assert(gemVa(c,MAP,f2,0x11000)==0);
  assert(p.ptes[1]==e2&&p.ptes[2]==e2&&"B-54 write_permission: a remap kept the old permission");++cases;
 }
 // only the WRITEABLE bit decides the permission, and the MTYPE field only when it is exactly UC
 constexpr uint64_t kUcRw=0x0003000000000077ull,kUcRo=0x0003000000000037ull;
 for(uint32_t high:{0u,1u<<9})for(uint32_t mtype=0;mtype<16;mtype++)for(uint32_t bits=0;bits<16;bits+=2){
  reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);c.lastSeq=0;
  c.bos[1]={&md,4096,2,0,nullptr,false};
  assert(gemVa(c,MAP,high|bits|mtype<<5,0x11000)==0);
  const uint64_t w=p.ptes[1]&0x40,m=(p.ptes[1]>>48)&0xffff;
  assert(w==(bits&4?0x40u:0u)&&"B-54 write_permission: another flag changed the permission");
  assert(m==(mtype==4?3u:0u)&&"B-61 uc_request: MTYPE is not exactly the UC request (UC 3, everything else NC 0)");
  assert((p.ptes[1]&0x0000ffffffffffbfull)==(0x100000|0x37)&&"B-61 uc_request: another bit changed");++cases;
 }
 // the requests RADV makes, and 0xaa (MTYPE RW = 5) which shares bit 7 with UC: whole entries, every page
 {
  const struct {uint32_t req;uint64_t pte;} want[]={{0x8a,kUcRo},{0x8e,kUcRw},{0x0a,kRo},{0x0e,kRw},{0xaa,kRo},{0xae,kRw}};
  for(int host=0;host<2;host++)for(const auto &t:want){
   reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);c.lastSeq=0;
   c.bos[1]={&md,8192,2,0,nullptr,host==1};
   assert(gemVa(c,MAP,t.req,0x11000,8192)==0);
   for(int i=0;i<2;i++){
    const uint64_t e=p.ptes[1+i];
    assert(((e>>48)&7)==(t.pte>>48)&&"B-61 uc_request: MTYPE");
    assert((e&0x0000fffffffff000ull)==uint64_t(0x100000+i*4096)&&"B-61 uc_request: physical address");
    assert((e&4)&&"B-61 uc_request: SNOOPED lost");
    assert((e&0x40)==(t.pte&0x40)&&"B-61 uc_request: write permission");
    assert(e==(uint64_t(0x100000+i*4096)|t.pte)&&"B-61 uc_request: another bit changed");
   }
   ++cases;
  }
 }
 // two VAs of one BO, either order: UC stays with its mapping; a remap takes only its own request
 for(int first=0;first<2;first++){
  reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);c.lastSeq=0;
  c.bos[1]={&md,4096,2,0,nullptr,false};
  const uint32_t f1=first?0x8a:0x0e,f2=first?0x0e:0x8a;
  const uint64_t e1=0x100000|(first?kUcRo:kRw),e2=0x100000|(first?kRw:kUcRo);
  assert(gemVa(c,MAP,f1,0x11000)==0&&gemVa(c,MAP,f2,0x12000)==0);
  assert(p.ptes[1]==e1&&p.ptes[2]==e2&&"B-61 uc_request: mappings of one BO share an MTYPE");
  assert(gemVa(c,UNMAP,0,0x11000)==0&&gemVa(c,MAP,f2,0x11000)==0);
  assert(p.ptes[1]==e2&&p.ptes[2]==e2&&"B-61 uc_request: a remap kept the old MTYPE");++cases;
 }
 // parked: a UC mapping is written in RAM and survives re-adoption and the first bind
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);c.lastSeq=0;p.done=10;
  p.gq[0].ready=p.gq[1].ready=true;c.bos[1]={&md,4096,2,0,nullptr,false};p.setPowerState(0,nullptr);
  assert(gemVa(c,MAP,0x8a,0x11000)==0&&p.ptes[1]==(0x100000|kUcRo)&&regWrites==0);
  p.setPowerState(1,nullptr);assert(adopt(p,0)==0&&adopt(p,1)==0&&bind(p)==8);
  assert(p.ptes[1]==(0x100000|kUcRo)&&"B-61 uc_request: parked mapping");++cases;}
 // in flight: a dropped mapping keeps its permission, the next one over its VA gets only its own
 {reset();PhxBringup p;IOMemoryDescriptor m1,m2;m2.base=0x200000;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&m1,4096,2,0,nullptr,false};c.bos[2]={&m2,4096,2,0,nullptr,false};
  c.lastSeq=0;assert(gemVa(c,MAP,0xe,0x11000)==0);
  c.lastSeq=10;p.done=0;
  assert(gemVa(c,UNMAP,0,0x11000)==0&&p.ptes[1]==(0x100000|kRw));
  assert(gemVa(c,MAP,0xa,0x11000,4096,0,2)==kIOReturnBusy&&p.ptes[1]==(0x100000|kRw));
  p.done=10;assert(gemVa(c,MAP,0xa,0x11000,4096,0,2)==0);
  assert(p.ptes[1]==(0x200000|kRo)&&"B-54 write_permission: reuse of a VA");++cases;}
 // parked (B-50): written in RAM with its permission, unchanged by re-adoption and the first bind
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);c.lastSeq=0;p.done=10;
  p.gq[0].ready=p.gq[1].ready=true;c.bos[1]={&md,4096,2,0,nullptr,false};p.setPowerState(0,nullptr);
  assert(gemVa(c,MAP,0xa,0x11000)==0&&p.ptes[1]==(0x100000|kRo)&&regWrites==0);
  p.setPowerState(1,nullptr);assert(adopt(p,0)==0&&adopt(p,1)==0&&bind(p)==8);
  assert(p.ptes[1]==(0x100000|kRo)&&"B-54 write_permission: parked mapping");++cases;}
 // B-62 tlb_ack: the request names only its VMID; only a well-formed reading with that VMID's bit acknowledges it
 for(uint32_t id=8;id<16;id++){
  reset();PhxBringup p;p.ackMask=1u<<id;assert(p.vmFlushTlb(id));
  assert(p.lastRequest==(0x00F80000u|1u<<id)&&"B-62 tlb_ack: request mask");++cases;
 }
 // SEMAPHORE (16) and the other VMIDs' bits do not spoil an acknowledgement
 for(uint32_t id=8;id<16;id++)for(uint32_t extra:{0u,1u<<16,1u,0xffffu,0x1ffffu}){
  reset();PhxBringup p;p.ackMask=extra|1u<<id;
  assert(p.vmFlushTlb(id)&&p.ackReads==1&&!gDmaUnsafe&&"B-62 tlb_ack: defined bits rejected");++cases;
 }
 // not an acknowledgement: other VMIDs, all ones, each reserved bit. A valid reading after them is taken at once.
 for(uint32_t id=8;id<16;id++){
  uint32_t bad[21];int n=0;
  bad[n++]=0;bad[n++]=0x1ffffu&~(1u<<id);bad[n++]=0xffffffffu;bad[n++]=(1u<<id)|0xfffe0000u;
  for(uint32_t bit=17;bit<32;bit++)bad[n++]=(1u<<id)|(1u<<bit);
  bad[n++]=0xffff0000u|(1u<<id);bad[n++]=(1u<<(id==8?9:8));
  assert(n==21);
  for(int i=0;i<n;i++){
   reset();PhxBringup p;p.ackMask=1u<<id;p.ackScript=bad+i;p.ackScriptLen=1;
   assert(p.vmFlushTlb(id));
   assert(p.ackReads==2&&delays==1&&"B-62 tlb_ack: invalid reading accepted, or a poll read twice");
   assert(!gDmaUnsafe&&!gTlbTimeouts&&tlbRequests==1);++cases;
  }
  reset();PhxBringup p;p.ackMask=(1u<<id)|(1u<<16);p.ackScript=bad;p.ackScriptLen=n;
  assert(p.vmFlushTlb(id)&&p.ackReads==n+1&&delays==n&&!gDmaUnsafe&&"B-62 tlb_ack: polling stopped early");++cases;
 }
 // only invalid readings: the same 100 ms limit, then failDma and everything stays held
 for(uint32_t bad:{0xffffffffu,(1u<<8)|(1u<<17),(1u<<8)|(1u<<31),1u<<9})for(int path=0;path<5;path++){
  reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  p.ackMask=bad;
  if(path==0){
   assert(!p.vmFlushTlb(8)&&"B-62 tlb_ack: persistent invalid reading accepted");
   assert(timeNs==100000000&&delays==100000&&p.ackReads==100001&&"B-62 tlb_ack: limit or reads per poll");
  }else{
   c.bos[1]={&md,4096,2,0,nullptr,true};c.maps[0]={true,1,4096,4096};p.ptes[1]=0x100000|0x77;
   if(path==1){p.done=10;assert(c.doBoFree(&a)==kIOReturnTimeout);assert(c.bos[1].md==&md&&c.maps[0].used);}
   if(path==2){p.done=0;assert(c.doBoFree(&a)==0);p.done=10;c.reapZombies(false);assert(c.nZombies==1);}
   if(path==3){p.done=10;c.clientClose();assert(c.quarantined&&p.vm[0].held.active);}
   if(path==4){p.done=0;c.clientClose();p.done=10;assert(!p.reapQuarantined()&&p.vm[0].held.active);}
   assert(!releases&&!completes&&!uncharged&&"B-62 tlb_ack: invalid reading released pages");
  }
  assert(gDmaUnsafe&&gTlbTimeouts==1&&tlbRequests==1&&"B-62 tlb_ack: failDma missing");++cases;
 }
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);   // orch-108: wrapped ranges are refused
  c.bos[1]={&md,8192,2,0,nullptr,false};
  assert(gemVa(c,PHX_AMDGPU_VA_OP_MAP,0,0x11000,0ull-0x10000,0)==kIOReturnBadArgument);   // va + size wraps 64 bits
  assert(gemVa(c,PHX_AMDGPU_VA_OP_MAP,0,0x11000,0ull-4096,4096)==kIOReturnBadArgument);   // offset + size wraps
  assert(gemVa(c,PHX_AMDGPU_VA_OP_MAP,0,0x11000,4096,0ull-4096)==kIOReturnBadArgument);   // offset far past the BO
  assert(gemVa(c,PHX_AMDGPU_VA_OP_MAP,0,0xFFFFFFFFFFFFE000ull,0x4000,0)==kIOReturnBadArgument);   // past 2^48
  assert(gemVa(c,PHX_AMDGPU_VA_OP_MAP,0,0x11000,8192,4096)==kIOReturnBadArgument);   // one page past the BO
  for(uint64_t e:p.ptes)assert(!e);
  assert(gemVa(c,PHX_AMDGPU_VA_OP_MAP,0,0x11000,4096,4096)==0&&p.ptes[0x11000/4096%8]);   // the last page itself maps
  ++cases;}
 // orch-115 (roadmap 2): a released buffer the driver allocated and never exported is offered to the late-write trap;
 // a host import, an exported buffer and one without a kernel view are not; a taken buffer is not released here
 for(int kind=0;kind<4;kind++)for(int takes=0;takes<2;takes++)for(int zombie=0;zombie<2;zombie++){
  reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);p.trapTakes=takes;c.lastSeq=0;
  c.bos[1]={&md,4096,2,0,kind==2?nullptr:md.bytes,kind==1};   // 0 driver-only, 1 host import, 2 no kernel view, 3 exported
  if(kind==3){IOOptionBits o=0;IOMemoryDescriptor *out=nullptr;assert(c.clientMemoryForType(1,&o,&out)==0&&out==&md);}
  if(zombie){c.lastSeq=10;p.done=0;}
  IOExternalMethodArguments a{{1}};assert(c.doBoFree(&a)==0);
  if(zombie){assert(c.nZombies==1&&releases==0&&p.trapOffers==0);p.done=10;c.reapZombies(false);assert(c.nZombies==0);}
  const bool offered=kind==0;
  assert(p.trapOffers==(offered?1u:0u)&&"orch-115: the wrong buffers reach the late-write trap");
  assert((!offered||p.trapHandle==1)&&"orch-116: the trap must get the BO's real handle, direct and zombie paths");
  assert(releases==((offered&&takes)?0:1)&&"orch-115: a trapped buffer was released, or an untrapped one kept");
  assert(uncharged==4096&&"orch-115: the client's accounting must drop the buffer either way");
  ++cases;}
 printf("%d DMA lifetime scenarios passed (production method bodies, fake hardware).\n",cases);
}
'''

# The marker and the enable flag exactly as the driver declares them (the sysctl macro itself is kernel-only).
marker_and_flag = SOURCE[SOURCE.index('static const uint8_t kReclaimMarker[16]'):SOURCE.index('static volatile SInt32 gReclaimProbeHits')]
assert 'static int gReclaimProbe = 0;' in marker_and_flag

with tempfile.TemporaryDirectory(prefix='phx-dma-tests-') as folder:
    source = Path(folder) / 'dma_tests.cpp'
    binary = Path(folder) / 'dma_tests'
    prelude = PRELUDE.replace('VM_CTX_METHOD', method('VmCtx *vmCtx('))
    prelude = prelude.replace('QUEUE_TYPE', method('struct GpuQueue {')+';')
    prelude = prelude.replace('VA_HELPERS', 'static constexpr uint64_t kVaMask = (1ull << 48) - 1;\n' + method('static bool vaCanonical('))
    prelude = prelude.replace('SHARED_MEMORY_TYPES', '\n'.join(method('struct '+name+' {')+';' for name in ['PhxBo','PhxZombie','PhxHeldMemory']))
    prelude = prelude.replace('FENCE_EVENTS', fence_events).replace('QUEUE_FENCE_DECL', fence_decl)
    prelude = prelude.replace('PAGE_FLAGS', page_flags).replace('PTE_CONSTS', pte_consts).replace('VM_MAP_DECL', vm_map_decl)
    prelude = prelude.replace('ACK_CONSTS', ack_consts)
    prelude = prelude.replace('RELEASE_HELD_MEMORY', method('static void releaseHeldMemory('))
    prelude = prelude.replace('RECLAIM_PROBE_STATE', marker_and_flag)
    prelude = prelude.replace('RECLAIM_PROBE', method('static void reclaimProbe('))
    real = [method('uint64_t PhxBringup::queueFence('),
            method('uint64_t PhxBringup::gpuRetiredLocked(').replace('::gpuRetiredLocked(', '::realRetiredLocked(')]
    source.write_text(prelude + '\n\n'.join([method(m) for m in methods] + real) + TESTS)
    subprocess.run(['clang++','-std=c++17','-Wall','-Wextra','-Werror','-Wno-unused-parameter','-Wno-missing-field-initializers',
                    '-fsanitize=address,undefined',
                    str(source),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
