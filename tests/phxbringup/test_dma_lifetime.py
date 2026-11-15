#!/usr/bin/env python3
"""Run actual driver method bodies with fake fences, registers and memory descriptors.
No kext is loaded and no GPU or privileged interface is accessed.
"""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / 'src/phxbringup/PhxBringup.cpp').read_text()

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
    'bool PhxBringup::hasQuarantinedVm(', 'bool PhxBringup::vmidFree(', 'IOReturn PhxBringup::vmMap(', 'IOReturn PhxBringup::vmUnmap(',
    'void IOAccelPhxNativeClient::freeAll(', 'IOReturn IOAccelPhxNativeClient::clientClose(',
    'void IOAccelPhxNativeClient::free(',
    'IOReturn IOAccelPhxNativeClient::doBoFree(', 'bool IOAccelPhxNativeClient::boUnmapAll(',
    'void IOAccelPhxNativeClient::reapZombies(', 'void IOAccelPhxNativeClient::boRelease(',
]

PRELUDE = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
using SInt32 = int32_t;
using IOReturn = int;
using IOByteCount = uint64_t;
using addr64_t = uint64_t;
constexpr int kIOReturnSuccess=0, kIOReturnNotReady=1, kIOReturnTimeout=2,
 kIOReturnBadArgument=3, kIOReturnNotFound=4, kIOReturnNoResources=5, kIOReturnNoMemory=6, kIOReturnVMError=7;
