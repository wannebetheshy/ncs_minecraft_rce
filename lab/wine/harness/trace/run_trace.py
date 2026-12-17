#!/usr/bin/env python3
"""Trace the heap blocks that freetype.dll gets in a running Minecraft client, then summarise them.

    python3 lab/wine/harness/trace/run_trace.py --pid PID --dll FREETYPE_DLL --out DIR [--limit 340]

PID is the game process, the java.exe that lab/wine/run.py starts through Wine,
and FREETYPE_DLL is the file it has mapped, <lab root>/deps/natives/freetype.dll
in the lab. Attach once the game window is on screen and before the server
sends its resource pack: the blocks the PoC depends on are allocated while the
pack is loaded. The trace ends at the time limit, when the process exits, or
when this script is interrupted; the client then runs on untouched.

The script lists the memory manager call sites of the library (sites.py),
checks that the process maps the very same file, runs gdb with fttrace.py and
prints the summary of analyze.py. DIR receives sites.json, trace.tsv, gdb.log
and analysis.txt.

Requirements: gdb with Python support, x86_64-w64-mingw32-objdump, and the
right to attach to a process of the same user: /proc/sys/kernel/yama/ptrace_scope
must be 0 unless the script runs as root.
"""
import argparse
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WAKE_SIGNAL = 44                 # a real-time signal: the tracer uses it to end its wait in gdb


def digest(path):
    checksum = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            checksum.update(block)
    return checksum.hexdigest()


def mapped_library(pid, name):
    """The file whose header page is mapped into the process under this name."""
    with open(f"/proc/{pid}/maps") as maps:
        for line in maps:
            fields = line.split(None, 5)
            if len(fields) == 6 and fields[2] == "00000000" and fields[5].strip().endswith("/" + name):
                return fields[5].strip()
    return None


def attach_allowed():
    scope = Path("/proc/sys/kernel/yama/ptrace_scope")
    if os.geteuid() == 0 or not scope.exists():
        return True
    return scope.read_text().strip() == "0"


def check_requirements(objdump):
    """Problems that would stop the trace, with what to do about them."""
    gdb = shutil.which("gdb")
    if not gdb:
        return ["gdb is not installed"]
    probe = subprocess.run([gdb, "-q", "-nx", "-batch", "-ex", "python import sys"], capture_output=True, text=True)
    if probe.returncode or "Error" in probe.stdout + probe.stderr:
        return ["this gdb has no Python support"]
    if not shutil.which(objdump):
        return [f"{objdump} is not installed: it comes with the mingw-w64 binutils"]
    if not attach_allowed():
        return ["/proc/sys/kernel/yama/ptrace_scope forbids attaching to a process outside this one: "
                "set it to 0 or run as root"]
    return []


def trace(args, env):
    """Run gdb until the tracer detaches; an interrupt or a termination request ends the trace cleanly."""
    stop = args.out / "stop"
    commands = ["-ex", "set pagination off", "-ex", "set confirm off", "-ex", "set print thread-events off",
                # "print" matters: gdb does not stop on a signal that it is told not to print
                "-ex", "handle all nostop noprint pass", "-ex", "handle SIGTRAP stop print nopass",
                "-ex", f"handle SIG{WAKE_SIGNAL} stop print nopass",
                "-ex", f"attach {args.pid}", "-ex", f"python import runpy; runpy.run_path(r'{HERE / 'fttrace.py'}')"]
    with open(args.out / "gdb.log", "w") as log:
        tracer = subprocess.Popen([shutil.which("gdb"), "-q", "-nx", "-batch", *commands],
                                  env=env, stdout=log, stderr=subprocess.STDOUT)

        def request_stop(*_):
            stop.touch()

        previous = signal.signal(signal.SIGTERM, request_stop)
        try:
            tracer.wait()
        except KeyboardInterrupt:
            stop.touch()          # gdb got the interrupt as well; the file also ends a trace that survives it
            tracer.wait()
        finally:
            signal.signal(signal.SIGTERM, previous)
    stop.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pid", type=int, required=True, help="the game process (java.exe under Wine)")
    parser.add_argument("--dll", type=Path, required=True, help="the freetype.dll that the process has mapped")
    parser.add_argument("--out", type=Path, required=True, help="directory for sites.json, trace.tsv, gdb.log, analysis.txt")
    parser.add_argument("--size", type=lambda value: int(value, 0), default=832, help="block size to trace (default: 832)")
    parser.add_argument("--limit", type=float, default=340, help="seconds until the tracer detaches (default: 340)")
    parser.add_argument("--objdump", default="x86_64-w64-mingw32-objdump", help="objdump that reads PE files")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(HERE))
    import analyze
    import sites

    problems = check_requirements(args.objdump)
    if not Path(f"/proc/{args.pid}").exists():
        problems.append(f"process {args.pid} does not exist")
    else:
        mapped = mapped_library(args.pid, args.dll.name)
        if not mapped:
            problems.append(f"{args.dll.name} is not mapped in process {args.pid}: "
                            "start once the game window is on screen")
        elif digest(mapped) != digest(args.dll):
            problems.append(f"the process maps another build of the library ({mapped})")
    if problems:
        sys.exit("run_trace:\n  " + "\n  ".join(problems))

    args.out.mkdir(parents=True, exist_ok=True)
    try:
        for line in sites.build(args.dll, args.out / "sites.json", args.size, args.objdump):
            print(line, flush=True)
    except (OSError, ValueError, IndexError, StopIteration) as error:
        sys.exit(f"run_trace: sites: {error}")
    env = {**os.environ, "FTTRACE_OUT": str(args.out / "trace.tsv"), "FTTRACE_SITES": str(args.out / "sites.json"),
           "FTTRACE_SIZE": str(args.size), "FTTRACE_LIMIT": str(args.limit), "FTTRACE_STOP": str(args.out / "stop")}
    started = time.time()
    trace(args, env)
    for line in (args.out / "gdb.log").read_text(errors="replace").splitlines():
        if "[fttrace]" in line or "rror" in line:
            print(line, flush=True)
    description, rows = analyze.load(args.out / "trace.tsv")
    summary = analyze.summarise(rows, analyze.fixed_sites(args.out / "sites.json", args.size), 0x350)
    (args.out / "analysis.txt").write_text("\n".join(summary) + "\n")
    print(f"trace time {time.time() - started:.0f} s")
    for line in summary:
        print(line)
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
