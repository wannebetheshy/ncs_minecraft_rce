#!/usr/bin/env python3
"""Run the minecraft2shell chain with the Windows client inside the QEMU guest.

The host runs the Linux server, serves the pack and sends the trigger; the
client runs in the Windows guest and is driven through vmctl.py. Everything
stays on 127.0.0.1 on the host (10.0.2.2 for the guest).

Needs the game files that lab/wine/prepare.py downloads (same --root), the
guest image and the packs. The scratch directory is NCS_QEMU_ROOT (default
~/.cache/ncs_minacraft_rce/qemu).

    python3 host.py setup                         # once per guest image
    python3 host.py run --pack PACK [--cycles 2] [--frame-factor 3] [--gc serial]
"""
import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LAB = Path(__file__).resolve().parent
REPO = LAB.parents[1]
ROOT = Path(os.environ.get("NCS_QEMU_ROOT", Path.home() / ".cache" / "ncs_minacraft_rce" / "qemu"))
DEPS = Path(os.environ.get("NCS_QEMU_DEPS", Path.home() / ".cache" / "ncs_minacraft_rce" / "deps"))
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(LAB))
import vmctl  # noqa: E402
from trigger import PHASE_DELAY, QUIET_SECONDS, RconClient, run_phase  # noqa: E402

PLAYER = "LabClient"
SERVER_PORT, RCON_PORT, HTTP_PORT, CTL_PORT = 26565, 26575, 9766, 8767
BASE = f"http://127.0.0.1:{CTL_PORT}"
GUEST_HOST = "10.0.2.2"
GUEST_DEPS = "C:/lab/deps"
GUEST_GAME = r"C:\lab\game"
DISPLAY = ":96"
SCREEN = (1600, 900)
JVM_FLAGS = ["-Xms2G", "-Xmx4G", "-XX:+UseCompactObjectHeaders", "-XX:+AlwaysPreTouch",
             "-XX:+UseStringDeduplication", "-XX:+UseZGC", "-XX:StackShadowPages=32"]


EXTRA = []


def jvm_flags(gc):
    """The upstream flags, with the collector replaced (--gc serial|g1|parallel), AlwaysPreTouch
    dropped (--no-pretouch) and additions from --jvm-extra."""
    flags = list(JVM_FLAGS) if gc == "zgc" else [flag for flag in JVM_FLAGS if flag != "-XX:+UseZGC"] + [f"-XX:+Use{gc.capitalize()}GC"]
    if PRETOUCH:
        return flags + EXTRA
    return [flag for flag in flags if flag != "-XX:+AlwaysPreTouch"] + EXTRA
SCRIPTS = ("guest-setup.ps1", "guest-check.ps1", "guest-license.ps1", "guest-launch.ps1", "guest-watch.ps1", "guest-gamedir.ps1")
ENV = {**os.environ, "DISPLAY": DISPLAY}
GC = "zgc"
EXTRA, PRETOUCH = [], True
LOG = sys.stdout


def stamp():
    return time.strftime("%H:%M:%S")


def say(message):
    print(f"[{stamp()}] {message}", file=LOG, flush=True)


def nbt_string(value):
    encoded = value.encode("utf-8")
    return struct.pack(">H", len(encoded)) + encoded


def client_files():
    options = ('version:5023\nresourcePacks:[]\nincompatibleResourcePacks:[]\nfullscreen:false\n'
               'preferredGraphicsBackend:"opengl"\ntutorialStep:none\nskipMultiplayerWarning:true\n').encode()
    data = bytearray(b"\x0a\x00\x00")
    data += b"\x09" + nbt_string("servers") + b"\x0a" + struct.pack(">I", 1)
    data += b"\x01" + nbt_string("hidden") + b"\x01"
    data += b"\x08" + nbt_string("ip") + nbt_string(f"{GUEST_HOST}:{SERVER_PORT}")
    data += b"\x08" + nbt_string("name") + nbt_string("Minecraft Server")
    data += b"\x01" + nbt_string("acceptTextures") + b"\x01"
    data += b"\x00\x00"
    return options, bytes(data)