constexpr uint32_t PHXN_MAX_BOS=8, PHXN_PLACED_HI_POOL=1;
constexpr int kMaxMaps=8;
constexpr uint32_t kFirstUserVmid=8, kRegInvEng17Req=1, kRegInvEng17Ack=2, kFltEvHang=100, kFltEvAdopt=7;
constexpr uint32_t kNumUserVmids=8, kRegCtx0BaseLo=3, kRegCtx0Cntl=4, kRegCtx0StartLo=5, kRegCtx0EndLo=6;
constexpr uint64_t kPtAddrMask=0xfffff000, kPteSysFlags=7;
constexpr int kIOMemoryMapperNone=0;
static volatile SInt32 gDmaUnsafe, gTlbTimeouts, gMemQuarantined, gMemCloseBusy, gMemDeferred;
static constexpr uint32_t kTlbTimeoutUs = 100000;
static volatile SInt32 gTlbSlowAcks, gTlbMaxUs;
static uint64_t timeNs, readCostNs;
static uint64_t fltNs() { return timeNs; }
static int sleeps, delays, regWrites, releases, completes, failures;
static uint64_t uncharged;
static void (*sleepHook)() = nullptr;
void IOSleep(int) { ++sleeps; if(sleepHook) sleepHook(); }
void IODelay(int us) { ++delays; timeNs += uint64_t(us) * 1000; }
void IOLockLock(void*) {}
void IOLockUnlock(void*) {}
void IOLockFree(void*) {}
void IOFree(void*, size_t) {}
void flushLine(void*) {}
void fltEvent(uint32_t,uint32_t,uint64_t,uint64_t) {}
void IOLog(const char*, ...) {}
void memUncharge(uint64_t n) { uncharged+=n; }
int OSIncrementAtomic(volatile SInt32 *p) { return ++*p; }
bool OSCompareAndSwap(int old, int n, volatile SInt32 *p) { if(*p!=old)return false;*p=n;return true; }
struct IOMemoryDescriptor {
 uint8_t bytes[4096]{};
 int failAt=-1;
 void *getBytesNoCopy() { return bytes; }
 addr64_t getPhysicalSegment(uint64_t off, IOByteCount *len, int) {
   *len=4096; return int(off/4096)==failAt ? 0 : 0x100000+off;
 }
 void complete() { ++completes; }
 void release() { ++releases; }
};
using IOBufferMemoryDescriptor=IOMemoryDescriptor;
struct IOExternalMethodArguments { uint64_t scalarInput[1]; };
bool shape(IOExternalMethodArguments*,int,int,int,int) { return true; }
class PhxBringup {
public:
 static constexpr uint32_t kPtChunks=1, kPtChunkPages=1, kMaxCtx=2;
 struct VmCtx { IOBufferMemoryDescriptor *chunk[1]{}; uint32_t used=1; bool busy=true,quarantined=false; uint32_t hw=8,pages=1; uint64_t phys=0x100000; };
 struct HwVmid { uint32_t ctx=0; uint64_t lastSeq=0,lastUse=0; } hwv[8];
 VmCtx vm[2];
 uint64_t hwTick=0;
 PhxBringup() {hwv[0].ctx=1;vm[1].busy=false;vm[1].hw=0;}
 struct FakeMap {uint64_t getLength() const {return 1u<<20;}} aperture;
 FakeMap *fbAper=&aperture,*doorbellMap=&aperture;
 bool mmio=true;uint64_t fbMcBase=0x8000000000ull,fbAperLen=1u<<20;
 void *gpuLock=reinterpret_cast<void*>(1);
 uint64_t done=0, ptes[8]{};
 bool ready=true, ack=true;
 int ackDelay=0, ackReads=0;
 uint64_t ackAtNs=0;
 uint32_t ackMask=1u<<8;
 bool dmaSafe() const {return __atomic_load_n(&gDmaUnsafe,__ATOMIC_ACQUIRE)==0;}
 bool gpuReady() const {return ready;}
 uint64_t gpuRetired() const {return done;}
 VM_CTX_METHOD
 uint32_t hwVmidCtx(uint32_t id) {return hwv[id-8].ctx;}
 uint32_t rreg(uint32_t) {++ackReads;timeNs+=readCostNs;return ack && ackReads>ackDelay && timeNs>=ackAtNs ? ackMask : 0;}
 void wreg(uint32_t,uint32_t) {++regWrites;}
 uint64_t *vmPte(VmCtx&,uint64_t va,bool) {return &ptes[(va/4096)%8];}
 struct GfxGuard {explicit GfxGuard(const PhxBringup*){}};
 uint64_t ptTablePhys(VmCtx&,uint32_t) {return 0x100000;}
 uint32_t vmidAlloc();
 uint32_t vmBind(uint32_t);
 bool hasQuarantinedVm() const;
 IOReturn adoptQueue(const uint64_t[6]);
 void failDma(uint32_t,const char*);
 bool vmFlushTlb(uint32_t);
 bool vmidFree(uint32_t,uint64_t);
 IOReturn vmMap(uint32_t,uint64_t,IOMemoryDescriptor*,uint64_t,uint64_t);
 IOReturn vmUnmap(uint32_t,uint64_t,uint64_t);
 void releaseSession() {}
};
class IOUserClient {public: void free() {} };
class IOAccelPhxNativeClient : public IOUserClient {
public:
 struct Bo {IOMemoryDescriptor *md=nullptr; uint64_t size=0; uint32_t domain=0,bits=0; uint8_t*kva=nullptr; bool host=false;};
 struct Map {bool used=false;uint32_t handle=0;uint64_t va=0,size=0,off=0;uint32_t flags=0;};
 struct Zombie {IOMemoryDescriptor *md; uint64_t size,seq; bool host;};
 static constexpr uint32_t kMaxZombies=2;
 Bo boStorage[PHXN_MAX_BOS]{};Bo *bos=boStorage;
 Map mapStorage[kMaxMaps]{};Map *maps=mapStorage;
 Zombie zombieStorage[kMaxZombies]{};Zombie *zombies=zombieStorage;
 uint32_t nZombies=0,vmid=1;
 PhxBringup *owner;
 bool closing=false,quarantined=false,sessionClaimed=false;
 void *lock=nullptr;
 int pid=1;const char*pname="test";
 uint64_t lastSeq=10,hostUsed=4096,gttUsed=0,hiUsed=0,visUsed=0;
 explicit IOAccelPhxNativeClient(PhxBringup *p):owner(p){}
 Bo *findBo(uint32_t h){return h>0&&h<PHXN_MAX_BOS&&bos[h].md?&bos[h]:nullptr;}
 void terminate() {}
 void freeAll();
 void free();
 IOReturn clientClose();
 IOReturn doBoFree(IOExternalMethodArguments*);
 bool boUnmapAll(uint32_t);
 void reapZombies(bool);
 void boRelease(Bo&);
};
void phxClientRegister(IOAccelPhxNativeClient*,bool) {}
void reset() {
 gDmaUnsafe=gTlbTimeouts=gMemQuarantined=gMemCloseBusy=gMemDeferred=0;
 sleeps=delays=regWrites=releases=completes=failures=0;uncharged=0;sleepHook=nullptr;
 timeNs=readCostNs=0;gTlbSlowAcks=gTlbMaxUs=0;
}
'''

TESTS = r'''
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
  p.ack=false;c.bos[1]={&md,4096,0,0,nullptr,true};c.maps[0]={true,1,4096,4096};
  assert(c.doBoFree(&a)==kIOReturnTimeout);assert(c.bos[1].md==&md&&c.maps[0].used&&c.hostUsed==4096);
  assert(gDmaUnsafe&&releases==0&&uncharged==0);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md;IOAccelPhxNativeClient c(&p);IOExternalMethodArguments a{{1}};
  c.bos[1]={&md,4096,0,0,nullptr,true};c.maps[0]={true,1,4096,4096};
  assert(c.doBoFree(&a)==kIOReturnSuccess);assert(!c.bos[1].md&&!c.maps[0].used&&c.nZombies==1);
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
  assert(p.hasQuarantinedVm()&&!p.vmCtx(1)&&!p.vmBind(1)&&!gDmaUnsafe);
  assert(p.vmidAlloc()==2);assert(p.vmBind(2)==9);assert(p.hwv[0].ctx==1&&p.vm[0].hw==8);
  IOMemoryDescriptor md;assert(p.vmMap(2,4096,&md,0,4096)==kIOReturnSuccess);
  assert(p.vmMap(1,4096,&md,0,4096)==kIOReturnNotReady);
  assert(p.vmUnmap(1,4096,4096)==kIOReturnNotReady);++cases;}
 {reset();PhxBringup p;assert(!p.vmidFree(1,10));p.done=100;
  assert(!p.vmidFree(1,10)&&p.hasQuarantinedVm()&&p.vm[0].busy&&!gDmaUnsafe);
  p.vm[1].busy=true;p.vm[1].hw=0;p.ackMask=0xff00;
  for(auto &h:p.hwv){h.ctx=1;h.lastSeq=0;}
  assert(!p.vmBind(2));assert(p.vm[0].hw==8&&p.hwv[0].ctx==1);++cases;}
 {reset();PhxBringup p;assert(!p.vmidFree(1,10));p.ackMask=0xff00;
  assert(p.vmidAlloc()==2);assert(p.vmBind(2)==9);p.done=20;
  assert(p.vmidFree(2,20));assert(!gDmaUnsafe&&!p.vm[1].busy&&p.vm[0].quarantined);++cases;}
 {reset();PhxBringup p;IOMemoryDescriptor md,z;IOAccelPhxNativeClient c(&p);
  c.bos[1]={&md,4096,0,0,nullptr,true};c.zombies[0]={&z,4096,10,true};c.nZombies=1;
  c.clientClose();c.free();assert(!gDmaUnsafe&&gMemQuarantined==1&&releases==0&&completes==0);
  assert(p.hasQuarantinedVm());++cases;}
 {reset();PhxBringup p;const uint64_t q[6]={0x1000,256,0x2000,0,0,0x3000};
  assert(p.adoptQueue(q)==kIOReturnSuccess);assert(!p.vmidFree(1,10));
  assert(p.adoptQueue(q)==kIOReturnNotReady);p.done=100;
  assert(p.adoptQueue(q)==kIOReturnNotReady&&!gDmaUnsafe);++cases;}
 printf("%d DMA lifetime scenarios passed (production method bodies, fake hardware).\n",cases);
}
'''

# Execute the actual adoption gates; stop immediately before queue/hardware mutation.
adopt_gate = method('IOReturn PhxBringup::adoptQueue(').split('    GpuQueue &q =')[0] + '    IOLockUnlock(gpuLock); return kIOReturnSuccess;\n}\n'

with tempfile.TemporaryDirectory(prefix='phx-dma-tests-') as folder:
    source = Path(folder) / 'dma_tests.cpp'
    binary = Path(folder) / 'dma_tests'
    source.write_text(PRELUDE.replace('VM_CTX_METHOD', method('VmCtx *vmCtx(')) + '\n\n'.join(method(m) for m in methods) + adopt_gate + TESTS)
    subprocess.run(['clang++','-std=c++17','-Wall','-Wextra','-Werror','-fsanitize=address,undefined',
                    str(source),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
