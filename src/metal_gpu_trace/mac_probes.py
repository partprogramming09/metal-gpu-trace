"""What macOS says about processes, windows and the GPU, read in this process through the system's own libraries: starting
`ps`, `ioreg` or `osascript` for one number costs 16 to 90 ms of processor time each, taken from the program being
measured. Every function answers None when macOS does not say (and on other systems), never a made-up value."""
import ctypes
import functools
import struct
import sys
import threading

CTL_KERN, KERN_PROCARGS2 = 1, 49
ARGS_MAX = 1 << 20  # kern.argmax: no command line is longer
RUSAGE_INFO_V2 = 2
RESIDENT_OFFSET, FOOTPRINT_OFFSET, BYTESREAD_OFFSET = 64, 72, 144  # in rusage_info_v2: a 16-byte uuid, then uint64 fields
PROC_PIDREGIONPATHINFO = 8
REGION_ADDRESS_OFFSET, REGION_PATH_OFFSET, REGION_BYTES = 80, 248, 1272  # in proc_regionwithpathinfo
REGIONS_MAX = 100_000  # a game has some thousands
UTF8 = 0x08000100
SINT64, FLOAT64 = 4, 6  # CFNumberType
ALL_WINDOWS, ON_SCREEN = 0, 1  # CGWindowListOption
GPU_KEYS = ("Device Utilization %", "Renderer Utilization %", "Tiler Utilization %", "SplitSceneCount", "recoveryCount",
            "In use system memory")
ANSWER_S = 5  # a hung GPU can stop the window server: nobody waits longer for it
FRAMEWORKS = "/System/Library/Frameworks/{0}.framework/{0}"


@functools.cache
def _library(path):
    if sys.platform != "darwin":
        return None
    try:
        return ctypes.CDLL(path)
    except OSError:
        return None


@functools.cache
def _core_foundation():
    cf = _library(FRAMEWORKS.format("CoreFoundation"))
    if cf is not None:
        pointer = ctypes.c_void_p
        cf.CFStringCreateWithCString.restype = pointer
        cf.CFStringCreateWithCString.argtypes = [pointer, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFDictionaryGetValue.restype = pointer
        cf.CFDictionaryGetValue.argtypes = [pointer, pointer]
        cf.CFNumberGetValue.argtypes = [pointer, ctypes.c_long, pointer]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [pointer]
        cf.CFArrayGetValueAtIndex.restype = pointer
        cf.CFArrayGetValueAtIndex.argtypes = [pointer, ctypes.c_long]
        cf.CFRelease.argtypes = [pointer]
    return cf


@functools.cache
def _key(name):
    return _core_foundation().CFStringCreateWithCString(None, name.encode(), UTF8)


def _number(dictionary, name, kind=SINT64):
    value = _core_foundation().CFDictionaryGetValue(dictionary, _key(name))
    out = ctypes.c_double() if kind == FLOAT64 else ctypes.c_int64()
    return out.value if value and _core_foundation().CFNumberGetValue(value, kind, ctypes.byref(out)) else None


def pids():
    """Returns the pid of every process."""
    lib = _library("/usr/lib/libproc.dylib")
    if lib is None:
        return None
    room = lib.proc_listallpids(None, 0) + 64  # some may start between the two calls
    found = (ctypes.c_int * max(room, 64))()
    count = lib.proc_listallpids(found, ctypes.sizeof(found))
    return [pid for pid in found[:count] if pid > 0] if count > 0 else None


@functools.cache
def _args_buffer():
    return ctypes.create_string_buffer(ARGS_MAX)


def command_line(pid):
    """Returns the command line of `pid` as `ps` prints it; None for a process of another user, which only `ps` may read."""
    lib = _library("/usr/lib/libSystem.B.dylib")
    if lib is None:
        return None
    raw, size = _args_buffer(), ctypes.c_size_t(ARGS_MAX)
    if lib.sysctl((ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid), 3, raw, ctypes.byref(size), None,
                  ctypes.c_size_t(0)) or size.value < 4:
        return None
    data = ctypes.string_at(raw, size.value)
    # the number of arguments, the program's path, zeros up to a word, then the arguments and after them the environment
    _, _, rest = data[4:].partition(b"\0")
    count = struct.unpack_from("=i", data)[0]
    return b" ".join(rest.lstrip(b"\0").split(b"\0", count)[:count]).decode("utf-8", "replace")


def _usage(pid, offset):
    lib = _library("/usr/lib/libproc.dylib")
    if lib is None or pid <= 0:
        return None
    raw = ctypes.create_string_buffer(512)
    if lib.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(RUSAGE_INFO_V2), raw) != 0:
        return None
    return struct.unpack_from("=Q", raw.raw, offset)[0]


def resident_bytes(pid):
    return _usage(pid, RESIDENT_OFFSET)