def server_files(server_dir, rcon_password, pack_sha1):
    server_dir.mkdir(parents=True, exist_ok=True)
    (server_dir / "eula.txt").write_text("eula=true\n")
    lines = ["server-ip=127.0.0.1", f"server-port={SERVER_PORT}", "online-mode=false", "white-list=false",
             "enforce-whitelist=false", "enable-status=true", "max-players=4", "view-distance=2",
             "simulation-distance=2", "difficulty=peaceful", "spawn-monsters=false", "pause-when-empty-seconds=0",
             "sync-chunk-writes=false", "level-type=minecraft:flat", "level-name=world-lab",
             "enable-rcon=true", f"rcon.port={RCON_PORT}", f"rcon.password={rcon_password}", "broadcast-rcon-to-ops=false",
             f"resource-pack=http://{GUEST_HOST}:{HTTP_PORT}/resource-pack.zip", f"resource-pack-sha1={pack_sha1}",
             f"resource-pack-id={uuid.uuid4()}", "require-resource-pack=true"]
    (server_dir / "server.properties").write_text("\n".join(lines) + "\n")


class PackHandler(BaseHTTPRequestHandler):
    pack = Path("resource-pack.zip")
    served = threading.Event()

    def do_GET(self):
        if self.path != "/resource-pack.zip":
            self.send_error(404)
            return
        body = PackHandler.pack.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        PackHandler.served.set()
        say(f"PACK_SERVED the client downloaded the pack ({len(body)} bytes)")

    def log_message(self, *_):
        return


def text_contains(path, needle):
    try:
        return needle in Path(path).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return False


def wait_for(label, predicate, timeout, processes=()):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        for process in processes:
            if process.poll() is not None:
                raise RuntimeError(f"{label}: a process exited early with code {process.returncode}")
        time.sleep(2)
    raise TimeoutError(f"timed out waiting for {label}")


def guest_job(job, wait=120, channel="main", timeout=None):
    job["id"] = uuid.uuid4().hex[:12]
    job["channel"] = channel
    if timeout is not None:
        job["timeout"] = timeout
    vmctl.call(BASE, "/submit", json.dumps(job).encode())
    status, body = vmctl.call(BASE, f"/result/{job['id']}?wait={wait}", timeout=wait + 30)
    if status != 200:
        raise TimeoutError(f"guest job {job['id']} gave no result within {wait} s")
    result = json.loads(body)
    if result.get("error"):
        raise RuntimeError(f"guest job failed: {result['error']}")
    return result


def guest_ps(script, wait=120, channel="main", timeout=None):
    result = guest_job({"type": "ps", "ps1": script}, wait, channel, timeout)
    return (result.get("out") or "").strip()


def admin_ps(script, wait=120, timeout=None):
    """Run on the control channel: answered even while the main channel is busy."""
    result = guest_job({"type": "ps", "ps1": script}, wait, "admin", timeout)
    return (result.get("out") or "").strip()


def ensure_control_server():
    try:
        vmctl.call(BASE, "/ping", timeout=3)
        return None
    except OSError:
        pass
    process = subprocess.Popen([sys.executable, str(LAB / "vmctl.py"), "serve", "--share", str(ROOT / "share"),
                                "--inbox", str(ROOT / "inbox")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
    for _ in range(30):
        try:
            vmctl.call(BASE, "/ping", timeout=2)
            return process
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("the control server did not start")


def push(name):
    script = (LAB / name).read_text()
    target = "C:\\lab\\" + name.replace("guest-", "")
    return guest_ps(f"[IO.File]::WriteAllText('{target}', [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("
                    f"'{base64.b64encode(script.encode()).decode()}')))\n'pushed {target}'")


def setup():
    for name in SCRIPTS:
        say(push(name))
    say(guest_ps("& 'C:\\lab\\check.ps1'", wait=900, timeout=600))


def client_arguments():
    def windows(path):
        return str(path).replace(str(DEPS), GUEST_DEPS)

    classpath = ";".join(windows(line) for line in (DEPS / "classpath.txt").read_text().split(";"))
    logging_path = windows((DEPS / "logging-path.txt").read_text().strip())
    natives = windows(DEPS / "natives")
    version = json.loads((DEPS / "metadata" / "26.3.json").read_text())["id"]
    return [*jvm_flags(GC), "-XX:HeapDumpPath=C:/lab/run/java_heapdump.hprof", "-XX:ErrorFile=C:/lab/run/hs_err.log",
            "--enable-native-access=ALL-UNNAMED", "--add-exports", "java.base/jdk.internal.misc=ALL-UNNAMED",
            f"-Djava.library.path={natives}", f"-Djna.tmpdir={natives}", f"-Dorg.lwjgl.system.SharedLibraryExtractPath={natives}",
            f"-Dio.netty.native.workdir={natives}", "-Dminecraft.launcher.brand=local-proof", "-Dminecraft.launcher.version=1",
            # log4j wants a URL here: a bare "C:/..." is rejected and the game would keep no log file
            f"-Dlog4j.configurationFile=file:///{logging_path}", "-cp", classpath,
            "net.minecraft.client.main.Main", "--username", PLAYER, "--version", version,
            "--gameDir", GUEST_GAME, "--assetsDir", GUEST_DEPS + "/assets", "--assetIndex", (DEPS / "asset-index.txt").read_text().strip(),
            "--uuid", "00000000000000000000000000000001", "--accessToken", "0", "--clientId", "0", "--xuid", "0",
            "--versionType", "release", "--width", "1280", "--height", "720",
            "--quickPlayMultiplayer", f"{GUEST_HOST}:{SERVER_PORT}"]


def grab(scale=320):
    """Small grey frame of the VM display, or b''."""
    output = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "x11grab", "-video_size",
                             f"{SCREEN[0]}x{SCREEN[1]}", "-i", DISPLAY, "-frames:v", "1", "-vf", f"scale={scale}:-1",
                             "-f", "rawvideo", "-pix_fmt", "gray", "-"], env=ENV, capture_output=True)
    return output.stdout


