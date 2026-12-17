#!/usr/bin/env python3
"""Show the out-of-bounds access of Ins_SHZ in FreeType 2.14.3 natively on Linux.

Both releases, 2.14.3 (vulnerable) and 2.15.0 (fixed), are built with the address
sanitizer. oobprobe.c then replays the FreeType calls that the Minecraft 26.3 client
makes for the TrueType font providers of a resource pack, and the sanitizer reports
what the font bytecode does to the memory of the process. A third build of 2.14.3
prints the zone that Ins_SHZ moves. Nothing is executed beyond that: this shows the
memory error, not an exploit.

    python3 lab/linux-asan/asan.py --fonts DIR [--work DIR] [--faces 144] [--keep-raw]
                                   [--example FILE] [--rebuild]

DIR holds deferred-000.ttf .. deferred-143.ttf of a pack with the layout of the
minecraft2shell pack; the fonts are read as they are. Needs clang with its sanitizer
runtime, cmake, make and, for readable reports, addr2line or llvm-symbolizer
(Alpine: clang22 compiler-rt cmake binutils). About 130 MB go into the work directory
(default: ~/.cache/ncs_minacraft_rce/linux-asan); the Internet is needed once for the
two source archives.
"""
import argparse
import collections
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
RELEASES = {
    "2.14.3": "36bc4f1cc413335368ee656c42afca65c5a3987e8768cc28cf11ba775e785a5f",
    "2.15.0": "93cd47eb719c325107f2d3cf087d06299e944c3b48a40b55537302304dea1dd5",
}
VULNERABLE, FIXED = "2.14.3", "2.15.0"
ARCHIVE = "https://download.savannah.gnu.org/releases/freetype/freetype-{version}.tar.xz"
# Without optimisation the read and the write of a coordinate are separate instructions,
# so the sanitizer reports both; at -O1 they are one instruction and only the read is reported.
FLAGS = ["-fsanitize=address", "-fsanitize-recover=address", "-fno-omit-frame-pointer", "-g", "-O0"]
# The redzone is the poisoned area behind every heap block. With the default of 128 bytes for a
# block of this size only the first 8 of the 27 points beyond the buffer are seen; the rest lie
# in the block that follows it.
BASE = "detect_leaks=0:redzone=512"
SEPARATOR = "=" * 72
GEOMETRY = "NCS_SHZ_DEBUG"

# Two small additions to the sources of 2.14.3: the glyph loader records every point buffer it
# allocates, and Ins_SHZ prints the zone it is about to move, located in that buffer.
PATCHES = (
    ("src/base/ftgloadr.c", "  FT_BASE_DEF( FT_Error )\n  FT_GlyphLoader_CheckPoints(", '''  #define NCS_MAX_BUFFERS 8192
  FT_Vector* ncs_bases[NCS_MAX_BUFFERS];
  FT_UInt    ncs_caps[NCS_MAX_BUFFERS];
  unsigned   ncs_count;

  /* In which of the recorded point buffers `cur` lies: the offset in points, or -1. */
  FT_Int32
  ncs_locate( FT_Vector*  cur,
              FT_UInt*    capacity )
  {
    unsigned  i;

    for ( i = ncs_count; i-- > 0; )
    {
      FT_Vector* base = ncs_bases[i];

      if ( cur >= base && cur < base + ncs_caps[i] )
      {
        *capacity = ncs_caps[i];
        return (FT_Int32)( cur - base );
      }
    }
    *capacity = 0;
    return -1;
  }


  FT_BASE_DEF( FT_Error )
  FT_GlyphLoader_CheckPoints('''),
    ("src/base/ftgloadr.c", "      adjust = 1;\n      loader->max_points = new_max;\n", '''      adjust = 1;
      loader->max_points = new_max;
      if ( ncs_count < NCS_MAX_BUFFERS )
      {
        ncs_bases[ncs_count] = base->points;
        ncs_caps[ncs_count]  = new_max;
        ncs_count++;
      }
'''),
    ("src/truetype/ttinterp.c", "#include <freetype/internal/ftcalc.h>\n", '''#include <stdio.h>
#include <stdlib.h>

  extern FT_Int32 ncs_locate( FT_Vector* cur, FT_UInt* capacity );

#include <freetype/internal/ftcalc.h>
'''),
    ("src/truetype/ttinterp.c", "    /* XXX: UNDOCUMENTED! SHZ doesn't touch the points */\n    for ( i = 0; i < limit; i++ )\n",
     '''    if ( getenv( "NCS_SHZ_DEBUG" ) )
    {
      FT_UInt  capacity;
      FT_Int32 at = ncs_locate( exc->zp2.cur, &capacity );

      fprintf( stderr, "SHZ zone=%d zone_points=%u zone_contours=%d zone_at_point=%d limit=%u "
               "buffer_points=%u dx=%ld dy=%ld\\n",
               exc->GS.gep2, exc->zp2.n_points, (int)exc->zp2.n_contours, (int)at, (unsigned)limit,
               capacity, (long)dx, (long)dy );
    }

    /* XXX: UNDOCUMENTED! SHZ doesn't touch the points */
    for ( i = 0; i < limit; i++ )
'''))


