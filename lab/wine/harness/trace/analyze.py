#!/usr/bin/env python3
"""Summarise an allocation trace: how the blocks of the traced size lie next to each other.

    python3 lab/wine/harness/trace/analyze.py DIR/trace.tsv [--sites DIR/sites.json] [--need 0x350]

The minecraft2shell PoC needs the interpreter context of a face, a block of
fixed size that one call site requests, exactly NEED bytes above the 104-point
buffer of that face, a block whose size is computed. The table shows which call
sites returned blocks, how far neighbouring blocks are apart, and how many
blocks have such a context at that distance.
"""
import argparse
import collections
import json
import sys
from pathlib import Path


def load(path):
    """(description from the comment line, rows)."""
    rows, description = [], {}
    for line in Path(path).read_text().splitlines():
        if line.startswith("#"):
            description = dict(part.split("=", 1) for part in line[1:].split())
        elif line.strip():
            stamp, thread, kind, size, block, old, site, chain = (line.split("\t") + [""] * 8)[:8]
            rows.append((float(stamp), int(thread), kind, int(size), int(block, 16), int(site, 16), chain))
    return description, rows


def fixed_sites(path, size):
    """RVAs of the call sites that request SIZE with a fixed immediate."""
    if not path or not Path(path).is_file():
        return set()
    sites = json.loads(Path(path).read_text())["sites"]
    return {site["call"] for site in sites if site["constant"] == size}


def summarise(rows, fixed, need):
    lines = []
    if not rows:
        return ["no blocks traced"]
    size = rows[0][3]
    span = rows[-1][0] - rows[0][0]
    lines.append(f"blocks of {size} bytes: {len(rows)} in {span:.1f} s; "
                 f"alloc {sum(1 for r in rows if r[2] == 'alloc')}, realloc {sum(1 for r in rows if r[2] == 'realloc')}; "
                 f"threads {len({r[1] for r in rows})}")
    lines.append("call sites that returned such a block:")
    for site, count in collections.Counter(r[5] for r in rows).most_common():
        lines.append(f"  {site:#8x}  {'fixed size' if site in fixed else 'computed size':13s}  {count}")
    live = {}
    for row in rows:
        live[row[4]] = row
    blocks = sorted(block for block in live if block)
    gaps = collections.Counter(b - a for a, b in zip(blocks, blocks[1:]))
    if gaps:
        stride = gaps.most_common(1)[0][0]
        multiples = sum(number for gap, number in gaps.items() if stride and gap % stride == 0)
        lines.append("distance between neighbouring blocks (sorted addresses):")
        lines.append("  " + "  ".join(f"{gap:#x}: {number}" for gap, number in sorted(gaps.items(), key=lambda item: -item[1])[:8]))
        lines.append(f"  {multiples} of {sum(gaps.values())} gaps are multiples of {stride:#x}, the most frequent distance; "
                     f"the others are not")
    lines.append("offsets of the addresses modulo 0x20: "
                 + ", ".join(sorted({f"{block % 0x20:#x}" for block in blocks})))
    # on one thread a block of computed size follows the block of fixed size requested before it
    pairings = collections.Counter()
    last_fixed = {}
    for row in rows:
        if row[5] in fixed:
            last_fixed[row[1]] = row[4]
        elif row[1] in last_fixed:
            pairings[row[4] - last_fixed.pop(row[1])] += 1
    lines.append("on one thread, computed-size block minus the fixed-size block requested before it:")
    lines.append("  " + "  ".join(f"{gap:#x}: {number}" for gap, number in sorted(pairings.items(), key=lambda item: -item[1])[:8]))
    computed = [row for row in live.values() if row[5] not in fixed]
    with_context = sum(1 for row in computed if live.get(row[4] + need, (None,) * 6)[5] in fixed)
    any_block = sum(1 for block in blocks if block + need in live)
    lines.append(f"computed-size blocks with a fixed-size block exactly {need:#x} above, which the PoC needs: {with_context} "
                 f"of {len(computed)}")
    lines.append(f"blocks with any traced block exactly {need:#x} above: {any_block} of {len(blocks)}")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("trace", type=Path, help="trace.tsv written by fttrace.py")
    parser.add_argument("--sites", type=Path, help="sites.json of the same run (default: next to the trace)")
    parser.add_argument("--need", type=lambda value: int(value, 0), default=0x350,
                        help="distance the PoC needs between point buffer and context (default: 0x350)")
    args = parser.parse_args(argv)
    description, rows = load(args.trace)
    size = int(description.get("size", rows[0][3] if rows else 0))
    sites = args.sites or args.trace.with_name("sites.json")
    for line in summarise(rows, fixed_sites(sites, size), args.need):
        print(line)
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