def shot(path):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "x11grab", "-video_size",
                    f"{SCREEN[0]}x{SCREEN[1]}", "-i", DISPLAY, "-frames:v", "1", str(path)], env=ENV, check=False)


def changed(reference, frame, threshold=40):
    return sum(1 for a, b in zip(reference, frame) if abs(a - b) > 24) > threshold if len(frame) == len(reference) else True


def measure_frame_interval(console, samples=6):
    """Seconds from an actionbar command to the frame that shows it; the client is slow under emulation."""
    times = []
    text = "##############"
    for _ in range(samples):
        before = grab()
        start = time.monotonic()
        console.command(f'title {PLAYER} actionbar {{"text":"{text}","color":"yellow"}}')
        while time.monotonic() - start < 120:
            if changed(before, grab()):
                break
            time.sleep(0.2)
        times.append(time.monotonic() - start)
        text = ",,,,,,,,,,,,,," if text[0] == "#" else "##############"
        time.sleep(2)
    say(f"FRAME_PROBE command-to-frame seconds: {[round(t, 2) for t in times]}")
    return max(times)


def stop(process, signal_number=signal.SIGINT):
    if process is not None and process.poll() is None:
        process.send_signal(signal_number)
        try:
            process.wait(30)
        except subprocess.TimeoutExpired:
            process.kill()


