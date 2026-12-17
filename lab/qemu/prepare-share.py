#!/usr/bin/env python3
"""Build the directory that the guest downloads from: the game files and software OpenGL.

    python3 prepare-share.py --deps DIR [--out share]

DIR is the root prepared by lab/wine/prepare.py. The result is share/game-deps.zip
(the client 26.3, libraries, natives, assets and the Java runtime, stored without
compression) and share/mesa.zip (opengl32.dll and libgallium_wgl.dll of the Mesa
build for Windows, so the game can render without a graphics card).
"""
import argparse
import json
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

MESA_RELEASES = "https://api.github.com/repos/pal1000/mesa-dist-win/releases/latest"
USER_AGENT = "ncs_minacraft_rce-lab/1.0"
PARTS = ("runtime", "libraries", "client", "logging", "assets", "natives")


def latest_mesa():
    """(version, download URL) of the newest MSVC build of Mesa for Windows."""
    request = urllib.request.Request(MESA_RELEASES, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        release = json.load(response)
    asset = next(item for item in release["assets"]
                 if item["name"].endswith("release-msvc.7z") and not item["name"].startswith("llvmpipe"))
    return release["tag_name"], asset["browser_download_url"]


def fetch(url, target):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=600) as response, open(target, "wb") as output:
        while True:
            block = response.read(1 << 20)
            if not block:
                break
            output.write(block)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--deps", type=Path, required=True, help="root prepared by lab/wine/prepare.py")
    parser.add_argument("--out", type=Path, default=Path("share"))
    args = parser.parse_args(argv)
    if not (args.deps / "classpath.txt").is_file():
        sys.exit(f"{args.deps} was not prepared by lab/wine/prepare.py")
    args.out.mkdir(parents=True, exist_ok=True)

    bundle = args.out / "game-deps.zip"
    if not bundle.is_file():
        with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            for part in PARTS:
                for path in sorted((args.deps / part).rglob("*")):
                    if path.is_file():
                        archive.write(path, "deps/" + path.relative_to(args.deps).as_posix())
        print(f"game-deps.zip  {bundle.stat().st_size} bytes")
    if not (args.out / "mesa.zip").is_file():
        version, url = latest_mesa()
        archive = args.out / f"mesa3d-{version}-release-msvc.7z"
        print(f"downloading Mesa {version} ...")
        fetch(url, archive)
        with zipfile.ZipFile(args.out / "mesa.zip", "w", compression=zipfile.ZIP_DEFLATED) as output:
            for name in ("opengl32.dll", "libgallium_wgl.dll"):
                data = subprocess.run(["7zz", "e", "-so", str(archive), f"x64/{name}"], capture_output=True,
                                      check=True).stdout
                output.writestr("mesa/" + name, data)
        archive.unlink()
        print(f"mesa.zip       Mesa {version}")
    print(f"ready: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
