# Trace of the FreeType allocations in the running client

`run_trace.py` records every heap block of 832 bytes that the Minecraft 26.3 client
gets through `freetype.dll` while a resource pack is loaded, and `analyze.py` shows
how those blocks lie next to each other. It answers the question that the replay of
`ftprobe.c` leaves open: does the real client get the same layout, the interpreter
context of each face below its 104-point buffer at a stride of 0x360 instead of above
it at 0x350?

## Why a debugger

Two usual ways to log heap calls do not work here:

* Wine 11 cannot relay them: `WINEDEBUG=+relay` with `RelayInclude` and
  `RelayFromInclude` writes no line for a `HeapAlloc` call made from a PE module
  (checked with a small test program).
* This FreeType build does not call libc. Its default memory manager jumps straight
  to `HeapAlloc`, `HeapReAlloc` and `HeapFree` (`ft_alloc`, `ft_realloc`, `ft_free`),
  and the linker inlined those calls into every allocation site of the library.

So the call sites themselves are the observation points. `sites.py` finds them in the
disassembly of the library: a `mov rXX, [memory + 8]` (`memory->alloc`, edx = size)
or `mov rXX, [memory + 0x18]` (`memory->realloc`, edx = old size, r8d = new size,
r9 = block) followed within four instructions by `call rXX`. Of 496 such sites, 405
can request 832 bytes (one with a fixed size, 404 with a computed one). Each site is
checked against the function boundaries of the PE file, because a linear sweep over a
whole section also decodes data as instructions.

## Method

gdb (all-stop mode, Python) attaches to the game process. Every site gets a
breakpoint that reads the size and lets the call run on unless the size is 832. Then
the script stops for real, puts a second breakpoint on the return address and
continues; when the call returns, rax holds the block. Requests are kept per thread,
so the worker threads that load the faces in parallel do not get mixed up. The tracer
ends at `--limit`, when the process exits or when the runner is interrupted, and then
detaches; the client runs on untouched.

## Running it

Requirements: gdb with Python support (16.3 here), `x86_64-w64-mingw32-objdump`, and
the right to attach to the game process: `/proc/sys/kernel/yama/ptrace_scope` must be
0 unless the script runs as root.

1. Start the lab and wait for the game window. The long quiet period keeps the
   trigger phases from starting during the trace:

        DISPLAY=:98 python3 lab/wine/run.py --root LAB_ROOT --pack resource-pack.zip \
            --server-port 25665 --rcon-port 25675 --http-port 8866 --quiet 900

2. The game process is the java.exe that `lab/wine/run.py` started; its pid is in
   the line `CLIENT_STARTED launcher pid=...`. Attach once the window is on screen
   and before the server sends its resource pack: the blocks the PoC depends on are
   allocated while the pack is loaded.

        python3 lab/wine/harness/trace/run_trace.py --pid GAME_PID \
            --dll LAB_ROOT/deps/natives/freetype.dll --out trace-run --limit 70

3. Stop the lab. `trace-run/` holds `sites.json`, `trace.tsv`, `gdb.log` and
   `analysis.txt`; the summary is printed as well.

The two other scripts also run on their own:

    python3 lab/wine/harness/trace/sites.py --dll freetype.dll --out sites.json
    python3 lab/wine/harness/trace/analyze.py trace-run/trace.tsv --need 0x350

Interrupting the runner ends the trace cleanly. Killing gdb directly leaves its
breakpoints in the game process, which crashes at its next allocation.

## Measured

Lab run 20261216-231956-e30e6d: Wine 11.0, stock lwjgl-freetype 3.4.3, attach when
the game window appeared, 3.9 s of trace during the pack reload.

| What | Count |
|------|-------|
| Blocks of 832 bytes, on 15 threads | 288 |
| from the fixed-size site (interpreter context of a face) | 144 |
| from the computed-size site (104-point buffer of a face) | 144 |
| Neighbouring blocks 0x360 apart | 254 |
| Neighbouring blocks 0x6c0 or 0xd80 apart | 11 |
| Gaps between neighbouring blocks that are multiples of 0x360 | 271 of 287 |
| Point buffer at context + 0x360, on the same thread | 127 of 144 |
| Point buffers with a context exactly 0x350 above | 0 of 144 |

All blocks are 16-byte aligned, half of them at an offset of 0x10. The sixteen gaps
that are not multiples of 0x360 lead to other regions of the heap.

The PoC needs the context at point buffer + 0x350. Under this allocator every face
gets its context below its point buffer, at the stride of 0x360, so the
out-of-bounds sweep upwards cannot reach it. The replay of `ftprobe.c` gives the
same picture (context at point buffer − 0x360 for 131 of 144 faces).

## Caveat

The trace covers the pack reload. The two trigger phases of the PoC were not traced
with correct breakpoints, so nothing here tells how many blocks are allocated during
them. What the trace does show: all 144 contexts and all 144 point buffers exist
before the trigger starts, and none of them has the layout the PoC needs at that
moment. To cover the trigger phases as well, attach with `--limit 700` and let the lab
run with its usual quiet period.

## Limits

* The site list belongs to one build of the library. The runner refuses to attach
  when the process maps another build (compared by SHA-256).
* The first version of the tracer switched the breakpoint of a site off while one
  request was in flight and lost about a third of the requests (199 to 211 blocks
  instead of 288); the distances were the same. The table above comes from the
  current version, whose log holds no error.
