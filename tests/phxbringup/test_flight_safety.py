"""Actual recorder methods: nested/migrated scopes, commits and writer collision."""
from pathlib import Path
import subprocess
import tempfile
ROOT = Path(__file__).resolve().parents[2]
s = (ROOT/'src/phxaccel/accel/phxflight.h').read_text()
s = '\n'.join(x for x in s.splitlines() if not x.startswith('#include') and not x.startswith('#pragma'))
a=s.index('static inline unsigned cpu()');b=s.index('static inline uint64_t ns()',a)
s=s[:a]+'static inline unsigned cpu() { return fake_cpu; }\n'+s[b:]
harness = r'''
#include <cassert>
#include <cstdint>
#include <cstring>
#include <atomic>
#include <thread>
#include <vector>
using SInt64 = long long;
static thread_local unsigned fake_cpu;
static uint64_t mach_absolute_time() {return 1000;}
static void absolutetime_to_nanoseconds(uint64_t n,uint64_t *out){*out=n;}
static void *current_thread(){return (void*)0x1234;}
static long long OSIncrementAtomic64(volatile SInt64 *p){return __atomic_fetch_add(p,1,__ATOMIC_SEQ_CST);}
'''+f'#include "{ROOT}/src/phxbringup/flight_safety.h"\n'+s+r'''
volatile uint8_t *phxflt::gBase;
volatile unsigned phxflt::gSlotLocks[phxflt::kSlots], phxflt::gEventLocks[phxflt::kEvts];
volatile SInt64 phxflt::gSlotDrops, phxflt::gEventDrops;
int main(){
 alignas(8) static uint8_t data[0x100000]; phxflt::gBase=data;
 using namespace phxflt;
 auto slots=(volatile Slot*)(data+kSlotBase);
 fake_cpu=2; auto outer=begin(kVbl); assert(outer==2 && slots[2].state==4);
 auto inner=begin(kBacklight); assert(inner==kSlots && gSlotDrops==1);
 end(inner); assert(slots[2].state==4 && slots[2].what==kVbl);
 fake_cpu=5; end(outer); assert(slots[2].state==0 && gSlotLocks[2]==0);
 fake_cpu=2; { Scope scope(kIopCopy); scope.phase(kIopCopy|4); assert(slots[2].what==0x204); }
 assert(slots[2].state==0);
 auto commit=(volatile unsigned long long*)(data+0x80000);
 event(kEvPower,7,8,9); assert(commit[0]==1);
 flight_safety::invalidate(&commit[0]); assert(commit[0]==0);
 flight_safety::publish(&commit[0],2048); assert(commit[0]==2049);
 // A wrapped event cannot overwrite a writer that is still filling this slot.
 auto hdr=(volatile HdrAccel*)(data+kHdrAccel); hdr->evIdx=2048;
 gEventLocks[0]=1; event(kEvResume,0,0,0); assert(gEventDrops==1 && commit[0]==2049);
 gEventLocks[0]=0;
 volatile unsigned lock=0; std::atomic<int> inside{0}, successes{0};
 std::vector<std::thread> ts;
 for(int i=0;i<8;i++) ts.emplace_back([&]{for(int j=0;j<10000;j++)if(flight_safety::claim(&lock)){
   assert(inside.fetch_add(1)==0); ++successes; assert(inside.fetch_sub(1)==1); flight_safety::release(&lock);
 }});
 for(auto &t:ts)t.join(); assert(successes>0 && inside==0 && lock==0);
}
'''
with tempfile.TemporaryDirectory() as tmp:
 p=Path(tmp);(p/'test.cpp').write_text(harness)
 subprocess.run(['clang++','-std=c++17','-fsanitize=address,undefined','-pthread',str(p/'test.cpp'),'-o',str(p/'test')],check=True)
 subprocess.run([str(p/'test')],check=True)
print('PASS: production flight scopes: nested entry, migrated exit, phases, incomplete/wrapped commits, concurrent ownership')
