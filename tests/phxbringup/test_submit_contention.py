#!/usr/bin/env python3
"""Actual submission/binding/recovery code with real contending threads and fake BARs.

No GPU or privileged interface is used. PHX_SUBMIT_SOURCE can point at an older
source snapshot to verify that this regression test rejects the former locked waits.
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get('PHX_SUBMIT_SOURCE', ROOT/'src/phxbringup/PhxBringup.cpp')).read_text()

def method(signature):
    start = SOURCE.index(signature)
    end = SOURCE.index('{', start) + 1
    depth = 1
    while depth:
        depth += (SOURCE[end] == '{') - (SOURCE[end] == '}')
        end += 1
    return SOURCE[start:end]

queue_start = SOURCE.index('    struct GpuQueue {')
queue_end = SOURCE.index('    GpuQueue gq[2]', queue_start)

# The fence_reject declarations as the driver has them; older sources have neither them nor the reader argument.
if 'static constexpr uint16_t kFltEvFenceReject' in SOURCE:
    fence_events = SOURCE[SOURCE.index('static constexpr uint16_t kFltEvFenceReject'):SOURCE.index('gFenceRejectLogged[2];')] + 'gFenceRejectLogged[2];'
    fence_decl, reader_arg = 'uint64_t queueFence(const GpuQueue &q, uint32_t reader) const;', ',kFenceRetire'
else:
    fence_events = ('constexpr uint16_t kFltEvFenceReject=kFltEvHang+10;\n'
                    '[[maybe_unused]] constexpr uint32_t kFenceSubmit=0,kFenceRetire=1,kFenceHangCheck=2,kFenceRejectEvents=4;\n'
                    '[[maybe_unused]] static uint32_t gFenceRejectLogged[2];')
    fence_decl, reader_arg = 'uint64_t queueFence(const GpuQueue&) const;', ''

PRELUDE = r'''
#include <atomic>
#include <cassert>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <functional>
#include <mutex>
#include <thread>
#include <vector>
using IOReturn=int;
constexpr int kIOReturnSuccess=0,kIOReturnNotReady=1,kIOReturnBusy=2,kIOReturnBadArgument=3,THREAD_UNINT=0;
constexpr unsigned kFirstUserVmid=8,kNumUserVmids=8,kFltEvSubmit=3,kFltEvHang=10;
constexpr unsigned kRegCtx0BaseLo=0,kRegCtx0Cntl=64,kRegCtx0StartLo=128,kRegCtx0EndLo=192;
static int gHangMs=3000;
static std::atomic<uint64_t> now{0};
static std::atomic<unsigned> pollSleeps{0},powerSleeps{0};
static std::atomic<int> gSubmitWaits{0},gSubmitBusy{0},gFenceRejects{0};
static int OSIncrementAtomic(std::atomic<int> *p){return (*p)++;}
static std::atomic<int> gVmFaultRefused{0};   // orch-109: submissions refused while the fault setup is unverified
static std::function<void()> pollHook;
static thread_local unsigned gpuDepth=0;
static thread_local std::function<void()> beforeGpuLock, afterRingWrite, afterBarRead;
static thread_local bool retirementObserver=false;
struct IOLock {std::mutex mutex;std::condition_variable cv;};
static void IOLockLock(IOLock *p){assert(!gpuDepth);if(beforeGpuLock)beforeGpuLock();p->mutex.lock();gpuDepth=1;}
static void IOLockUnlock(IOLock *p){assert(gpuDepth==1);gpuDepth=0;p->mutex.unlock();}
static void IOLockSleep(IOLock *p,void*,int){
 assert(gpuDepth==1);std::unique_lock<std::mutex> lock(p->mutex,std::adopt_lock);
 gpuDepth=0;++powerSleeps;p->cv.wait(lock);gpuDepth=1;lock.release();
}
[[maybe_unused]] static void IODelay(unsigned){assert(!gpuDepth && "polling while holding gpuLock blocks recovery");}
[[maybe_unused]] static void IOSleep(unsigned ms){assert(!gpuDepth);++pollSleeps;if(pollHook)pollHook();now+=uint64_t(ms)*1000000;std::this_thread::yield();}
[[maybe_unused]] static uint64_t fltNs(){return now.load();}
static uint64_t mach_absolute_time(){return now.load();}
static void nanoseconds_to_absolutetime(uint64_t n,uint64_t *v){*v=n;}
static unsigned fltBegin(uint32_t,uint32_t operation){assert(gpuDepth==1 || (retirementObserver && operation==4));return operation;}
static void fltEnd(unsigned operation){if(operation==5&&afterRingWrite)afterRingWrite();if(operation==4&&afterBarRead)afterBarRead();}
FENCE_EVENTS
struct Reject {unsigned a;uint64_t raw,kept;};
static std::vector<Reject> rejectEvents;
static void fltEvent(unsigned type,unsigned a,uint64_t b,uint64_t c){
 if(type!=kFltEvFenceReject)return;
 assert(gpuDepth==1);rejectEvents.push_back({a,b,c});
}
static void fltProgress(unsigned,uint64_t,uint64_t){assert(gpuDepth==1);}   // hangCheck holds gpuLock
static void IOLog(const char*,...){}
struct Gate {
 std::mutex mutex;std::condition_variable cv;unsigned waiting=0;bool released=false;
 void park(){std::unique_lock<std::mutex> l(mutex);++waiting;cv.notify_all();cv.wait(l,[&]{return released;});}
 void await(unsigned n){std::unique_lock<std::mutex> l(mutex);assert(cv.wait_for(l,std::chrono::seconds(2),[&]{return waiting>=n;}));}
 void release(){std::lock_guard<std::mutex> l(mutex);released=true;cv.notify_all();}
};
class PhxBringup {
public:
QUEUE_TYPE
 GpuQueue gq[2]{};
 struct Held {bool active=false;};
 struct VmCtx {bool busy=true,quarantined=false,tlbDirty=false;uint32_t hw=0;uint64_t phys=0x100000;Held held;};
 VmCtx vm[96];
 struct HwVmid {uint32_t ctx=0;uint64_t lastSeq=0,lastUse=0;} hwv[8];
 struct Map {alignas(8) uint8_t bytes[32768]{};uintptr_t getVirtualAddress() const{return reinterpret_cast<uintptr_t>(bytes);}} aperture,doorbell;
 Map *fbAper=&aperture,*doorbellMap=&doorbell;
 IOLock mutex;IOLock *gpuLock=&mutex;
 bool mmio=true,suspended=false,isSleeping=false,safe=true,ack=true,completeOnKill=true;
 char resumeEvent=0;
 uint64_t fbMcBase=0x8000000000ull,gSeq=0,hwTick=0,retiredAtSleep=0;
 unsigned binds=0,kills=0,registerWrites=0;
 bool checkFlushBeforePublish=false;
 std::vector<unsigned> killedVmids;
 PhxBringup(){gq[0].ready=true;gq[0].ringDw=4096;gq[0].wbOff=20000;gq[0].fenceOff=21000;}
 bool dmaSafe() const{return safe;}
 bool faultVerified=true;uint32_t defLo=0x12345,wantLo=0x12345;unsigned faultLost=0;   // orch-109/110
 bool faultModeVerified() const{return faultVerified;}
 bool faultRegsHold() const{assert(gpuDepth==1);return defLo==wantLo;}
 void faultLostLocked(){assert(gpuDepth==1);faultVerified=false;++faultLost;}
 VmCtx *vmCtx(uint32_t h){return h&&h<=96&&vm[h-1].busy&&!vm[h-1].quarantined&&!vm[h-1].held.active?&vm[h-1]:nullptr;}
 struct GfxGuard {explicit GfxGuard(PhxBringup*){assert(gpuDepth==1);}};
 void wreg(unsigned,unsigned){assert(gpuDepth==1);++registerWrites;}
 bool vmFlushTlb(unsigned){
  assert(gpuDepth==1);
  if(checkFlushBeforePublish){
   assert(gSeq==0&&gq[0].tail==0&&gq[0].wptr==0);
   assert(*reinterpret_cast<uint32_t*>(aperture.bytes)==0&&*reinterpret_cast<uint64_t*>(doorbell.bytes)==0);
  }
  ++binds;if(!ack)safe=false;return ack;
 }
 void hdpFlush(){assert(gpuDepth==1);}
 void fence(GpuQueue &q,uint64_t n){assert(gpuDepth==1);auto *f=reinterpret_cast<uint64_t*>(aperture.bytes+q.fenceOff);*f=n;}
 void killWaves(unsigned vmid,bool){assert(gpuDepth==1);++kills;killedVmids.push_back(vmid);if(completeOnKill)for(auto &q:gq)if(q.ready)fence(q,gSeq);}
 uint32_t vmBind(uint32_t);
 void ringPut(GpuQueue&,uint32_t,uint32_t);
 QUEUE_FENCE_DECL
 uint64_t gpuRetired() const;
 uint64_t gpuRetiredLocked() const;
 IOReturn gpuSubmit(uint32_t,bool,const uint64_t*,const uint32_t*,uint32_t,uint64_t*,bool memSync=false);
 void hangCheck();
};
'''.replace('QUEUE_TYPE', SOURCE[queue_start:queue_end]).replace('FENCE_EVENTS', fence_events).replace('QUEUE_FENCE_DECL', fence_decl)

TESTS = r'''
static void reset(){assert(!gpuDepth);now=0;pollSleeps=powerSleeps=0;pollHook={};gSubmitWaits=gSubmitBusy=gFenceRejects=0;afterBarRead={};rejectEvents.clear();gFenceRejectLogged[0]=gFenceRejectLogged[1]=0;}
static IOReturn submit(PhxBringup &p,unsigned handle,uint64_t *seq){const uint64_t va=0x100000;const uint32_t dw=8;return p.gpuSubmit(handle,false,&va,&dw,1,seq);}
static void pending(PhxBringup &p,unsigned count){
 auto &q=p.gq[0];q.tail=count;q.wptr=count*12;p.gSeq=count;
 for(unsigned i=0;i<count;i++){q.fseq[i]=i+1;q.fend[i]=(i+1)*12;q.fvmid[i]=8;}
 p.vm[0].hw=8;p.hwv[0]={1,count,1};p.hwTick=1;
}
static void fullVmids(PhxBringup &p){
 pending(p,8);p.hwTick=8;
 for(unsigned i=0;i<8;i++){p.vm[i].hw=8+i;p.hwv[i]={i+1,i+1,i+1};p.gq[0].fvmid[i]=8+i;}
}
static void twoQueues(PhxBringup &p){
 auto &g=p.gq[1];g.ready=g.gfx=true;g.ringDw=4096;g.ringOff=16384;g.wbOff=23000;g.fenceOff=22000;g.dbByte=8;
}
static void push(PhxBringup &p,unsigned qi,uint64_t seq){
 auto &q=p.gq[qi];q.fseq[q.tail&63]=seq;q.wptr+=12;q.fend[q.tail&63]=q.wptr;q.fvmid[q.tail&63]=8;q.tail=q.tail+1;
 if(seq>p.gSeq)p.gSeq=seq;
}
static uint64_t readFence(PhxBringup &p,unsigned qi,uint64_t raw){
 IOLockLock(p.gpuLock);p.fence(p.gq[qi],raw);const uint64_t done=p.queueFence(p.gq[qi] READER_ARG);IOLockUnlock(p.gpuLock);return done;
}
static void waitPower(unsigned n){
 const auto end=std::chrono::steady_clock::now()+std::chrono::seconds(2);
 while(powerSleeps<n&&std::chrono::steady_clock::now()<end)std::this_thread::yield();
 assert(powerSleeps>=n);
}
int main(){unsigned cases=0;
 // A submitter has assigned its sequence but has not published the queue history yet.
 // A different client's retirement query must see the pending work before returning.
 {
  reset();
  PhxBringup p;
  Gate writer, reader;
  uint64_t seq=0, retired=99;
  std::thread sender([&]{
   afterRingWrite=[&]{writer.park();};
   assert(submit(p,1,&seq)==kIOReturnSuccess);
  });
  writer.await(1);
  std::thread observer([&]{
   bool waited=false;
   retirementObserver=true;
   beforeGpuLock=[&]{waited=true;reader.park();};
   retired=p.gpuRetired();
   if(!waited)reader.park();  // the old implementation read the half-published queue
  });
  reader.await(1);
  reader.release();
  writer.release();
  sender.join();
  observer.join();
  assert(seq==1 && retired==0);
  IOLockLock(p.gpuLock);
  p.fence(p.gq[0],seq);
  IOLockUnlock(p.gpuLock);
  assert(p.gpuRetired()==seq);
  ++cases;
 }
 // Two actual submitter threads stop outside gpuLock. Recovery must acquire it and
 // advance the mocked fences before either submitter is released to revalidate.
 for(unsigned kind=0;kind<3;kind++){
  reset();PhxBringup p;unsigned h1=2,h2=3;
  if(kind==0)pending(p,63);
  if(kind==1){pending(p,1);p.gq[0].ringDw=256;p.gq[0].wptr=p.gq[0].fend[0]=240;}
  if(kind==2){fullVmids(p);h1=9;h2=10;}
  now=3100000000ull;Gate gate;pollHook=[&]{gate.park();};uint64_t a=0,b=0;int ra=-1,rb=-1;
  std::thread one([&]{ra=submit(p,h1,&a);});std::thread two([&]{rb=submit(p,h2,&b);});
  gate.await(2);p.hangCheck();assert(p.kills==1&&p.killedVmids[0]==8);
  gate.release();one.join();two.join();pollHook={};
  assert(ra==0&&rb==0&&a!=b&&p.gq[0].tail-p.gq[0].head==2);
  assert(gSubmitWaits==2&&gSubmitBusy==0);   // each waiting submission counted once
  assert(p.vm[h1-1].hw&&p.vm[h2-1].hw&&p.vm[h1-1].hw!=p.vm[h2-1].hw);++cases;
 }
 // Each type of pressure has a two-second elapsed-time budget, without locked delay.
 for(unsigned kind=0;kind<2;kind++){
  reset();PhxBringup p;if(kind)fullVmids(p);else pending(p,63);uint64_t seq=999;
  assert(submit(p,kind?9:2,&seq)==kIOReturnBusy&&seq==999);
  assert(now==2000000000ull&&pollSleeps==2000&&p.binds==0&&gSubmitWaits==1&&gSubmitBusy==1);++cases;
 }
 // Releasing ring capacity must not restart the budget for subsequent VMID pressure.
 {reset();PhxBringup p;pending(p,63);p.hwTick=8;
  for(unsigned i=0;i<8;i++){p.vm[i].hw=8+i;p.hwv[i]={i+1,63,i+1};}
  pollHook=[&]{if(now==1000000000ull){IOLockLock(p.gpuLock);p.fence(p.gq[0],10);IOLockUnlock(p.gpuLock);}};
  uint64_t seq=999;assert(submit(p,9,&seq)==kIOReturnBusy&&seq==999&&now==2000000000ull);
  assert(p.gq[0].head==10&&p.binds==0);++cases;}
 // Recheck global stop, context ownership, queue readiness and ring size after waiting.
 for(unsigned change=0;change<6;change++){
  reset();PhxBringup p;pending(p,63);uint64_t seq=999;bool changed=false;
  pollHook=[&]{assert(!changed);changed=true;IOLockLock(p.gpuLock);
   if(change==0)p.safe=false;if(change==1)p.vm[1].quarantined=true;
   if(change==2)p.gq[0].ready=false;if(change==3)p.gq[0].ringDw=16;
   if(change==4)p.vm[1].busy=false;if(change==5)p.vm[1].held.active=true;
   IOLockUnlock(p.gpuLock);};
  assert(submit(p,2,&seq)==(change==3?kIOReturnBadArgument:kIOReturnNotReady));
  assert(seq==999&&p.gSeq==63&&p.binds==0&&changed);++cases;
 }
 {reset();PhxBringup p;pending(p,63);uint64_t seq=0;
  pollHook=[&]{IOLockLock(p.gpuLock);p.gq[0].ready=false;
   p.gq[1].ready=true;p.gq[1].gfx=true;p.gq[1].ringDw=4096;p.gq[1].ringOff=1024;
   p.gq[1].fenceOff=22000;p.gq[1].wbOff=23000;p.gq[1].dbByte=8;IOLockUnlock(p.gpuLock);};
  assert(submit(p,2,&seq)==0&&seq==64&&p.gq[0].tail==63&&p.gq[1].tail==1);++cases;}
 // Power begins while a sender is waiting: no ring write during drain or suspended
 // wake. A wake notification alone cannot release the sender before queue adoption.
 {reset();PhxBringup p;pending(p,63);Gate gate;pollHook=[&]{gate.park();};uint64_t seq=0;int result=-1;
  std::thread sender([&]{result=submit(p,2,&seq);});gate.await(1);
  IOLockLock(p.gpuLock);p.isSleeping=true;IOLockUnlock(p.gpuLock);gate.release();waitPower(1);
  IOLockLock(p.gpuLock);assert(p.gSeq==63&&p.binds==0);p.suspended=true;p.isSleeping=false;
  p.mutex.cv.notify_all();IOLockUnlock(p.gpuLock);waitPower(2);
  IOLockLock(p.gpuLock);assert(p.gSeq==63&&p.binds==0);p.suspended=false;p.fence(p.gq[0],63);
  p.mutex.cv.notify_all();IOLockUnlock(p.gpuLock);sender.join();assert(result==0&&seq==64);++cases;}
 {reset();PhxBringup p;p.ack=false;uint64_t seq=999;
  assert(submit(p,1,&seq)==kIOReturnNotReady&&!p.safe&&p.gSeq==0&&seq==999&&pollSleeps==0);++cases;}
 {reset();PhxBringup p;uint64_t seq=0;assert(submit(p,1,&seq)==0&&seq==1&&pollSleeps==0&&p.binds==1&&gSubmitWaits==0);++cases;}
 // B-50: a retained VMID with parked MAPs must obtain its deferred TLB ACK before gpuSubmit publishes any work.
 // On failure there is no ring packet, sequence allocation or doorbell write, and the dirty flag stays set.
 for(unsigned fail=0;fail<2;fail++){
  reset();PhxBringup p;pending(p,0);p.vm[0].tlbDirty=true;p.checkFlushBeforePublish=true;p.ack=!fail;
  uint64_t seq=999;const IOReturn r=submit(p,1,&seq);
  assert(p.binds==1);
  if(fail){
   assert(r==kIOReturnNotReady&&!p.safe&&p.vm[0].tlbDirty&&seq==999);
   assert(p.gSeq==0&&p.gq[0].tail==0&&p.gq[0].wptr==0&&pollSleeps==0);
   assert(*reinterpret_cast<uint32_t*>(p.aperture.bytes)==0&&*reinterpret_cast<uint64_t*>(p.doorbell.bytes)==0);
  }else{
   assert(r==0&&seq==1&&!p.vm[0].tlbDirty&&*reinterpret_cast<uint64_t*>(p.doorbell.bytes)==12);
   p.checkFlushBeforePublish=false;assert(submit(p,1,&seq)==0&&seq==2&&p.binds==1);
  }
  ++cases;
 }
 // B-54 fence_validation, for each queue as the one under test (compute, gfx); its sequences are interleaved
 // with the other queue's.
 for(unsigned qi=0;qi<2;qi++){
  const unsigned other=1-qi;
  // valid readings: repeated, several submissions completed at once, the last one reread after its history is popped
  {reset();PhxBringup p;twoQueues(p);
   for(uint64_t s=1;s<=5;s++)push(p,qi,s);
   assert(readFence(p,qi,0)==0&&p.gpuRetired()==0);
   assert(readFence(p,qi,3)==3&&readFence(p,qi,3)==3&&p.gpuRetired()==3);
   assert(readFence(p,qi,5)==5&&p.gpuRetired()==5);
   const uint64_t va=0x100000;const uint32_t dw=8;uint64_t seq=0;
   assert(p.gpuSubmit(1,qi==1,&va,&dw,1,&seq)==0&&seq==6);
   assert(p.gq[qi].tail-p.gq[qi].head==1);   // the five finished ones left the history
   assert(readFence(p,qi,5)==5&&p.gpuRetired()==5&&readFence(p,qi,6)==6&&p.gpuRetired()==6);
   assert(gFenceRejects==0);++cases;}
  // regression, future, torn and all-ones readings, and the other queue's sequences
  {reset();PhxBringup p;twoQueues(p);
   for(uint64_t s:{1,3,5})push(p,qi,s);
   for(uint64_t s:{2,4,6})push(p,other,s);
   assert(readFence(p,qi,3)==3&&p.gpuRetired()==1&&gFenceRejects==0);
   const uint64_t bad[]={0,1,2,4,6,7,1000,uint64_t(1)<<32,(uint64_t(1)<<32)|5,0xffffffffull,~0ull};
   int rejected=0;
   for(uint64_t raw:bad){
    assert(readFence(p,qi,raw)==3&&"B-54 fence_validation: invalid reading accepted");
    assert(gFenceRejects==++rejected);
    assert(p.gpuRetired()==1);++rejected;assert(gFenceRejects==rejected);
   }
   assert(readFence(p,qi,5)==5&&gFenceRejects==rejected);   // a later valid reading still advances
   assert(p.gpuRetired()==1&&readFence(p,other,6)==6&&p.gpuRetired()==6);++cases;}
  // the history ring and its 32-bit indices wrap
  {reset();PhxBringup p;twoQueues(p);p.gq[qi].head=p.gq[qi].tail=0xfffffffeu;
   for(uint64_t s=1;s<=4;s++)push(p,qi,s);
   assert(readFence(p,qi,9)==0&&readFence(p,qi,4)==4&&p.gpuRetired()==4&&gFenceRejects==1);++cases;}
  // a bad reading at submission neither pops the history nor frees ring space or a hardware VMID
  for(unsigned pressure=0;pressure<2;pressure++){
   reset();PhxBringup p;twoQueues(p);const unsigned count=pressure?8:63;
   for(uint64_t s=1;s<=count;s++)push(p,qi,s);
   p.hwTick=8;for(unsigned i=0;i<8;i++){p.vm[i].hw=8+i;p.hwv[i]={i+1,count,i+1};}
   IOLockLock(p.gpuLock);p.fence(p.gq[qi],~0ull);IOLockUnlock(p.gpuLock);
   const uint64_t va=0x100000;const uint32_t dw=8;uint64_t seq=999;
   assert(p.gpuSubmit(9,qi==1,&va,&dw,1,&seq)==kIOReturnBusy&&"B-54 fence_validation: bad reading recycled resources");
   assert(p.gq[qi].head==0&&p.gq[qi].doneEnd==0&&p.gSeq==count&&p.binds==0&&gFenceRejects>0);++cases;}
  // changing garbage is not progress: the hang clock keeps running
  {reset();PhxBringup p;twoQueues(p);push(p,qi,1);p.completeOnKill=false;
   for(uint64_t t=0;t<=7;t++){
    now=t*500000000ull;IOLockLock(p.gpuLock);p.fence(p.gq[qi],1000+t);IOLockUnlock(p.gpuLock);p.hangCheck();
   }
   assert(p.kills==1&&"B-54 fence_validation: garbage restarted the hang clock");
   assert(p.gq[qi].lastDone==0&&gFenceRejects>=8);++cases;}
 }
 // B-54 fence_reject: which queue, which reader, the value that reading saw and the value kept, all 64 bits
 for(unsigned qi=0;qi<2;qi++)for(unsigned reader=0;reader<3;reader++){
  reset();PhxBringup p;twoQueues(p);
  const uint64_t base=uint64_t(5)<<32,raw=0xfedcba9876543210ull;
  push(p,qi,base);assert(readFence(p,qi,base)==base);push(p,qi,base+1);   // base is the last accepted value
  p.vm[0].hw=8;p.hwv[0]={1,base+1,1};          // bound: gpuSubmit itself needs no retirement reading
  IOLockLock(p.gpuLock);p.fence(p.gq[qi],raw);IOLockUnlock(p.gpuLock);
  unsigned reads=0;
  // the cell changes right after the reading: the event must carry what was read, not a second reading
  afterBarRead=[&]{if(++reads==1&&reader==0)p.fence(p.gq[qi],base);
                   if(reader&&reads==qi+1)p.fence(p.gq[qi],base);};
  if(reader==0){const uint64_t va=0x100000;const uint32_t dw=8;uint64_t seq=0;assert(p.gpuSubmit(1,qi==1,&va,&dw,1,&seq)==0);}
  if(reader==1)assert(p.gpuRetired()==base);
  if(reader==2)p.hangCheck();
  afterBarRead={};
  assert(rejectEvents.size()==1&&gFenceRejects==1&&"B-54 fence_reject: event missing");
  assert(rejectEvents[0].a==(qi|reader<<8)&&"B-54 fence_reject: wrong queue or reader");
  assert(rejectEvents[0].raw==raw&&rejectEvents[0].kept==base&&"B-54 fence_reject: wrong values");++cases;
 }
 // a gfx request served by the compute queue is reported as the compute queue
 {reset();PhxBringup p;p.vm[0].hw=8;p.hwv[0]={1,0,1};
  IOLockLock(p.gpuLock);p.fence(p.gq[0],77);IOLockUnlock(p.gpuLock);
  const uint64_t va=0x100000;const uint32_t dw=8;uint64_t seq=0;assert(p.gpuSubmit(1,true,&va,&dw,1,&seq)==0);
  assert(rejectEvents.size()==1&&rejectEvents[0].a==0&&rejectEvents[0].raw==77);++cases;}
 // four events per queue, independently; every rejection is still counted, a valid reading is not
 for(unsigned qi=0;qi<2;qi++){
  reset();PhxBringup p;twoQueues(p);push(p,qi,1);
  for(unsigned i=0;i<9;i++)assert(readFence(p,qi,100+i)==0);
  assert(rejectEvents.size()==4&&gFenceRejects==9&&"B-54 fence_reject: limit");
  for(unsigned i=0;i<4;i++)assert(rejectEvents[i].raw==100+i&&(rejectEvents[i].a&0xff)==qi);
  for(unsigned i=0;i<9;i++)assert(readFence(p,1-qi,200+i)==0);
  assert(rejectEvents.size()==8&&gFenceRejects==18&&"B-54 fence_reject: queues share a limit");
  for(unsigned i=4;i<8;i++)assert(rejectEvents[i].raw==196+i&&(rejectEvents[i].a&0xff)==1-qi);
  assert(readFence(p,qi,1)==1&&rejectEvents.size()==8&&gFenceRejects==18);++cases;
 }
 // orch-109: no work while the fault setup is unverified; nothing reaches the ring, the VMID or the registers
 {reset();PhxBringup p;p.faultVerified=false;const int before=gVmFaultRefused;uint64_t seq=77;
  assert(submit(p,1,&seq)==kIOReturnNotReady&&seq==77&&p.gSeq==0&&p.binds==0&&p.registerWrites==0);
  assert(gVmFaultRefused==before+1);
  p.faultVerified=true;assert(submit(p,1,&seq)==0&&seq==1);++cases;}
 // orch-110: DEF_LO changes between ticks: the next submit reads it under gpuLock and is refused, ring untouched
 {reset();PhxBringup p;uint64_t seq=0;assert(submit(p,1,&seq)==0&&seq==1);
  const uint64_t gs=p.gSeq;const unsigned rw=p.registerWrites,binds=p.binds;const int before=gVmFaultRefused;
  p.defLo=0xa23c;seq=55;
  assert(submit(p,1,&seq)==kIOReturnNotReady&&seq==55&&p.gSeq==gs&&p.registerWrites==rw&&p.binds==binds);
  assert(!p.faultVerified&&p.faultLost==1&&gVmFaultRefused==before+1);
  assert(submit(p,1,&seq)==kIOReturnNotReady&&p.faultLost==1);   // stays refused, counted once as lost
  p.defLo=p.wantLo;p.faultVerified=true;assert(submit(p,1,&seq)==0&&seq==2);++cases;}   // the tick applied it again
 // orch-115 (roadmap 1b): EMIT_MEM_SYNC puts amdgpu's ACQUIRE_MEM before the IBs, on both queues, and only then;
 // every packet in order, and the ring advances by exactly the words written (the `need` the space check used)
 for(unsigned qi=0;qi<2;qi++)for(int sync=0;sync<2;sync++)for(uint32_t nib:{1u,3u}){
  reset();PhxBringup p;twoQueues(p);
  const uint64_t va[3]={0x100000,0x800000000100ull,0x200040};const uint32_t dw[3]={8,16,24};uint64_t seq=0;
  auto &q=p.gq[qi];const uint64_t w0=q.wptr;
  assert(p.gpuSubmit(1,qi==1,va,dw,nib,&seq,sync!=0)==0&&seq==1);
  const uint32_t vmid=p.vm[0].hw;assert(vmid>=8);
  const uint32_t *r=reinterpret_cast<const uint32_t*>(p.aperture.bytes+q.ringOff);
  std::vector<uint32_t> want;
  if(sync)want={0xC0065800u,0,0xFFFFFFFFu,0x00FFFFFFu,0,0,0x0Au,0xC3B1u};
  for(uint32_t i=0;i<nib;i++){
   const uint64_t cva=(va[i]&(1ull<<47))?(va[i]|0xFFFF000000000000ull):va[i];
   want.push_back(0xC0023F00u);want.push_back(uint32_t(cva)&~3u);want.push_back(uint32_t(cva>>32));
   want.push_back(dw[i]|(qi==1?0u:(1u<<23))|(vmid<<24));
  }
  want.push_back(0xC0064900u);want.push_back(0x06603514u);
  for(size_t i=0;i<want.size();i++)assert(r[(w0+i)&(q.ringDw-1)]==want[i]&&"orch-115: ring words or their order");
  assert(q.wptr-w0==nib*4+8+(sync?8u:0u)&&"orch-115: the ring advanced by other than the words the space check reserved");
  ++cases;}
 printf("%u submission contention/state scenarios passed (production methods, real threads, fake hardware).\n",cases);
}
'''

# orch-115: doSubmit accepts EMIT_MEM_SYNC and passes the first IB's request to gpuSubmit (amdgpu_ib.c looks at ibs[0])
_ds = SOURCE[SOURCE.index('IOReturn IOAccelPhxNativeClient::doSubmit('):]
_ds = _ds[:_ds.index('\n}\n')]
assert 'PHX_AMDGPU_IB_FLAG_EMIT_MEM_SYNC))\n            return kIOReturnUnsupported' not in _ds, 'doSubmit refuses EMIT_MEM_SYNC'
assert '(ib0.flags & PHX_AMDGPU_IB_FLAG_EMIT_MEM_SYNC) != 0);' in _ds, "doSubmit does not pass the first IB's EMIT_MEM_SYNC"
methods = ['uint32_t PhxBringup::vmBind(', 'void PhxBringup::ringPut(',
           'uint64_t PhxBringup::queueFence(', 'uint64_t PhxBringup::gpuRetired(',
           'IOReturn PhxBringup::gpuSubmit(', 'void PhxBringup::hangCheck(']
if 'uint64_t PhxBringup::gpuRetiredLocked(' in SOURCE:
    methods.append('uint64_t PhxBringup::gpuRetiredLocked(')
with tempfile.TemporaryDirectory() as tmp:
    p = Path(tmp)
    (p/'test.cpp').write_text(PRELUDE + '\n'.join(method(s) for s in methods) + TESTS.replace(' READER_ARG', reader_arg))
    subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-pthread',
                    '-fsanitize='+os.environ.get('PHX_SANITIZERS', 'address,undefined'),
                    str(p/'test.cpp'), '-o', str(p/'test')], check=True)
    subprocess.run([str(p/'test')], check=True, timeout=15)
