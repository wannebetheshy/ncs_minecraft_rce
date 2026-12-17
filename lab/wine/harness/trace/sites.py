#!/usr/bin/env python3
"""List the places where freetype.dll calls its memory manager.

The stock FreeType of lwjgl-freetype 3.4.3 does not allocate through libc.
Its default memory manager jumps straight to HeapAlloc and HeapReAlloc, and
the linker inlined those calls into every allocation site of the library.
Such a site looks like this:

    mov  rXX, QWORD PTR [rY + 0x8]      memory->alloc:   rcx = memory, edx = size
 or mov  rXX, QWORD PTR [rY + 0x18]     memory->realloc: rcx = memory,
                                       edx = old size, r8d = new size, r9 = block
    ...                                 at most four instructions, none writing rXX
    call rXX
    <return address: rax is the block, or NULL>

    python3 lab/wine/harness/trace/sites.py --dll freetype.dll --out sites.json [--size 832]

Only sites whose size is SIZE or computed at run time are kept: the others can
never ask for a block of that size. Every site is checked against the function
boundaries of the PE file, because a linear sweep over a whole section also
decodes data as instructions.
"""
import argparse
import bisect
import hashlib
import json
import re
import struct
import subprocess
import sys
from pathlib import Path

DEFAULT_OBJDUMP = "x86_64-w64-mingw32-objdump"
INSTRUCTION = re.compile(r"^[ \t]*([0-9a-f]+):[ \t]+(\S+)(?:[ \t]+(.*?))?[ \t]*(?:#.*)?$", re.MULTILINE)
CALL = re.compile(r"r[a-z0-9]+")
LOAD = re.compile(r"(r[a-z0-9]+),QWORD PTR \[r[a-z0-9]+\+(0x8|0x18)\]")
SIZE_REGISTERS = {"edx": ("edx", "rdx", "dx", "dl", "dh"), "r8d": ("r8d", "r8", "r8w", "r8b")}
WRITES = {"mov", "movzx", "movsx", "movsxd", "lea", "xor", "add", "sub", "shl", "shr", "sar", "imul",
          "and", "or", "pop"}


def instructions(listing):
    """(address, mnemonic, operands) for every line of an objdump listing."""
    found = []
    for match in INSTRUCTION.finditer(listing):
        found.append((int(match.group(1), 16), match.group(2), match.group(3) or ""))
    return found


def fixed_size(code, call, size_register):
    """The size when the site loads it as an immediate; None when it is computed."""
    names = SIZE_REGISTERS[size_register]
    for index in range(call - 1, max(call - 9, -1), -1):
        mnemonic, operands = code[index][1], code[index][2]
        if operands.split(",")[0].strip() in names and mnemonic in WRITES:
            immediate = re.fullmatch(rf"{size_register},(0x[0-9a-f]+)", operands)
            return int(immediate.group(1), 16) if mnemonic == "mov" and immediate else None
    return None


def find(code, size, image_base):
    """(kept sites, number of sites skipped because of another fixed size); addresses are RVAs."""
    sites, skipped = [], 0
    for call, (address, mnemonic, operands) in enumerate(code):
        if mnemonic != "call" or not CALL.fullmatch(operands):
            continue
        register = operands
        for index in range(call - 1, max(call - 6, -1), -1):
            load = LOAD.fullmatch(code[index][2]) if code[index][1] == "mov" else None
            if not load or load.group(1) != register:
                continue
            kind = "alloc" if load.group(2) == "0x8" else "realloc"
            between = code[index + 1:call]
            if any(mn in WRITES and op.split(",")[0] == register for _, mn, op in between):
                break
            constant = fixed_size(code, call, "edx" if kind == "alloc" else "r8d")
            if constant is None or constant == size:
                sites.append({"call": address - image_base, "back": code[call + 1][0] - image_base, "kind": kind,
                              "constant": constant, "register": register, "length": code[call + 1][0] - address})
            else:
                skipped += 1
            break
    return sites, skipped


