// The scan-out takes one writer at a time, GPU copy or CPU copy, and none after an uncertain GPU copy (orch-122): one
// whose fence or unmapping PhxBringup could not confirm, so the GPU may still write there. begin() takes the writers'
// lock and refuses once the scan-out is locked; end() records an uncertain copy before it lets the next writer in. The
// lock type is a parameter (an IOLock in the kext, std::mutex in tests/phxaccel); its lock() may fail (no lock: refuse).
#pragma once

template <class Lock>
struct PhxScanoutWriters {
    Lock lock;
    volatile int locked = 0;
    bool begin()
    {
        if (!lock.lock())
            return false;
        if (locked) {
            lock.unlock();
            return false;
        }
        return true;
    }
    void end(bool uncertain)
    {
        if (uncertain)
            locked = 1;
        lock.unlock();
    }
};
