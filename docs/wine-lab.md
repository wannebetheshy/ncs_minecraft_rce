# Wine lab: the chain on one Linux host

The lab of [lab-topology.md](lab-topology.md) needs a Windows machine for the
client. This variant runs the same Windows client build under Wine on the Linux
host itself, next to the server and the pack host. It was used where no Windows
host was available: for the chain with a benign pack, for the delivery and the
trigger of the upstream pack, for the capture and for the sensor.

Everything stays on `127.0.0.1`. The upstream pack is a working exploit: serve
it only in this lab.

## 1. Components

| File | Role |
|------|------|
| `lab/wine/prepare.py` | Downloads and verifies the files of the Windows client 26.3: version metadata, client and server jar, libraries, Windows natives, Mojang's Java runtime for Windows x64 and the assets. The `lwjgl-freetype` library is pinned to the stock LWJGL 3.4.3, the vulnerable build, with `tools/pin_vulnerable_natives.py`; the script stops unless `freetype.dll` has the SHA-256 of that build |
| `lab/wine/run.py` | Runs the chain from one process: server, pack host, client under Wine, trigger, watch for Calculator |
| `lab/wine/calc.c` | Stand-in for Windows Calculator, which Wine does not ship. It shows a message box with the name and the process ID of the process that started it |
| `lab/wine/harness/` | `ftprobe.c` replays the FreeType calls of the client on the 144 fonts of the pack with the stock `freetype.dll` and logs every allocation; `analyze.py` builds and runs the replays; `notes.md` has the measurements (section 6) |
| `lab/wine/harness/trace/` | Tracer for the game process itself: breakpoints on the allocation call sites of `freetype.dll`, attached with gdb while the pack is applied |

What `run.py` starts:

* **Server.** The vanilla 26.3 server jar on the Linux Java runtime: offline
  mode, a flat peaceful world, RCON with a random password, and the pack in
  `server.properties` (`resource-pack`, `resource-pack-sha1`, `resource-pack-id`,
  `require-resource-pack=true`).
* **Pack host.** A small HTTP server on `127.0.0.1:8766` that answers
  `/resource-pack.zip` and nothing else.
* **Client.** Mojang's Java runtime under Wine starts `net.minecraft.client.main.Main`
  with the JVM flags of the upstream PoC. The game directory is new for every
  run. Its `servers.dat` lists the lab server as trusted, so the pack loads
  without a prompt, as in the upstream PoC. The first-run welcome of the game is
  dismissed with a simulated click.
* **Trigger.** `tools/trigger.py` over RCON: "F" on faces 000 to 143, a pause,
  "A" on faces 000 to 143.
* **Watch.** `/proc` is searched for a `calc.exe` process that appeared after
  the trigger. `calc.exe` is built from `calc.c` into the Wine prefix.

`run.py` writes `eula=true` for the lab server. Run it only if you accept the
Minecraft EULA.

## 2. Requirements

Tested on Alpine Linux 3.24 with:

| Package | Used for | Version in the test |
|---------|----------|---------------------|
| `wine` | the client | 11.0 |
| `xvfb-run` | a display without a monitor | Xvfb 21.1, 1920x1080 |
| `mesa-dri-gallium`, `mesa-gl` | OpenGL in software (llvmpipe) | Mesa 26.1.6, OpenGL 4.6 |
| `ffmpeg` | recording and screenshots (`x11grab`, `libx264`) | 8.1.4 |
| `xdotool` | the click on the welcome dialog | |
| `mingw-w64-gcc` | `calc.exe` | GCC 15.2 |
| `openjdk25` | the server | 25.0.5.1 |
| `python3` | the scripts | 3.14 |
| `tcpdump`, `suricata` | capture and sensor | Suricata 8.0.8 |
| `font-dejavu` | the system font of the benign twin | |

```sh
apk add wine xvfb-run mesa-dri-gallium mesa-gl ffmpeg xdotool mingw-w64-gcc openjdk25 python3
```

The client gets 2 to 4 GB of Java heap; software rendering needs several cores.
`prepare.py` needs the Internet once (Mojang's download servers and Maven
Central) and stores about 0.8 GB. A full run with the trigger of the PoC takes
about seven minutes. The download server of the assets answers slowly at
times; the script reports missing files at the end, and running it again fetches
only those.

## 3. Running

```sh
make wine-prepare                      # lab/wine/prepare.py: about 0.8 GB into ~/.cache/ncs_minacraft_rce
python3 tools/build_benign_pack.py      # the benign twin, or: python3 tools/fetch_poc.py --yes
make wine-run ARGS="--record demo.mp4 --shots"
```

Without `make`:

```sh
xvfb-run -a -s "-screen 0 1920x1080x24 +extension GLX +render" \
    python3 lab/wine/run.py --pack resourcepack/www/resource-pack.zip --record demo.mp4
```

