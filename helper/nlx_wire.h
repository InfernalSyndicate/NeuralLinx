// NeuralLinx wire format, shared by the Windows NR helper (this header) and the
// Linux host (neurallinx/wire.py mirrors it). Little-endian, fixed sizes.
//
// Control: 64-byte messages over the helper's stdin (host -> helper) and stdout
// (helper -> host). Before its first message the helper writes NLX_SYNC so the
// host can skip anything a launcher printed to stdout first.
//
// Pixels: one file in /dev/shm, created and sized by the host, opened by the
// helper through Wine's Z: drive. Wine maps the file MAP_SHARED, so both sides
// see the same pages and no pixel ever travels through the pipe.
#pragma once
#include <stdint.h>

#define NLX_SYNC        "NLXSYNC1"           // 8 bytes, no terminator on the wire
#define NLX_MSG_MAGIC   0x4D584C4Eu          // 'NLXM'
#define NLX_SHM_MAGIC   0x53584C4Eu          // 'NLXS'
#define NLX_WIRE_VERSION 2u      // 2: several frame slots (pipelining)

// Message types
enum {
    NLX_HELLO = 1,   // helper -> host: result = init status (NGX result code or 1),
                     //   w/h = max size from the shm header, fmt = driver NGX API version
    NLX_FRAME = 2,   // host -> helper: process the frame in the IN region
    NLX_DONE  = 3,   // helper -> host: result = NGX result; f[0..3] = upload/eval/readback/total ms,
                     //   f[4] = picture change, mean |in - out| per channel (0..255, sampled)
    NLX_ERROR = 4,   // helper -> host: result = error code, the helper keeps running if it can
    NLX_PASS  = 5,   // host -> helper, no reply: settings of one NR pass, kept until changed.
                     //   w = pass index (0..4); flags bit 0 = clear (use FRAME's values again);
                     //   f[] uses the NLX_P_* slots below
    NLX_QUIT  = 9,   // host -> helper: release everything and exit
};

// NLX_PASS float slots
enum {
    NLX_P_INTENSITY = 0,
    NLX_P_LOCAL_TONE = 1,
    NLX_P_LOCAL_STRUCTURE = 2,
    NLX_P_SKIN_STRUCTURE = 3,   // "character intensity"; -1 = runtime default
    NLX_P_STYLE = 4,            // integer as float: 0, 1, 2 (labelled Natural / Cinematic / Faithful)
    NLX_P_AUTOMASK = 5,         // 0 or 1: "character mask"
};

// Pixel formats of the IN region (host side). OUT is always RGBA8 (R first).
enum {
    NLX_FMT_BGRA8 = 0,
    NLX_FMT_BGRX8 = 1,   // alpha ignored: the helper writes 255
    NLX_FMT_RGBA8 = 2,
    NLX_FMT_RGBX8 = 3,
};

// FRAME flags
enum {
    NLX_FLAG_RESET   = 1u << 0,   // drop temporal history (scene cut, first frame)
    NLX_FLAG_MVEC    = 1u << 1,   // the MVEC region holds RG16F motion (current -> previous, pixels)
    NLX_FLAG_RECREATE= 1u << 2,   // recreate the NGX feature even if the size did not change
    NLX_FLAG_SPLIT   = 1u << 3,   // before/after wipe: left part of OUT is the untouched input. The
                                  //   FRAME's `result` field holds the wipe position in 1/1000 (0 = half)
    NLX_FLAG_BOOST   = 1u << 4,   // Boost: NR on a frame shrunk to the scaling ratio; only NR's change is
                                  //   upscaled and added to the full-resolution original (sharp text/edges)
};
// FRAME fmt bits 8..15: the shared-memory slot of this frame (version 2). With two slots the
// host prepares the next frame while the helper processes the current one.
#define NLX_SLOT_SHIFT 8u
#define NLX_FMT_MASK   0xFFu

// FRAME flags bits 8..11: number of chained NR passes (0 or 1 = one pass, max NLX_MAX_PASSES). Each pass has
// its own NGX feature and temporal history; pass k's output is pass k+1's input.
#define NLX_PASSES_SHIFT 8u
#define NLX_PASSES_MASK  0xFu
#define NLX_MAX_PASSES   5u

// FRAME float slots
enum {
    NLX_F_INTENSITY = 0,
    NLX_F_LOCAL_TONE = 1,
    NLX_F_LOCAL_STRUCTURE = 2,
    NLX_F_SKIN_STRUCTURE = 3,
    NLX_F_STYLE = 4,          // integer value carried as float
    NLX_F_PRESET = 5,         // integer value carried as float (creation-time)
    NLX_F_MVEC_SCALE = 6,
    NLX_F_SCALING_RATIO = 7,  // network size / output size (creation-time), 1.0 = full
};

#pragma pack(push, 1)
typedef struct NlxMsg {
    uint32_t magic;
    uint32_t type;
    uint32_t seq;
    uint32_t w;
    uint32_t h;
    uint32_t fmt;
    uint32_t flags;
    uint32_t result;
    float    f[8];
} NlxMsg;   // 64 bytes

typedef struct NlxShmHeader {
    uint32_t magic;       // NLX_SHM_MAGIC
    uint32_t version;     // NLX_WIRE_VERSION
    uint32_t max_w;
    uint32_t max_h;
    uint64_t in_off;      // IN: max_w*max_h*4 bytes, tightly packed rows (w*4)
    uint64_t out_off;     // OUT: same size, RGBA8, tightly packed rows
    uint64_t mvec_off;    // MVEC: same size, RG16F (4 bytes/pixel), tightly packed
    uint64_t total;       // file size
    uint64_t slot_stride; // bytes from one slot (IN+OUT+MVEC) to the next; the offsets above are slot 0's
    uint32_t slots;       // number of slots; FRAME's fmt bits 8..15 name the slot to use
    uint32_t reserved;
} NlxShmHeader;           // 64 bytes
#pragma pack(pop)

#define NLX_SHM_HEADER_BYTES 4096u
