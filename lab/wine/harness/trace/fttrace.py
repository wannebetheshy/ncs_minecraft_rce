"""gdb Python script, loaded by run_trace.py: record the heap blocks of one size that the game gets through freetype.dll.

    python3 lab/wine/harness/trace/run_trace.py --pid PID --dll freetype.dll --out DIR

Wine 11 cannot log those calls with its relay feature (it writes no line for a
HeapAlloc call made from a PE module), and this FreeType build does not use
libc either: the linker inlined the memory manager calls into every allocation
site of the library (sites.py lists them). So each call instruction gets a
breakpoint that reads the size. Only a request of the traced size stops for
real: the script then puts a second breakpoint on the return address, and the
pointer in rax is read when the call returns. Every other call costs one short
stop that never reaches the user.

run_trace.py sets the following in the environment of gdb:

    FTTRACE_OUT     trace file, one block per line, tab separated
    FTTRACE_SITES   site list written by sites.py
    FTTRACE_LIMIT   seconds until the script detaches (default: 340)
    FTTRACE_STOP    optional file: the trace ends when it appears
    FTTRACE_WAKE    real-time signal that makes gdb look at the clock (default: 44)
    FTTRACE_HIST    optional file: every call per site and size
    FTTRACE_DEBUG   print the first N requests of the traced size (default: 0)

Each trace line holds: time, thread, alloc or realloc, size, block, old block of
a realloc, RVA of the call site, and the RVAs of the first return addresses on
the stack that point into the library.
"""
import collections
import json
import os
import struct
import threading
import time

import gdb

MASK = (1 << 64) - 1
SIZE = int(os.environ.get("FTTRACE_SIZE", "832"), 0)
LIMIT = float(os.environ.get("FTTRACE_LIMIT", "340"))
WAKE_SIGNAL = int(os.environ.get("FTTRACE_WAKE", "44"))
HIST = os.environ.get("FTTRACE_HIST")
DEBUG = int(os.environ.get("FTTRACE_DEBUG", "0"))


def register(name):
    return int(gdb.parse_and_eval("$" + name)) & MASK


def signed(value):
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value & 0x80000000 else value


def image_base(pid, library):
    """Where the PE header of the library is mapped in the process."""
    starts = []
    with open(f"/proc/{pid}/maps") as maps:
        for line in maps:
            fields = line.split(None, 5)
            if len(fields) == 6 and fields[2] == "00000000" and fields[5].strip().endswith("/" + library):
                starts.append(int(fields[0].split("-")[0], 16))
    if not starts:
        raise ValueError(f"{library} is not mapped in process {pid}")
    return min(starts)


class Site(gdb.Breakpoint):
    """The instruction that calls memory->alloc (edx = size) or memory->realloc (edx = old size, r8d = new size)."""

    def __init__(self, site, base):
        super().__init__(f"*{base + site['call']:#x}", internal=True)
        self.site = site
        self.requests = {}           # thread -> what it asked for when it stopped for real

    def stop(self):
        thread = gdb.selected_thread().ptid[1]
        if self.site["kind"] == "alloc":
            size, old = signed(register("edx")), 0
        else:
            size, old = signed(register("r8d")), register("r9")
        serial[thread] = serial.get(thread, 0) + 1
        if HIST:
            histogram.setdefault(self.site["call"], collections.Counter())[f"{self.site['kind']} {size:#x}"] += 1
        if size != SIZE:
            return False
        self.requests[thread] = (self.site["kind"], size, old, call_chain(register("rsp")))
        return True


class Return(gdb.Breakpoint):
    """The instruction after a memory call: rax is the block, or NULL."""

    def __init__(self, address, site):
        super().__init__(f"*{address:#x}", internal=True)
        self.site = site

    def stop(self):
        global count
        thread = gdb.selected_thread().ptid[1]
        record = pending.pop(thread, None)
        if record and record[1] == serial.get(thread):     # the thread made no other call in between
            kind, size, old, chain = record[0]
            out.write(f"{time.time():.3f}\t{thread}\t{kind}\t{size}\t{register('rax'):#x}\t{old:#x}\t"
                      f"{self.site.site['call']:#x}\t" + " ".join(f"{value:#x}" for value in chain) + "\n")
            count += 1
            if count % 20 == 0:
                out.flush()
            if count <= DEBUG:
                print(f"[fttrace] block {register('rax'):#x} from site {self.site.site['call']:#x} on thread {thread}")
        return False


inferior = gdb.selected_inferior()
pid = inferior.pid
description = json.load(open(os.environ["FTTRACE_SITES"]))
base = image_base(pid, description["library"])
text_low = base + description["text"]["va"]
text_high = text_low + description["text"]["size"]
by_call = {}
for site in description["sites"]:
    by_call[base + site["call"]] = Site(site, base)
returns = {}                                  # return address -> Return breakpoint
pending = {}                                  # thread -> (request, serial number)
serial = {}                                   # thread -> number of memory calls the thread has made
histogram = {}
wake = threading.Event()


def call_chain(rsp):
    """RVAs of the first return addresses on the stack that point into the library."""
    raw = bytes(inferior.read_memory(rsp, 0x100))
    found = []
    for offset in range(0, len(raw), 8):
        value = struct.unpack_from("<Q", raw, offset)[0]
        if text_low <= value < text_high:
            found.append(value - base)
            if len(found) == 3:
                break
    return found


def alarm():
    """End the trace at the time limit or when the stop file appears."""
    global reason
    stop = os.environ.get("FTTRACE_STOP")
    deadline = time.time() + LIMIT
    while time.time() < deadline and not (stop and os.path.exists(stop)):
        time.sleep(1)
    reason = "time limit" if time.time() >= deadline else "stop file"
    wake.set()
    try:
        os.kill(pid, WAKE_SIGNAL)             # a stop of any thread brings the main loop past "continue"
    except OSError:
        pass


count, reason = 0, "time limit"
threading.Thread(target=alarm, daemon=True).start()
with open(os.environ["FTTRACE_OUT"], "w") as out:
    out.write(f"# pid={pid} library_base={base:#x} size={SIZE} call_sites={len(by_call)}\n")
    while True:
        try:
            gdb.execute("continue")
        except gdb.error as error:
            reason = f"interrupted ({error})"
            break
        if gdb.selected_inferior().pid == 0:
            reason = "process exited"
            break
        for thread in inferior.threads():
            if not thread.is_stopped():
                continue
            thread.switch()
            site = by_call.get(register("pc"))
            if site is None:                   # the signal of the alarm thread, or another event
                continue
            thread_id = thread.ptid[1]
            request = site.requests.pop(thread_id, None)
            if request is None:                # the thread asked for another size: gdb steps over the call
                continue
            back = base + site.site["back"]
            pending[thread_id] = (request, serial.get(thread_id))
            if back not in returns:            # created outside every stop handler, as gdb requires
                returns[back] = Return(back, site)
            if count < DEBUG:
                print(f"[fttrace] request of {request[1]} bytes from site {site.site['call']:#x} on thread {thread_id}")
        if wake.is_set():
            break
    out.flush()
print(f"[fttrace] {count} blocks of {SIZE} bytes traced, stop: {reason}")
if HIST:
    with open(HIST, "w") as handle:
        for site, sizes in histogram.items():
            handle.write(f"{site:#x} " + " ".join(f"{name}x{number}" for name, number in sizes.items()) + "\n")
try:
    gdb.execute("detach")
except gdb.error as error:
    print(f"[fttrace] detach: {error}")