Ports: 25565 (server), 25575 (RCON) and 8766 (pack host) by default, all on
`127.0.0.1`. `--server-port`, `--rcon-port` and `--http-port` change them, so
several runs fit on one host.

| Option | Meaning |
|--------|---------|
| `--root DIR` | lab root with the files of `prepare.py` and the Wine prefix (default `~/.cache/ncs_minacraft_rce`) |
| `--pack FILE` | the pack to serve (required) |
| `--record FILE.mp4` | record the display from the start of the client to the end of the run |
| `--shots` | screenshots at the stages, in the run directory |
| `--phases F,A` | phases of the trigger |
| `--quiet SECONDS` | pause before each phase (upstream: 15) |
| `--delay SECONDS` | time between two actionbars (upstream: 0.65 for F, 1.2 for A) |
| `--join-timeout SECONDS` | how long to wait for the client (default 900) |
| `--jvm-flags "..."` | JVM flags of the client (default: those of the upstream PoC) |
| `--keep` | leave the server, the client and the pack host running |
| `--server-port`, `--rcon-port`, `--http-port` | ports of the server, of RCON and of the pack host (default 25565, 25575, 8766) |

The script prints one line per stage:

| Line | Meaning |
|------|---------|
| `SERVER_READY` | the server is up |
| `CLIENT_STARTED` | the client process is started |
| `WELCOME_DISMISSED` | the first-run welcome of the game was clicked away |
| `WELCOME_STILL_SHOWN after N clicks` | the welcome is still on screen; the click is repeated until the game continues |
| `PACK_SERVED` | the client fetched the pack |
| `CLIENT_JOINED` | the player joined the server |
| `STOCK_CLIENT_PACK_READY` | the client reloaded its resources with the server pack |
| `phase F begins`, `F 001/144 font=deferred-000 accepted`, ... | the trigger, as in `make trigger` |
| `CALCULATOR_PROCESS PID=... started by java.exe (...)` | a `calc.exe` process appeared; followed by `POC_SUCCESS` |
| `POC_FAILURE ...` | no Calculator process appeared, or a stage failed |

Each run writes `<root>/runs/<date>-<time>-<id>/`: `run.log`, `server.log`,
`client.log`, the game directory with its `logs/latest.log`, `result.json`
(pack SHA-1, phases sent, Calculator process IDs, timeline) and the
screenshots.

## 4. Capture and sensor

```sh
tcpdump -i lo -w lab.pcap 'tcp port 25565 or tcp port 25575 or tcp port 8766'
python3 tools/analyze_pcap.py lab.pcap
make ids-local REPLAY=lab.pcap          # Suricata package of the host, no Docker
```

In this lab the operator, the server, the pack host and the client share the
address `127.0.0.1`. The analyzer tells the roles apart by port. The
correlation cannot, so the RCON stage is reported as part of the incident of
the client instead of separately for the operator.

## 5. Results

Run of 2026-12-16, capture `lab-run1.pcap` of run `20261216-203614-b18c55`:

| Check | Result |
|-------|--------|
| Client | the Windows client 26.3 under Wine 11 with Mojang's Java runtime 25.0.5.1 and the stock `lwjgl-freetype:3.4.3`; `freetype.dll` SHA-256 `fcac5b5a...` |
| Benign twin (4 faces), run `20261216-203208-5c02fd` | pack fetched and reloaded; phase F: the server accepted 144 of 144 actionbars; the client stayed in the game |
| PoC pack delivered | `PACK_SERVED`, `STOCK_CLIENT_PACK_READY`; in the capture: the Add Resource Pack packet with URL and SHA-1, the client answers `accepted`, `downloaded`, `loaded`; HTTP `GET` of 319,477 bytes whose SHA-1 equals the announced hash |
| Trigger | phase F: 144 of 144 accepted (93 s); pause 15 s; phase A: 144 of 144 accepted (172 s); 288 `Set Action Bar Text` packets on 144 fonts in the capture |
| User-Agent of the download | `Minecraft Java/26.3` |
| Suricata 8.0.8 on the capture | 317 alerts: 1000201: 2, 1000202: 288, 1000203: 1, 1000204: 1, 1000205: 1, 1000206: 1, 1000207: 23; the pack is stored; one incident with all five stages; the stored pack is flagged by the inspector: `SUSPECT`, 144 of 144 fonts |
| Actionbar with a visible benign twin (font size 24), run `20261216-225859-a3fa21` | the bar stays blank for the four fonts of the pack and shows a missing-glyph box for fonts that are not in the pack ([figure](examples/visible-actionbar.jpg)). The text is drawn with the blank space glyph of the first provider; the TrueType provider is still asked for the glyph, because the game looks past a glyph whose advance exceeds 32 px |
| Heap of the client process, traced while the pack was applied (run `20261216-231956-e30e6d`) | 288 blocks of 832 bytes: 144 interpreter contexts and 144 point buffers. 271 of the 287 gaps between neighbouring blocks are multiples of 0x360; in 127 of 144 faces the point buffer follows its context at +0x360; no point buffer has a context 0x350 above it (`lab/wine/harness/trace/notes.md`) |
| Native stage | not observed, see section 6 |

