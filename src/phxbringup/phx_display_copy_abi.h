// PhxAccel -> PhxBringup: the GPU copy of a finished frame into the scan-out (orch-120). Called through
// IOService::callPlatformFunction on the PhxBringup service, p1 = struct PhxDisplayCopyRequest *.
//   PHX_DC_FN_SETUP: register the scan-out once: scanoutPhys (its physical address in the GPU's VRAM BAR), width,
//                    height, dstPitch. PhxBringup validates it, maps it in its own GPU context and runs a self-test copy
//                    between two buffers of its own before it accepts any frame.
//   PHX_DC_FN_COPY:  copy one frame: src (an IOMemoryDescriptor * the caller keeps prepared until the call returns),
//                    srcBytes, srcPitch, width, height (the registered ones). Returns only after the copy's fence: the
//                    frame is on the scan-out and the GPU no longer reads src. A timeout stops GPU work and keeps src.
//   PHX_DC_FN_SEQ:   the GPU's progress (orch-124): scanoutPhys = the last sequence handed to any queue, srcBytes =
//                    the sequence up to which every queue has finished. kIOReturnNotReady when the GPU is not up or
//                    DMA is stopped (nothing can be said to have finished).
//   status: an IOReturn; the call's own return value says whether the function exists.
#pragma once

#define PHX_DC_ABI_VERSION 1u
#define PHX_DC_FN_SETUP "phxDisplayCopySetup"
#define PHX_DC_FN_COPY "phxDisplayCopy"
#define PHX_DC_FN_SEQ "phxGpuSeq"

struct PhxDisplayCopyRequest {
    unsigned int version;
    unsigned int status;
    unsigned long long scanoutPhys;
    unsigned int width, height, dstPitch, srcPitch;
    void *src;
    unsigned long long srcBytes;
};
