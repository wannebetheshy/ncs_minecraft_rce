#!/usr/bin/env python3
"""Cut the demo clip of a run from its recording of the guest display.

    python3 make-clip.py RUN_DIR OUT.mp4 [--start HH:MM:SS]

RUN_DIR holds vm-display.mp4 and run.log, as host.py writes them. --start is
the time at which the recording began (default: the SERVER_READY line of
run.log). The clip shows the start of the game with the download of the pack,
the join, phase F sped up, and phase A at real speed up to the Calculator and
the exit of the game. The unscaled last minute is written next to the clip as
OUT-rce-moment.mp4.
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path


def clock(text):
    h, m, s = (int(part) for part in text.split(":"))
    return h * 3600 + m * 60 + s


def marks(log):
    found = {}
    for line in log.read_text(errors="replace").splitlines():
        stamp = re.match(r"\[(\d\d:\d\d:\d\d)\] (.*)", line)
        if not stamp:
            continue
        moment, text = clock(stamp.group(1)), stamp.group(2)
        for key, pattern in (("server", "SERVER_READY"), ("recording", "RECORDING_STARTED"), ("launch", "CLIENT_LAUNCHED"),
                             ("pack", "PACK_SERVED"), ("join", "CLIENT_JOINED"), ("ready", "STOCK_CLIENT_PACK_READY"),
                             ("f", "phase F begins"), ("a", "phase A begins"), ("end", "RESULT_FILE")):
            if text.startswith(pattern) and key not in found:
                found[key] = moment
    return found


def left_game(log):
    """Time at which the player left the server (the game process was gone), or None."""
    for line in log.read_text(errors="replace").splitlines():
        found = re.match(r"\[(\d\d:\d\d:\d\d)\] .* left the game", line)
        if found:
            return clock(found.group(1))
    return None


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--start", help="time at which the recording began, HH:MM:SS")
    parser.add_argument("--font", default="/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    args = parser.parse_args(argv)
    recording = args.run / "vm-display.mp4"
    marks_ = marks(args.run / "run.log")
    for key in ("launch", "pack", "join", "f", "a"):
        if key not in marks_:
            sys.exit(f"run.log has no line for {key}: the run did not get that far")
    if args.start:
        first = clock(args.start)
    elif "recording" in marks_:
        first = marks_["recording"]
    elif "server" in marks_:
        first = marks_["server"] + 1
    else:
        sys.exit("give --start: run.log has no SERVER_READY line")
    length = duration(recording)
    at = lambda key: max(0.0, marks_[key] - first)
    parts = [
        (at("launch") + 6, 8, 1, "The stock client 26.3 starts and downloads the pack of the server"),
        (at("join") - 2, 5, 1, "In the world with the pack active"),
        (at("f") - 1, at("a") - at("f") + 1, 24, "Phase F: 144 actionbars on 144 fonts (24x)"),
    ]
    left = left_game(args.run / "server.log")
    if left is not None:
        gone = left - first
        # the last seconds before the game exits and the Calculator comes up stay at real speed
        cut = max(at("a") + 10, gone - 14)
        parts.append((at("a") - 2, cut - at("a") + 2, 8, "Phase A: the glyph that carries the payload, on 144 fonts (8x)"))
        parts.append((cut, length - cut, 1, "Real speed: the game starts Calculator and exits"))
    else:
        parts.append((at("a") - 2, length - at("a") + 2, 1, "Phase A at real speed, until the game starts Calculator and exits"))
    work = args.out.parent / (args.out.stem + "-captions")
    work.mkdir(parents=True, exist_ok=True)
    filters, inputs = [], []
    for index, (start, span, speed, caption) in enumerate(parts):
        span = max(1.0, min(span, length - start))
        inputs += ["-ss", f"{start:.2f}", "-t", f"{span:.2f}", "-i", str(recording)]
        rate = "fps=30" if speed == 1 else f"setpts=PTS/{speed},fps=30"
        shown = caption.replace("(24x)", f"({speed}x)")
        # the caption goes through a file: a colon in the text would end an option of the filter
        (work / f"caption{index}.txt").write_text(shown + "\n", encoding="utf-8")
        filters.append(f"[{index}:v]{rate},drawtext=fontfile={args.font}:textfile={work / f'caption{index}.txt'}:"
                       "fontcolor=white:fontsize=26:box=1:boxcolor=black@0.6:boxborderw=12:x=40:y=h-70[v%d]" % index)
    count = len(parts)
    filters.append("".join(f"[v{i}]" for i in range(count)) + f"concat=n={count}:v=1:a=0[out]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex", ";".join(filters),
                    "-map", "[out]", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(args.out)], check=True)
    moment = args.out.with_name(args.out.stem + "-rce-moment.mp4")
    begin = max(0.0, length - 60)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{begin:.2f}", "-i", str(recording),
                    "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                    str(moment)], check=True)
    print(f"recording {length:.1f} s from {time.strftime('%H:%M:%S', time.gmtime(first))} UTC")
    for (start, span, speed, caption) in parts:
        print(f"  {start:7.2f} s + {span:6.2f} s  x{speed:<2} {caption}")
    print(f"clip {duration(args.out):.1f} s -> {args.out}")
    print(f"unscaled last minute -> {moment}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
