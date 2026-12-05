"""Python side of helper/nlx_wire.h. Keep the two in step."""
import mmap
import os
import struct

SYNC = b"NLXSYNC1"
MSG_MAGIC = 0x4D584C4E
SHM_MAGIC = 0x53584C4E
WIRE_VERSION = 2
SHM_HEADER_BYTES = 4096

HELLO, FRAME, DONE, ERROR, PASS, QUIT = 1, 2, 3, 4, 5, 9

FMT_BGRA8, FMT_BGRX8, FMT_RGBA8, FMT_RGBX8 = 0, 1, 2, 3
FORMATS = {"BGRA": FMT_BGRA8, "BGRx": FMT_BGRX8, "RGBA": FMT_RGBA8, "RGBx": FMT_RGBX8}

FLAG_RESET, FLAG_MVEC, FLAG_RECREATE, FLAG_SPLIT, FLAG_BOOST = 1, 2, 4, 8, 16
PASSES_SHIFT, MAX_PASSES = 8, 5

MSG = struct.Struct("<8I8f")            # 64 bytes
SHM_HDR = struct.Struct("<4I5Q2I")      # magic, version, max_w, max_h, in_off, out_off, mvec_off, total,
                                       # slot_stride, slots, reserved  (64 bytes, = NlxShmHeader)
SLOT_SHIFT = 8                          # FRAME fmt bits 8..15 = slot
assert MSG.size == 64
MSG_MAGIC_BYTES = struct.pack("<I", MSG_MAGIC)   # the first four bytes of every message

NGX_RESULTS = {
    0x1: "Success",
    0xBAD00000: "Fail", 0xBAD00001: "FeatureNotSupported", 0xBAD00002: "PlatformError",
    0xBAD00003: "FeatureAlreadyExists", 0xBAD00004: "FeatureNotFound", 0xBAD00005: "InvalidParameter",
    0xBAD00006: "ScratchBufferTooSmall", 0xBAD00007: "NotInitialized", 0xBAD00008: "UnsupportedInputFormat",
    0xBAD00009: "RWFlagMissing", 0xBAD0000A: "MissingInput", 0xBAD0000B: "UnableToInitializeFeature",
    0xBAD0000C: "OutOfDate", 0xBAD0000D: "OutOfGPUMemory", 0xBAD0000E: "UnsupportedFormat",
    0xBAD0000F: "UnableToWriteToAppDataPath", 0xBAD00010: "UnsupportedParameter", 0xBAD00011: "Denied",
    0xBAD00012: "NotImplemented",
}


def ngx_ok(code):
    return (code & 0xFFF00000) != 0xBAD00000


def ngx_name(code):
    return "0x%08X (%s)" % (code, NGX_RESULTS.get(code, "?"))


def pack(mtype, seq=0, w=0, h=0, fmt=0, flags=0, result=0, floats=None):
    f = list(floats or [])[:8]
    f += [0.0] * (8 - len(f))
    return MSG.pack(MSG_MAGIC, mtype, seq, w, h, fmt, flags, result, *f)


def unpack(data):
    v = MSG.unpack(data)
    if v[0] != MSG_MAGIC:
        raise ValueError("bad message magic 0x%08X" % v[0])
    return {"type": v[1], "seq": v[2], "w": v[3], "h": v[4], "fmt": v[5], "flags": v[6], "result": v[7],
            "f": list(v[8:16])}


class SharedFrames:
    """The /dev/shm file the helper maps through Wine's Z: drive."""

    def __init__(self, max_w, max_h, name=None, slots=2):
        self.max_w, self.max_h, self.slots = int(max_w), int(max_h), int(slots)
        plane = self.max_w * self.max_h * 4
        self.in_off = SHM_HEADER_BYTES
        self.out_off = self.in_off + plane
        self.mvec_off = self.out_off + plane
        self.slot_stride = 3 * plane
        self.total = SHM_HEADER_BYTES + self.slots * self.slot_stride
        self.path = name or "/dev/shm/neurallinx-%d-%d" % (os.getuid(), os.getpid())
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.ftruncate(fd, self.total)
            self.mm = mmap.mmap(fd, self.total, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        finally:
            os.close(fd)
        self.mm[0:SHM_HDR.size] = SHM_HDR.pack(SHM_MAGIC, WIRE_VERSION, self.max_w, self.max_h,
                                               self.in_off, self.out_off, self.mvec_off, self.total,
                                               self.slot_stride, self.slots, 0)
        self.view = memoryview(self.mm)

    def in_region(self, w, h, slot=0):
        o = self.in_off + slot * self.slot_stride
        return self.view[o:o + w * h * 4]

    def out_region(self, w, h, slot=0):
        o = self.out_off + slot * self.slot_stride
        return self.view[o:o + w * h * 4]

    def mvec_region(self, w, h, slot=0):
        o = self.mvec_off + slot * self.slot_stride
        return self.view[o:o + w * h * 4]

    def close(self):
        try:
            self.view.release()
            self.mm.close()
        except (BufferError, ValueError):
            pass
        try:
            os.unlink(self.path)
        except OSError:
            pass