def run(args):
    run_dir = ROOT / "runs" / (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6])
    server_dir = run_dir / "server"
    run_dir.mkdir(parents=True)
    log_file = open(run_dir / "run.log", "w", encoding="utf-8")

    class Tee:
        def write(self, text):
            sys.stdout.write(text)
            log_file.write(text)

        def flush(self):
            sys.stdout.flush()
            log_file.flush()

    global LOG
    LOG = Tee()
    pack_sha1 = hashlib.sha1(args.pack.read_bytes()).hexdigest().upper()
    result = {"success": False, "pack": str(args.pack), "pack_sha1": pack_sha1, "run_dir": str(run_dir), "timeline": []}
    rcon_password = secrets.token_hex(16)
    server_files(server_dir, rcon_password, pack_sha1)
    PackHandler.pack, PackHandler.served = args.pack, threading.Event()
    say(f"run directory {run_dir}")
    say(f"PACK_LAYOUT pack {args.pack.name} sha1 {pack_sha1}")

    ensure_control_server()
    for name in SCRIPTS[2:]:
        push(name)
    options, servers = client_files()
    say("GUEST " + guest_ps(f"& 'C:\\lab\\gamedir.ps1' '{base64.b64encode(servers).decode()}' '{base64.b64encode(options).decode()}'"))
    say("GUEST " + guest_ps("Get-Process javaw -ErrorAction SilentlyContinue | Stop-Process -Force\n"
                           "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'watch\\.ps1' -and $_.Name -eq 'powershell.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }\n"
                           "$running = @(Get-Process javaw -ErrorAction SilentlyContinue).Count\n"
                           "Remove-Item C:\\lab\\work\\play-status.txt, C:\\lab\\work\\after.png -ErrorAction SilentlyContinue\n"
                           "\"$running javaw.exe before the run; status cleared\""))

    httpd = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), PackHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    server_out = open(run_dir / "server.log", "w", encoding="utf-8")
    capture = recorder = server = None
    game_pid = None
    watcher = False
    started = time.monotonic()
    try:
        server = subprocess.Popen(["java", "-Xms256M", "-Xmx1G", "-jar", str(next((DEPS / "server").glob("minecraft-*-server.jar"))), "nogui"],
                                  stdout=server_out, stderr=server_out, cwd=server_dir)
        wait_for("server startup", lambda: text_contains(run_dir / "server.log", "Done ("), 300, (server,))
        say("SERVER_READY")
        capture = subprocess.Popen(["sudo", "-n", "tcpdump", "-i", "lo", "-n", "-s", "0", "-w", str(run_dir / "run.pcap"),
                                    f"tcp port {SERVER_PORT} or tcp port {HTTP_PORT} or tcp port {RCON_PORT}"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        recorder = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "x11grab", "-framerate", "10",
                                     "-video_size", f"{SCREEN[0]}x{SCREEN[1]}", "-i", DISPLAY, "-c:v", "libx264", "-preset", "veryfast",
                                     "-crf", "23", "-pix_fmt", "yuv420p", str(run_dir / "vm-display.mp4")], env=ENV,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        say("RECORDING_STARTED")
        shot(run_dir / "01-before-launch.png")
        arguments = client_arguments()
        say(f"client command line: {len(' '.join(arguments))} characters")
        config = {"javaw": GUEST_DEPS + "/runtime/java-runtime-epsilon/bin/javaw.exe", "args": " ".join(arguments), "gameDir": GUEST_GAME}
        guest_ps(f"[IO.File]::WriteAllText('C:\\lab\\work\\play.json', [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("
                 f"'{base64.b64encode(json.dumps(config).encode()).decode()}')))\n'config written'")
        launch = time.monotonic()
        out = guest_ps("& 'C:\\lab\\launch.ps1'")
        match = re.search(r"pid=(\d+)", out)
        if not match:
            raise RuntimeError(f"the guest did not start the game: {out!r}")
        game_pid = int(match.group(1))
        guest_job({"type": "ps", "ps1": f"& 'C:\\lab\\watch.ps1' -GamePid {game_pid}", "wait": False}, wait=120)
        watcher = True
        result["game_pid"] = game_pid
        say(f"CLIENT_LAUNCHED in the guest (javaw.exe pid {game_pid})")
        wait_for("client join and pack fetch",
                 lambda: PackHandler.served.is_set() and text_contains(run_dir / "server.log", f"{PLAYER} joined the game"),
                 args.join_timeout, (server,))
        say(f"CLIENT_JOINED pack served; {time.monotonic() - launch:.0f} s after launch")
        shot(run_dir / "02-joined.png")
        wait_for("client resource-pack reload",
                 lambda: "Reloading ResourceManager" in guest_ps("(Select-String -Path C:\\lab\\game\\logs\\latest.log -Pattern 'server/' -SimpleMatch | Select-Object -First 1).Line"), 600)
        say(f"STOCK_CLIENT_PACK_READY {time.monotonic() - launch:.0f} s after launch")
        shot(run_dir / "03-pack-ready.png")
        time.sleep(max(QUIET_SECONDS, args.warmup))
        with RconClient("127.0.0.1", RCON_PORT, rcon_password, timeout=60) as console:
            frame = measure_frame_interval(console, args.samples)
            result["frame_interval_s"] = frame
            if frame > args.max_frame:
                raise RuntimeError(f"a frame takes {frame:.1f} s: too slow to render every actionbar")
            result["sent"] = []
            online = True
            for cycle in range(args.cycles):
                for phase in args.phases if cycle == 0 else args.later_phases:
                    delay = max(PHASE_DELAY[phase], args.frame_factor * frame)
                    if phase == "A" or cycle:
                        say(f"quiet period: {max(QUIET_SECONDS, 10 * frame):.0f} s before phase {phase}")
                        time.sleep(max(QUIET_SECONDS, 10 * frame))
                    say(f"phase {phase} begins (cycle {cycle + 1}, {delay:.2f} s between actionbars)")
                    sent, online = run_phase(console, phase, PLAYER, say, delay=delay)
                    result["sent"].append({f"{phase}{cycle + 1}": sent})
                    if not online:
                        break
                if not online:
                    break
        for _ in range(20):
            if text_contains(run_dir / "server.log", f"{PLAYER} left the game"):
                break
            time.sleep(2)
        time.sleep(8)
        shot(run_dir / "04-after-trigger.png")
    except Exception as error:
        result["error"] = str(error)
        say(f"POC_FAILURE {error}")
        shot(run_dir / "00-failure.png")
    finally:
        # The watcher keeps looking for the Calculator after the game is gone: read its status once it is complete.
        status = ""
        deadline = time.monotonic() + 240
        while watcher and time.monotonic() < deadline:
            try:
                status = guest_ps("Get-Content C:\\lab\\work\\play-status.txt -ErrorAction SilentlyContinue", wait=120)
            except Exception as error:
                status = f"status not available: {error}"
                break
            if "watch finished" in status:
                break
            time.sleep(3)
        if watcher:
            shot(run_dir / "05-after-watch.png")
        (run_dir / "play-status.txt").write_text(status + "\n")
        say("GUEST STATUS\n" + status)
        started_by_game = [line for line in status.splitlines()
                           if "CALCULATOR" in line and re.search(rf"parent={game_pid}\b", line)]
        result["calculator_started_by_game"] = started_by_game
        result["calculator_seen"] = [line for line in status.splitlines() if "CALCULATOR" in line or "calculator process" in line]
        result["game_exited"] = "game exited with code" in status
        result["success"] = bool(started_by_game) or (result["game_exited"] and bool(result["calculator_seen"]))
        say(f"POC_SUCCESS Calculator started by the game: {started_by_game}" if result["success"]
            else "POC_FAILURE the Calculator was not started by the game")
        result["duration_s"] = round(time.monotonic() - started)
        stop(recorder)
        if capture is not None:
            subprocess.run(["sudo", "-n", "pkill", "-INT", "-f", f"tcpdump -i lo -n -s 0 -w {run_dir}/run.pcap"], check=False)
            capture.wait(30)
        if (ROOT / "inbox" / "after.png").exists():
            (ROOT / "inbox" / "after.png").unlink()
        try:
            # there is no screenshot when the game is still running: the upload is not allowed to stop the cleanup
            guest_job({"type": "upload", "name": "after.png", "path": "C:\\lab\\work\\after.png"}, wait=300)
        except Exception as error:
            say(f"no screenshot from the guest: {error}")
        source = ROOT / "inbox" / "after.png"
        if source.is_file():
            shutil.copy(source, run_dir / "guest-after.png")
        try:
            guest_ps("Get-Process javaw -ErrorAction SilentlyContinue | Stop-Process -Force\n"
                     "Get-Process calc, CalculatorApp -ErrorAction SilentlyContinue | Stop-Process -Force\n"
                     "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'watch\\.ps1' -and $_.Name -eq 'powershell.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }\n"
                     "'game and calculator closed'", wait=300)
        except Exception as error:
            say(f"guest cleanup: {error}")
        stop(server, signal.SIGTERM)
        httpd.shutdown()
        server_out.close()
        (run_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        say(f"RESULT_FILE {run_dir / 'result.json'} ({result['duration_s']} s)")
        log_file.close()
    return 0 if result["success"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup")
    runner = sub.add_parser("run")
    runner.add_argument("--pack", type=Path, required=True)
    runner.add_argument("--phases", default="F,A")
    runner.add_argument("--gc", default="zgc", help="collector of the client JVM (zgc is the upstream setting)")
    runner.add_argument("--no-pretouch", action="store_true", help="drop -XX:+AlwaysPreTouch")
    runner.add_argument("--jvm-extra", default="", help="additional JVM options")
    runner.add_argument("--cycles", type=int, default=2, help="trigger passes per client")
    runner.add_argument("--later-phases", default="F,A", help="phases of the second and later passes (upstream: A until the client exits")
    runner.add_argument("--frame-factor", type=float, default=3.0, help="actionbar delay = factor x measured frame interval")
    runner.add_argument("--max-frame", type=float, default=30.0, help="give up when a frame takes longer than this")
    runner.add_argument("--samples", type=int, default=6)
    runner.add_argument("--warmup", type=float, default=20.0)
    runner.add_argument("--join-timeout", type=float, default=2400)
    args = parser.parse_args(argv)
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: sys.exit(1))
    if args.command == "setup":
        ensure_control_server()
        setup()
        return 0
    global GC, EXTRA, PRETOUCH
    GC, EXTRA, PRETOUCH = args.gc.lower(), args.jvm_extra.split(), not args.no_pretouch
    say(f"client JVM collector: {args.gc}")
    args.phases = tuple(phase.strip().upper() for phase in args.phases.split(",") if phase.strip())
    args.later_phases = tuple(phase.strip().upper() for phase in args.later_phases.split(",") if phase.strip())
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