The outputs are in `examples/lab-capture-analysis.txt` and
`examples/lab-capture-suricata.txt`.

## 6. Result of the native stage in the Wine lab

The native stage did not occur under Wine 11 in any run. It was first seen in
the client, in run `20261216-203614-b18c55`: the upstream pack was delivered and
both phases ran to the end (F 144 of 144, A 144 of 144), no `calc.exe` process
appeared, and the client stayed in the game until the script stopped it
(`POC_FAILURE`). It was then measured with the harness.

The last step of the chain does not depend on the network or on the game logic
but on the heap of the client process. The upstream write-up describes the
placement it needs: a glyph point buffer `P` of 0x340 bytes, directly followed
by the live 832-byte `TT_ExecContextRec` at `P + 0x350`, so that the `Ins_SHZ`
sweep reaches the fields of the interpreter that is executing. The pack tries
144 faces because on Windows only some of them get that placement.
`lab/wine/harness/` replays the FreeType calls of the client on the 144 fonts
and records where the process heap puts the two objects:

| Replay under Wine 11.0 | Context at `P + 0x350` | Context at `P - 0x360` |
|------------------------|-----------------------|-----------------------|
| plain | 0 of 144 | 131 |
| 200,000 allocations freed beforehand | 0 of 144 | 131 |
| 16 threads allocating and freeing concurrently | 0 of 144 | 139 |
| faces created by 8 threads | 0 of 144 | 131 |
| delays of the upstream sender | 0 of 139 found | 129 |

One run per row: the last column moves by a few faces from run to run, the
middle one did not.

No replay started `calc.exe` or crashed, and every glyph load returned 0. The
bytecode of the fonts does run: the F glyph grows the persistent storage to
65,536 bytes, as the write-up describes. Two properties of the heap of Wine 11
explain the result:

* Low fragmentation heap blocks between 0x200 and 0x3ff bytes are rounded to
  multiples of 0x20, so a block for 832 bytes is 0x360 bytes, not 0x350. For
  a point buffer that comes from the low fragmentation heap, the lane at
  `P + 0x350` lies inside the block of `P` itself.
* A size class below 0x400 moves to the low fragmentation heap once more than
  16 of its blocks are alive at once, and never back. The pack keeps two per
  face, so it happens while the 9th face loads: for 136 of the 144 faces the
  first rule rules the placement out.

For the first eight faces, which the backend of the heap places, the result is
a measurement rather than a proof: there the context lies far below the point
buffer or, in a few faces of the replay with delays, above it, but never
exactly 0x350 above it.

The same spacing was measured in the client itself. A tracer on the
allocation call sites of `freetype.dll` (`lab/wine/harness/trace/`) was
attached to the game process while the pack was applied. It recorded 288
blocks of 832 bytes, 144 interpreter contexts and 144 point buffers. Of the
287 gaps between neighbouring blocks 271 are multiples of 0x360, and no point
buffer has a context 0x350 above it. The trace covers the pack reload, in
which the blocks of all 144 faces are allocated; the two trigger phases were
not traced.

So the native stage did not fire in any replay. Showing Calculator needs the
real Windows heap: a Windows host, the VM of
[client-vm-setup.md](client-vm-setup.md), or the Windows guest under QEMU with
KVM of `lab/qemu/`, where it was shown afterwards: with the same pack the game
started Calculator from its own process and exited, in 2 of 3 runs
(`examples/qemu-rce-run.txt`). A variant
of the exploit for the allocator of Wine would be a different exploit and is
outside the scope of the course task.

What the runs do show: the unmodified 26.3 client with the vulnerable library
downloads the pack and applies it (the resource reload is in its log), and the
actionbar text that names the fonts of the pack reaches the client. Every
network stage up to the trigger looks as described in
[detection.md](detection.md).

## 7. Limits of this lab

* Wine is not Windows. Conclusions about exploitation do not carry over from
  Wine to Windows or back: the same pack that does not fire here started
  Calculator in a Windows guest under QEMU with KVM, in 2 of 3 runs. The
  traffic comes from the real client and the real
  server, so the network evidence and the detection results do.
* Rendering is done in software. Frames are slower than on a real machine; a
  longer `--delay` gives the client time to render every actionbar.
* The welcome dialog is found by pixel positions that fit a 1280x720 game
  window on a 1920x1080 display.
* `calc.exe` is a stand-in that reports which process started it; it is not the
  Windows Calculator.
