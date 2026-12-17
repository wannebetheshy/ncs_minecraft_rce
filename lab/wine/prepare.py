#!/usr/bin/env python3
"""Download and verify the Minecraft 26.3 files of the lab client.

The same files the upstream PoC prepares, with one deliberate difference: the
lwjgl-freetype library is pinned to the stock LWJGL 3.4.3 build, whose FreeType
is the vulnerable one, instead of the rebuilt library the live metadata lists.

    python3 lab/wine/prepare.py [--root DIR]

About 0.8 GB are stored under the lab root (default ~/.cache/ncs_minacraft_rce).
"""
import argparse
import concurrent.futures
import hashlib
import json
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from pin_vulnerable_natives import pin  # noqa: E402

VERSION = "26.3"
CLIENT_SHA256 = "4508d006323f24fa02876310c192d739af56516eb259000ac50f0909a68c9a2d"
FREETYPE_SHA256 = "fcac5b5a9a8977f1bc76eccea5e71f6c57250ca5ab8605f06906377e91b6e6b7"
VERSION_INDEX_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
JAVA_INDEX_URL = "https://piston-meta.mojang.com/v1/products/java-runtime/2ec0cc96c44e5a76b9c8b7c39df7210883d12871/all.json"
USER_AGENT = "ncs_minacraft_rce-lab/1.0"


def digest(path, name):
    checksum = hashlib.new(name)
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            checksum.update(block)
    return checksum.hexdigest()


def fetch(url):
    """Small file from Mojang as bytes, with retries."""
    for attempt in range(4):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except OSError:
            time.sleep(1 + attempt)
    raise SystemExit(f"could not fetch {url}")


def official_file(url, destination, sha1=None, size=None):
    """Download to destination unless a valid copy exists; return None when the download fails."""
    destination = Path(destination)
    if destination.is_file():
        if (size is None or destination.stat().st_size == size) and (sha1 is None or digest(destination, "sha1") == sha1):
            return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".download")
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=120) as response, open(partial, "wb") as output:
            shutil.copyfileobj(response, output, 1 << 20)
        if size is not None and partial.stat().st_size != size:
            raise OSError("size mismatch")
        if sha1 is not None and digest(partial, "sha1") != sha1:
            raise OSError("checksum mismatch")
        partial.replace(destination)
        return destination
    except OSError as error:
        partial.unlink(missing_ok=True)
        print(f"  failed: {destination.name}: {error}", flush=True)
        return None


def download_all(tasks, rounds=1):
    """(url, destination, sha1, size) tuples in parallel; return the destinations still missing."""
    for _ in range(rounds):
        missing = [task for task in tasks if not Path(task[1]).is_file()]
        if not missing:
            return []
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(lambda task: official_file(*task), missing))
    return [task[1] for task in tasks if not Path(task[1]).is_file()]


def windows_library(library):
    """True for the libraries the Windows client loads."""
    rules = library.get("rules")
    if rules and not any(rule["action"] == "allow" and rule.get("os", {}).get("name", "windows") == "windows"
                         for rule in rules):
        return False
    return not library["name"].endswith((":natives-windows-arm64", ":natives-windows-x86"))