def footprint_bytes(pid):
    """Returns the memory macOS charges to `pid`, the number Activity Monitor shows: unlike the resident one, it keeps what
    macOS compressed or moved to disk because the Mac ran short."""
    return _usage(pid, FOOTPRINT_OFFSET)


def read_bytes(pid):
    """Returns the bytes `pid` has read from disk since it started."""
    return _usage(pid, BYTESREAD_OFFSET)


def mapped_files(pid):
    """Yields the path of the file behind each region of `pid`'s memory that has one, repeated for each region. Nothing for
    a process that ended or of another user."""
    lib = _library("/usr/lib/libproc.dylib")
    if lib is None:
        return
    raw, address = ctypes.create_string_buffer(REGION_BYTES), 0
    for _ in range(REGIONS_MAX):
        if lib.proc_pidinfo(ctypes.c_int(pid), PROC_PIDREGIONPATHINFO, ctypes.c_uint64(address), raw, REGION_BYTES) <= 0:
            return
        if path := raw.raw[REGION_PATH_OFFSET:].split(b"\0", 1)[0]:
            yield path.decode("utf-8", "replace")
        start, size = struct.unpack_from("=QQ", raw.raw, REGION_ADDRESS_OFFSET)
        if start + size <= address:
            return
        address = start + size


def maps_file_under(pid, folder):
    """Whether `pid` has a file of `folder` (a real path) in its memory."""
    return any(path.startswith(f"{folder}/") for path in mapped_files(pid))


def pressure_level():
    """Returns the system's memory pressure level: 1 normal, 2 warning, 4 critical."""
    lib = _library("/usr/lib/libSystem.B.dylib")
    level, size = ctypes.c_int(), ctypes.c_size_t(4)
    if lib is None or lib.sysctlbyname(b"kern.memorystatus_vm_pressure_level", ctypes.byref(level), ctypes.byref(size), None,
                                       ctypes.c_size_t(0)):
        return None
    return level.value


@functools.cache
def _io_kit():
    lib = _library(FRAMEWORKS.format("IOKit"))
    if lib is not None:
        lib.IOServiceMatching.restype = ctypes.c_void_p
        lib.IOServiceGetMatchingService.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        lib.IOServiceGetMatchingService.restype = ctypes.c_uint32
        lib.IORegistryEntryCreateCFProperty.restype = ctypes.c_void_p
        lib.IORegistryEntryCreateCFProperty.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        lib.IOObjectRelease.argtypes = [ctypes.c_uint32]
    return lib


def gpu_counters():
    """Returns the values of GPU_KEYS in the GPU driver's statistics (the whole GPU), None for one it lacks."""
    lib = _io_kit()
    if lib is None or _core_foundation() is None:
        return [None] * len(GPU_KEYS)
    service = lib.IOServiceGetMatchingService(0, lib.IOServiceMatching(b"AGXAccelerator"))
    found = lib.IORegistryEntryCreateCFProperty(service, _key("PerformanceStatistics"), None, 0) if service else None
    if service:
        lib.IOObjectRelease(service)
    if not found:
        return [None] * len(GPU_KEYS)
    try:
        return [_number(found, name) for name in GPU_KEYS]
    finally:
        _core_foundation().CFRelease(found)


@functools.cache
def _core_graphics():
    lib = _library(FRAMEWORKS.format("CoreGraphics"))
    if lib is not None:
        lib.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
        lib.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    return lib


def _windows(option):
    lib, cf = _core_graphics(), _core_foundation()
    listed = lib.CGWindowListCopyWindowInfo(option, 0) if lib is not None and cf is not None else None
    if not listed:
        return None
    try:
        found = []
        for i in range(cf.CFArrayGetCount(listed)):
            window = cf.CFArrayGetValueAtIndex(listed, i)
            bounds = cf.CFDictionaryGetValue(window, _key("kCGWindowBounds"))
            if not bounds:
                continue
            row = (*(_number(window, name) for name in ("kCGWindowNumber", "kCGWindowOwnerPID", "kCGWindowLayer")),
                   *(_number(bounds, name, FLOAT64) for name in ("X", "Y", "Width", "Height")))
            if None not in row:
                found.append(row)
        return found
    finally:
        cf.CFRelease(listed)


_asking = []  # the threads whose question the window server has not answered


def windows(option=ON_SCREEN):
    """Returns (id, owner pid, layer, x, y, width, height) of each window, front to back, or None when the window server
    does not answer within ANSWER_S (at once while an earlier question still waits). It needs no permission: titles do,
    owners and bounds do not."""
    _asking[:] = [thread for thread in _asking if thread.is_alive()]
    if _asking:
        return None
    found = []
    thread = threading.Thread(target=lambda: found.append(_windows(option)), daemon=True)
    thread.start()
    thread.join(ANSWER_S)
    if thread.is_alive():
        _asking.append(thread)
    return found[0] if found else None