def run(command, env=None):
    result = subprocess.run([str(part) for part in command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace", env=env)
    return result.returncode, result.stdout


def digest(path):
    checksum = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            checksum.update(block)
    return checksum.hexdigest()


def unpack(version, work, directory):
    """Extract a verified source archive into `directory`; returns the root of the tree."""
    archive = work / "dl" / f"freetype-{version}.tar.xz"
    archive.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(4):
        if not (archive.is_file() and digest(archive) == RELEASES[version]):
            request = urllib.request.Request(ARCHIVE.format(version=version),
                                             headers={"User-Agent": "ncs_minacraft_rce-asan/1.0"})
            try:
                with urllib.request.urlopen(request, timeout=120) as response, open(archive, "wb") as target:
                    shutil.copyfileobj(response, target, 1 << 20)
            except OSError as error:
                print(f"  download of FreeType {version} failed ({error}), attempt {attempt + 1} of 4", flush=True)
                time.sleep(2 + 2 * attempt)
                continue
        if digest(archive) != RELEASES[version]:
            archive.unlink()
            sys.exit(f"freetype-{version}.tar.xz has another SHA-256 than the pinned one")
        directory.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive) as source:
            source.extractall(directory, filter="data")
        return directory / f"freetype-{version}"
    sys.exit(f"could not download FreeType {version}")


def build(source, directory, label):
    """A static library with the sanitizer; returns (include directories, library)."""
    library = directory / "libfreetype.a"
    if directory.is_dir():
        shutil.rmtree(directory)
    code, output = run(["cmake", "-S", source, "-B", directory, "-G", "Unix Makefiles",
                        "-DBUILD_SHARED_LIBS=OFF", "-DCMAKE_BUILD_TYPE=None", f"-DCMAKE_C_FLAGS={' '.join(FLAGS)}",
                        "-DFT_DISABLE_ZLIB=TRUE", "-DFT_DISABLE_BZIP2=TRUE", "-DFT_DISABLE_PNG=TRUE",
                        "-DFT_DISABLE_HARFBUZZ=TRUE", "-DFT_DISABLE_BROTLI=TRUE"])
    if code:
        sys.exit(f"cmake failed for {label}:\n{output[-3000:]}")
    print(f"  building {label} ...", flush=True)
    code, output = run(["cmake", "--build", directory, "--parallel", str(min(os.cpu_count() or 2, 8))])
    if code or not library.is_file():
        sys.exit(f"the build of {label} failed:\n{output[-3000:]}")
    return [directory / "include", source / "include"], library


def compile_probe(includes, library, binary):
    binary.parent.mkdir(parents=True, exist_ok=True)
    code, output = run(["clang", *FLAGS, "-Wall", "-Wextra", *(f"-I{path}" for path in includes),
                        "-o", binary, HERE / "oobprobe.c", library])
    if code:
        sys.exit(f"oobprobe.c does not compile:\n{output[-3000:]}")
    return binary


def probe(version, work, rebuild):
    """The probe against a release, built once and kept."""
    binary, library = work / "bin" / f"oobprobe-{version}", work / "build" / version / "libfreetype.a"
    if not rebuild and binary.is_file() and library.is_file():
        return binary
    source = work / "src" / f"freetype-{version}"
    if not source.is_dir():
        unpack(version, work, work / "src")
    includes, library = build(source, work / "build" / version, f"FreeType {version}")
    return compile_probe(includes, library, binary)


def geometry_probe(work):
    """The vulnerable release with the two additions that show the zone of Ins_SHZ."""
    source = unpack(VULNERABLE, work, work / "geometry")
    for relative, old, new in PATCHES:
        path = source / relative
        text = path.read_text()
        if text.count(old) != 1:
            sys.exit(f"the sources of FreeType {VULNERABLE} do not match the patch of {relative}")
        path.write_text(text.replace(old, new))
    includes, library = build(source, work / "geometry-build", f"FreeType {VULNERABLE} with the zone printout")
    return compile_probe(includes, library, work / "bin" / "oobprobe-geometry")


def symbolizer_options():
    if shutil.which("llvm-symbolizer"):
        return BASE
    addr2line = shutil.which("addr2line")
    return f"{BASE}:external_symbolizer_path={addr2line}" if addr2line else BASE + ":symbolize=0"


def replay(binary, fonts, faces, options, extra=None):
    """Run the probe; returns (exit code, output without the noise of the symbolizer)."""
    code, output = run([binary, fonts, faces], env={**os.environ, "ASAN_OPTIONS": options, **(extra or {})})
    return code, "".join(line for line in output.splitlines(keepends=True) if "DWARF error" not in line)


def tally(output):
    """What the sanitizer reported: stages, faces, kinds of access, distances from the block."""
    stages, faces, points = collections.Counter(), collections.defaultdict(set), collections.defaultdict(set)
    block_sizes, access = collections.Counter(), collections.Counter()
    face = stage = None
    active = False
    for line in output.splitlines():
        found = re.match(r"LOAD face=(\d+) stage=(\S)", line)
        if found:
            face, stage, active = int(found.group(1)), found.group(2), False
            continue
        if "ERROR: AddressSanitizer:" in line:
            access["reports"] += 1
            stages[stage] += 1
            faces[stage].add(face)
            active = True
            continue
        if not active:
            continue
        if line.startswith("SUMMARY: AddressSanitizer"):
            active = False
        elif (found := re.match(r"(READ|WRITE) of size (\d+)", line)):
            access[found.group(1).lower()] += 1
        elif (found := re.match(r"0x[0-9a-f]+ is located (\d+) bytes (?:after|to the right of) (\d+)-byte region", line)):
            block_sizes[int(found.group(2))] += 1
            points[face].add(int(found.group(1)))
    loads = re.findall(r"^RESULT .*stage=(\S) error=(\d+)", output, flags=re.M)
    sizes = collections.Counter(len(group) for group in points.values())
    return {
        "reports": access["reports"],
        "reads": access["read"],
        "writes": access["write"],
        "stages": dict(stages),
        "faces": {name: len(group) for name, group in faces.items()},
        "block_bytes": sorted(block_sizes),
        "farthest_bytes": max((max(group) for group in points.values() if group), default=0),
        "points_histogram": dict(sorted(sizes.items())),
        "load_errors": sum(int(error) != 0 for _, error in loads),
        "loads": len(loads),
    }


def zones(output):
    """The zones that Ins_SHZ moved, by stage of the replay: {(stage): Counter(record)}."""
    stage, found = None, collections.defaultdict(collections.Counter)
    for line in output.splitlines():
        load = re.match(r"LOAD face=\d+ stage=(\S)", line)
        if load:
            stage = load.group(1)
        elif line.startswith("SHZ "):
            found[stage][tuple(sorted(dict(part.split("=") for part in line[4:].split()).items(),
                                        key=lambda item: "zone_at_point limit buffer_points zone_points zone_contours "
                                                         "zone dx dy".split().index(item[0])))] += 1
    return found


def clean(text, *prefixes):
    """Drop process ids, raw addresses, symbolizer noise and the shadow dump; shorten paths."""
    lines = []
    for line in text.splitlines():
        line = re.sub(r"^==\d+==", "", line)
        line = re.sub(r" at pc 0x[0-9a-f]+ bp 0x[0-9a-f]+ sp 0x[0-9a-f]+", "", line)
        line = re.sub(r"^(\s*#\d+) 0x[0-9a-f]+ in ", r"\1 ", line)
        line = re.sub(r" \(discriminator \d+\)", "", line)
        line = re.sub(r" \S*/home/buildozer/\S+", "", line)
        for prefix in prefixes:
            line = line.replace(str(prefix) + "/", "")
        lines.append(line)
    return lines


def first_reports(output, count, *prefixes):
    """The first `count` reports, each stack cut after the frame of main and without the shadow dump."""
    reports, report, skip_frames = [], None, False
    for line in clean(output, *prefixes):
        if line.startswith("ERROR: AddressSanitizer"):
            report, skip_frames = [line], False
            reports.append(report)
            continue
        if not report:
            continue
        if line.startswith(SEPARATOR) or line.startswith("Shadow byte legend"):
            report = None
            continue
        if re.match(r"\s+0x[0-9a-f]+: ", line) or line.startswith("Shadow bytes around"):
            continue
        if re.match(r"\s+#\d+ ", line):
            if skip_frames:
                continue
            skip_frames = bool(re.match(r"\s+#\d+ main ", line))
            if "libc_start_main" in line or "<unknown module>" in line:
                skip_frames = True
                continue
        else:
            skip_frames = False
        report.append(line)
    text = ""
    for report in reports[:count]:
        text += "\n".join(report).strip("\n") + "\n\n"
    return text.strip("\n")


def load_in_progress(output, index):
    """The LOAD line of the glyph whose load raised report number `index` (counting from 0)."""
    last, seen = None, -1
    for line in output.splitlines():
        if line.startswith("LOAD "):
            last = line
        elif "ERROR: AddressSanitizer:" in line:
            seen += 1
            if seen == index:
                return last
    return last


def plural(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def describe(label, faces, code, numbers):
    text = (f"FreeType {numbers['version']}, {label}: exit code {code}, {plural(numbers['reports'], 'report')} "
            f"({plural(numbers['reads'], 'read')}, {plural(numbers['writes'], 'write')} of 8 bytes)")
    if numbers["reports"]:
        sizes = " and ".join(map(str, numbers["block_bytes"]))
        placement = "; ".join(f"{plural(count, 'face')} with {plural(size, 'point')} beyond blocks of {sizes} bytes"
                              for size, count in numbers["points_histogram"].items())
        text += (f", all in phase {', '.join(numbers['stages'])}, on {sum(numbers['faces'].values())} of {faces} faces; "
                 f"{placement}; the farthest starts {numbers['farthest_bytes']} bytes past the end")
    return text + f"; {numbers['loads'] - numbers['load_errors']} of {numbers['loads']} glyph loads without error"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fonts", type=Path, required=True, help="directory with deferred-000.ttf .. of the pack")
    parser.add_argument("--work", type=Path, default=Path.home() / ".cache" / "ncs_minacraft_rce" / "linux-asan")
    parser.add_argument("--faces", type=int, default=144)
    parser.add_argument("--keep-raw", action="store_true", help="also keep the outputs of the runs that show every access")
    parser.add_argument("--example", type=Path, help="write the trimmed reports and the numbers to this file")
    parser.add_argument("--rebuild", action="store_true", help="build both releases again")
    args = parser.parse_args(argv)
    for tool in ("clang", "cmake", "make"):
        if not shutil.which(tool):
            sys.exit(f"{tool} is not installed")
    if not list(args.fonts.glob("deferred-*.ttf")):
        sys.exit(f"no deferred-NNN.ttf in {args.fonts}")
    work = args.work.expanduser()
    reports = work / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    fonts = args.fonts.resolve()

    print("building", flush=True)
    binaries = {version: probe(version, work, args.rebuild) for version in RELEASES}
    symbolized, plain = symbolizer_options(), BASE + ":halt_on_error=0:symbolize=0:suppress_equal_pcs=false"
    results, saved, geometry = [], {}, {}

    runs = [
        (VULNERABLE, "first error of all faces", args.faces, symbolized, "halt", True),
        (VULNERABLE, "first face, read then write", 1, symbolized + ":halt_on_error=0", "read-write", True),
        (VULNERABLE, "every access of all faces", args.faces, plain, "all", False),
        (VULNERABLE, "the same with the default redzone", args.faces, plain.replace(":redzone=512", ""), "default-redzone", False),
        (FIXED, "every access of all faces", args.faces, plain, "all", True),
    ]
    for version, label, faces, options, name, keep in runs:
        print(f"FreeType {version}: {label} ...", flush=True)
        code, output = replay(binaries[version], fonts, faces, options)
        numbers = tally(output)
        numbers["version"] = version
        results.append((label, faces, code, numbers))
        if keep or args.keep_raw:
            saved[f"{name}-{version}.txt"] = output
            (reports / f"oob-{name}-{version}.txt").write_text(output)

    print(f"FreeType {VULNERABLE}: the zone that Ins_SHZ moves ...", flush=True)
    code, output = replay(geometry_probe(work), fonts, args.faces, BASE + ":halt_on_error=0:symbolize=0", {GEOMETRY: "1"})
    (reports / f"oob-zones-{VULNERABLE}.txt").write_text(output)
    geometry = zones(output)

    print(f"\n{'FreeType':8} {'run':34} {'faces':>5} {'exit':>4} {'reports':>8} {'reads':>6} {'writes':>6}  phases")
    for label, faces, code, numbers in results:
        print(f"{numbers['version']:8} {label:34} {faces:5d} {code:4d} {numbers['reports']:8d} {numbers['reads']:6d} "
              f"{numbers['writes']:6d}  {', '.join(numbers['stages']) or '-'}")
    for stage in ("@", "F", "A"):
        for record, count in sorted(geometry[stage].items()):
            values = dict(record)
            print(f"Ins_SHZ in phase {stage}, {count} times: zone {values['zone']} with {values['zone_points']} points and "
                  f"{values['zone_contours']} contour, limit {values['limit']}, the zone begins at point "
                  f"{values['zone_at_point']} of a buffer of {values['buffer_points']} points, "
                  f"dx {int(values['dx']):+d}, dy {int(values['dy']):+d}")
    print(f"\nreports and outputs: {reports}")

    if args.example:
        vulnerable = [numbers for label, _, _, numbers in results if numbers["version"] == VULNERABLE]
        control = [numbers for _, _, _, numbers in results if numbers["version"] == FIXED][-1]
        zone = dict(next(iter(geometry["A"])))
        last = int(zone["zone_at_point"]) + int(zone["limit"]) - 1
        beyond, beyond_last = last + 1 - int(zone["buffer_points"]), (last - int(zone["buffer_points"])) * 16
        lines = [
            "Out-of-bounds access of Ins_SHZ in FreeType 2.14.3, shown by the address sanitizer on Linux",
            SEPARATOR,
            "",
            "oobprobe (lab/linux-asan/oobprobe.c) replays the FreeType calls of the Minecraft 26.3 client on",
            f"the {args.faces} fonts of the minecraft2shell pack, unmodified, against FreeType built with",
            f"`clang {' '.join(FLAGS)}`.",
            "Produced by `python3 lab/linux-asan/asan.py --fonts DIR`; the run uses a redzone of 512 bytes.",
            "",
            "On this 64-bit build FT_Pos is 8 bytes and FT_Vector 16, so the 104-point buffer is 1664",
            "bytes; on the Windows client, where FT_Vector is 8 bytes, it is 0x340 bytes. The geometry in",
            "points is the same.",
            "",
            "1. The first error: while face 0 loads the glyph of the trigger character, a coordinate is read",
            "   past the end of the point buffer; the same instruction writes it back right after",
            "-" * 78,
            load_in_progress(saved[f"halt-{VULNERABLE}.txt"], 0),
            first_reports(saved[f"halt-{VULNERABLE}.txt"], 1, work, HERE.parents[1]),
            "",
            "2. The same point with the sanitizer set to continue: the read, then the write of 8 bytes",
            "-" * 78,
            first_reports(saved[f"read-write-{VULNERABLE}.txt"], 2, work, HERE.parents[1]),
            "",
            "3. What is moved, and how far",
            "-" * 78,
            "Ins_SHZ runs only in phase A, the glyph of the character that triggers the PoC: "
            f"{sum(geometry['A'].values())} times for {args.faces} faces,",
            "never while the pack is applied and never in phase F. The zone it moves there has "
            f"{zone['zone_points']} points and {zone['zone_contours']} contour.",
            f"The limit of its loop is {zone['limit']}, taken from the end of that contour, and the zone begins at point "
            f"{zone['zone_at_point']} of the {zone['buffer_points']}-point",
            f"buffer of the face. The loop therefore moves points {zone['zone_at_point']} to {last}: {beyond} of them lie "
            f"beyond the buffer, and the last starts {beyond_last} bytes past its end.",
            f"Each x coordinate is changed by dx = {int(zone['dx']):+d} (0x{abs(int(zone['dx'])):x}, two pixels in 26.6 "
            "format); the next SHZ of the same glyph program",
            "changes it back. Every glyph load returns a glyph of 1x1 pixels without an error: nothing outside the",
            "sanitizer notices it.",
            "",
        ]
        lines += [describe(label, faces, code, numbers) for label, faces, code, numbers in results]
        seen = min(vulnerable[3]["points_histogram"]) if vulnerable[3]["reports"] else 0
        if 0 < seen < max(vulnerable[2]["points_histogram"]):
            lines += [
                "",
                f"The run with the default redzone reports fewer accesses: with 128 bytes of poisoned memory behind a",
                f"block of this size only the first {seen} points beyond the buffer are seen. The other "
                f"{max(vulnerable[2]['points_histogram']) - seen} lie beyond that, in memory the sanitizer holds",
                "for valid: what the allocator puts after the point buffer.",
            ]
        lines += [
            "",
            f"The fixed release {FIXED} answers the same {control['loads']} loads with a glyph and "
            f"{plural(control['reports'], 'report')}.",
        ]
        write_example(args.example, lines)
        print(f"example written: {args.example}")
    return 0


def write_example(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip("\n") + "\n")


if __name__ == "__main__":
    sys.exit(main())