def prepare(root):
    deps = root / "deps"
    metadata = deps / "metadata"
    metadata.mkdir(parents=True, exist_ok=True)

    print("version metadata ...", flush=True)
    index = json.loads(fetch(VERSION_INDEX_URL))
    entry = next(item for item in index["versions"] if item["id"] == VERSION)
    version = pin(json.loads(fetch(entry["url"])), VERSION)
    (metadata / f"{VERSION}.json").write_text(json.dumps(version, indent=2))

    tasks, libraries, native_jars = [], [], []
    client = deps / "client" / f"minecraft-{VERSION}-client.jar"
    for key, target in (("client", client), ("server", deps / "server" / f"minecraft-{VERSION}-server.jar")):
        info = version["downloads"][key]
        tasks.append((info["url"], target, info["sha1"], info["size"]))
    logging_info = version["logging"]["client"]["file"]
    logging = deps / "logging" / logging_info["id"]
    tasks.append((logging_info["url"], logging, logging_info["sha1"], logging_info["size"]))
    for library in version["libraries"]:
        if not windows_library(library):
            continue
        artifact = library["downloads"]["artifact"]
        path = deps / "libraries" / artifact["path"]
        tasks.append((artifact["url"], path, artifact["sha1"], artifact["size"]))
        (native_jars if library["name"].endswith(":natives-windows") else libraries).append(path)
    print(f"client, server and {len(tasks) - 3} libraries ...", flush=True)
    failed = download_all(tasks, rounds=6)
    failed = [Path(path) for path in failed]
    if failed:
        raise SystemExit("could not download: " + ", ".join(path.name for path in failed))
    if digest(client, "sha256") != CLIENT_SHA256:
        raise SystemExit("the client jar differs from the build the upstream PoC was made for")

    natives = deps / "natives"
    natives.mkdir(parents=True, exist_ok=True)
    for jar in native_jars:
        with zipfile.ZipFile(jar) as archive:
            for item in archive.infolist():
                if item.filename.lower().endswith(".dll"):
                    (natives / Path(item.filename).name).write_bytes(archive.read(item))
    freetype = digest(natives / "freetype.dll", "sha256")
    if freetype != FREETYPE_SHA256:
        raise SystemExit(f"freetype.dll is not the vulnerable build (sha256 {freetype})")
    print(f"freetype.dll sha256 {freetype} (vulnerable build, FreeType 2.14.3)")

    print("Java runtime for Windows x64 ...", flush=True)
    runtimes = json.loads(fetch(JAVA_INDEX_URL))["windows-x64"]["java-runtime-epsilon"]
    # The upstream PoC ran on Java 25.0.1, which Mojang no longer offers: take the newest Java 25 runtime.
    selected = max(runtimes, key=lambda item: item["version"]["released"])
    manifest = selected["manifest"]
    manifest_path = official_file(manifest["url"], metadata / f"java-runtime-epsilon-{selected['version']['name']}.json",
                                  manifest["sha1"], manifest["size"])
    runtime = deps / "runtime"
    runtime_tasks = []
    for relative, item in json.loads(manifest_path.read_text())["files"].items():
        target = runtime.joinpath(*relative.split("/"))
        if item["type"] == "directory":
            target.mkdir(parents=True, exist_ok=True)
        elif item["type"] == "file":
            raw = item["downloads"]["raw"]
            runtime_tasks.append((raw["url"], target, raw["sha1"], raw["size"]))
    missing = download_all(runtime_tasks, rounds=6)
    print(f"Java {selected['version']['name']}" + ("" if not missing else f": {len(missing)} files missing"))

    print("assets (textures and sounds) ...", flush=True)
    asset_info = version["assetIndex"]
    asset_index = official_file(asset_info["url"], deps / "assets" / "indexes" / f"{asset_info['id']}.json",
                                asset_info["sha1"], asset_info["size"])
    objects = json.loads(asset_index.read_text())["objects"]
    tasks = [("https://resources.download.minecraft.net/" + item["hash"][:2] + "/" + item["hash"],
              deps / "assets" / "objects" / item["hash"][:2] / item["hash"], item["hash"], item["size"])
             for item in objects.values()]
    missing = download_all(tasks, rounds=40)
    print(f"assets: {len(tasks) - len(missing)} of {len(tasks)} present")
    if missing:
        raise SystemExit(f"{len(missing)} assets are missing; run again to retry")
    (deps / "classpath.txt").write_text(";".join(str(path) for path in libraries + [client]))
    (deps / "logging-path.txt").write_text(str(logging))
    (deps / "asset-index.txt").write_text(asset_info["id"])
    (deps / "java-runtime.txt").write_text(selected["version"]["name"])
    print(f"ready: {deps}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.home() / ".cache" / "ncs_minacraft_rce",
                        help="where the lab keeps its files (default: ~/.cache/ncs_minacraft_rce)")
    args = parser.parse_args(argv)
    root = args.root.expanduser()
    root.mkdir(parents=True, exist_ok=True)
    prepare(root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