def pe_layout(raw):
    """(image base, exception directory RVA and size, sections) of a PE32+ file."""
    header = struct.unpack_from("<I", raw, 0x3C)[0]
    if raw[header:header + 4] != b"PE\0\0" or struct.unpack_from("<H", raw, header + 24)[0] != 0x20B:
        raise ValueError("not a PE32+ file")
    count = struct.unpack_from("<H", raw, header + 6)[0]
    options = struct.unpack_from("<H", raw, header + 20)[0]
    image_base = struct.unpack_from("<Q", raw, header + 24 + 24)[0]
    directory = struct.unpack_from("<II", raw, header + 24 + 112 + 3 * 8)
    sections = [struct.unpack_from("<8sIIII", raw, header + 24 + options + 40 * index) for index in range(count)]
    return image_base, directory, sections


def file_offset(rva, sections):
    for _, vsize, va, rawsize, rawptr in sections:
        if va <= rva < va + max(vsize, rawsize):
            return rva - va + rawptr
    raise ValueError(f"RVA {rva:#x} is not in a section")


def functions_of(raw, sections, directory):
    """(begin, end) RVAs of the functions, from the exception directory."""
    pdata = file_offset(directory[0], sections)
    return sorted(struct.unpack_from("<II", raw, pdata + 12 * index) for index in range(directory[1] // 12))


def build(dll, out, size=832, objdump=DEFAULT_OBJDUMP):
    """Write the site list for a library file and return its summary lines."""
    dll, out = Path(dll), Path(out)
    raw = dll.read_bytes()
    image_base, directory, sections = pe_layout(raw)
    text = next(section for section in sections if section[0].rstrip(b"\0") == b".text")
    listing = subprocess.run([objdump, "-d", "-M", "intel", "--no-show-raw-insn", str(dll)],
                             capture_output=True, text=True)
    if listing.returncode != 0:
        raise ValueError(f"{objdump} could not disassemble {dll}: {listing.stderr.strip()[:120]}")
    code = instructions(listing.stdout)
    sites, skipped = find(code, size, image_base)
    functions = functions_of(raw, sections, directory)
    begins = [begin for begin, _ in functions]
    kept = []
    for site in sites:
        index = bisect.bisect_right(begins, site["call"]) - 1
        if index < 0 or not functions[index][0] <= site["call"] < functions[index][1]:
            continue
        begin = functions[index][0]
        part = subprocess.run([objdump, "-d", "-M", "intel", "--no-show-raw-insn",
                               f"--start-address={image_base + begin:#x}", f"--stop-address={image_base + site['call'] + 1:#x}",
                               str(dll)], capture_output=True, text=True).stdout
        addresses = [int(match.group(1), 16) for match in INSTRUCTION.finditer(part)]
        if addresses and addresses[-1] == image_base + site["call"]:
            kept.append(site)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"library": dll.name, "sha256": hashlib.sha256(raw).hexdigest(), "size": size,
                               "text": {"va": text[2], "size": text[1]}, "sites": kept}, indent=1) + "\n")
    return [f"call sites of memory->alloc and memory->realloc: {len(sites) + skipped}; "
            f"kept: {len(kept)} of {len(sites)} candidates "
            f"({sum(1 for s in kept if s['constant'] == size)} of fixed size {size}, "
            f"{sum(1 for s in kept if s['constant'] is None)} of computed size); "
            f"another fixed size: {skipped}",
            f"site list written to {out}"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dll", type=Path, required=True, help="the freetype.dll that the game has mapped")
    parser.add_argument("--out", type=Path, required=True, help="where to write the site list (JSON)")
    parser.add_argument("--size", type=lambda value: int(value, 0), default=832, help="block size of interest (default: 832)")
    parser.add_argument("--objdump", default=DEFAULT_OBJDUMP, help="objdump that reads PE files")
    args = parser.parse_args(argv)
    try:
        for line in build(args.dll, args.out, args.size, args.objdump):
            print(line)
    except (OSError, ValueError, IndexError, StopIteration) as error:
        sys.exit(f"sites: {error}")


if __name__ == "__main__":
    main()
