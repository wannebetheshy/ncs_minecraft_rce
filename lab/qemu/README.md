# Windows client of the PoC in a QEMU guest

A Windows 10 Enterprise LTSC Evaluation guest that holds the client of the
minecraft2shell chain, installed without interaction and controlled from the
host. The native stage of the PoC depends on the Windows heap allocator, so it
needs the real Windows client: this guest provides one on any Linux host. The
host runs the same pieces as the Wine lab (Minecraft server, pack host, RCON
trigger); the stock 26.3 Windows client with the stock `lwjgl-freetype` natives
runs inside the guest. On a host with KVM the guest runs at native speed, and
that is where the native stage of the PoC was reproduced: the game started
Calculator and exited (section "Measured with KVM"). In pure emulation, without
KVM, the game does not run (section "Without KVM").

## Requirements

* Linux host with QEMU (`qemu-system-x86_64`, `qemu-img`, the SDL display
  module), `xorriso`, Python 3.9 or newer, `7zz`, `ffmpeg`, `tcpdump`, and
  `xdotool` when the window of the emulator goes to a private display.
* KVM for the game: the user who starts the emulator must be able to open
  `/dev/kvm` (see below).
* About 60 GB of disk space and 8 GB of memory for the guest.
* The image `win10-ltsc-eval.iso`: Windows 10 Enterprise LTSC Evaluation,
  `19044.1288.211006-0501.21h2_release_svc_refresh_CLIENT_LTSC_EVAL_x64FRE_en-us.iso`
  (4,898,582,528 bytes), from Microsoft's Evaluation Center. Put it into
  `NCS_QEMU_ROOT` (see below).
* The game files from `lab/wine/prepare.py` (client 26.3, libraries, natives
  with the vulnerable `freetype.dll`, assets, Java runtime).
* Software OpenGL for the guest, fetched by `prepare-share.py` (Mesa for
  Windows): the guest has no graphics card.

Everything stays on the host: the guest uses QEMU user-mode networking with no
inbound port forwards and reaches the host as `10.0.2.2`.

## Hardware virtualisation

`vm.sh` uses KVM when `/dev/kvm` can be opened by the user, and pure emulation
otherwise. In a container the device has to be passed through, and the user
needs the group of the device; the group ID is the one of the host
(`getent group kvm`):

```yaml
services:
  lab:
    devices:
      - /dev/kvm:/dev/kvm
    group_add:
      - "992"          # GID of the group kvm on the host
```

Check it inside the container before the installation:

```
python3 -c "import os; os.open('/dev/kvm', os.O_RDWR); print('kvm ok')"
```

## Usage

```
export NCS_QEMU_ROOT=~/.cache/ncs_minacraft_rce/qemu      # image, disk, sockets, runs
export NCS_QEMU_DEPS=~/.cache/ncs_minacraft_rce/deps      # files of lab/wine/prepare.py
python3 lab/qemu/prepare-share.py --deps "$NCS_QEMU_DEPS" --out share
lab/qemu/vm.sh install              # boots the DVD with the answer-file disc; wipes the guest disk
lab/qemu/vm.sh run                   # boots the installed guest; down asks it to shut down, stop pulls the plug
python3 lab/qemu/vmctl.py serve --share share --inbox inbox &
python3 lab/qemu/vmctl.py ping      # "service-polls" counts the polls of the guest service
python3 lab/qemu/host.py setup      # game files and Mesa into the guest, then a check
```

The answer file creates the account `lab` (password `Lab-Pass-2026`,
administrator, automatic logon), copies the guest service to `C:\lab` and
registers it as a logon task with the highest privileges. `vmctl.py` is the
control server: a job queue for the guest, a read-only file share and an upload
inbox, all on `127.0.0.1:8767`. The service polls a main and a control channel,
so one stalled job does not block the other; jobs carry a time limit.

The evaluation build is only valid with the clock inside its own validity
period. If the desktop shows "Windows License is expired", run
`C:\lab\license.ps1` once in the guest (date, licence rearm, automatic logon),
restart the guest and freeze the state:

```
lab/qemu/vm.sh stop && lab/qemu/vm.sh run && lab/qemu/vm.sh snap    # snapshot "ready"
```

Then run the chain, with the window of the emulator on a private display:

```
VM_DISPLAY=:96 lab/qemu/vm.sh run
python3 lab/qemu/host.py run --pack resourcepack/www/resource-pack.zip \
    --frame-factor 1.5 --cycles 4 --later-phases A
```

The last two options follow the upstream sender: the delays between the
actionbars are the ones of the PoC (0.65 s and 1.2 s) when the measured frame
interval allows it, and phase A is repeated until the client exits. The
exploit depends on the placement of two blocks in the heap, so it does not
fire in every pass; four passes of phase A take about twelve minutes.

`host.py` starts the server on `127.0.0.1:26565`, serves the pack on 9766,
records the guest display and captures the traffic, launches the client in the
guest, clicks through the first-run dialog of the game, measures how long a
frame takes, and sends the actionbar sequence with delays derived from that
measurement (upstream: 0.65 s and 1.2 s). The guest watcher records every
`calc.exe` or `CalculatorApp.exe` with its parent process and the exit of the
game. Evidence lands in `runs/<id>/`: `vm-display.mp4`, `run.pcap`,
`server.log`, `play-status.txt` (the lines of the watcher, with the parent of
the Calculator), `05-after-watch.png`, `result.json`.

All watchers of the guest write into the same file, `C:\lab\work\play-status.txt`.
`host.py` stops the watchers of an earlier run and deletes the file before it
starts a game. In the recorded pass that was not so yet, and the file kept the
closing lines of the watcher of the pass before; the lines that count are those
that name the game of the pass (`watching game pid ...`, `CALCULATOR ... parent=...`).
`make-clip.py RUN_DIR OUT.mp4` cuts the demo clip from the recording.
`--gc serial`, `--no-pretouch` and `--jvm-extra=...` change the JVM options of
the client for experiments with the emulator; the default is the upstream set.

Keys can be sent to the guest with `keys.py` (for the lock screen), screenshots
taken with `vm.sh screen FILE`.

## Without KVM: pure emulation

Without KVM, `vm.sh` uses TCG. Set the number of processors with `CPUS`
(default 8) and the CPU model with `CPUMODEL` (default `Nehalem`); `TCGTHREAD`
selects multi-threaded (default) or single-threaded emulation. A private
display for recordings: `VM_DISPLAY=:96`.

## Measured with KVM

QEMU 11.0.5, KVM with `-cpu host`, 8 vCPUs, 8 GB for the guest, the guest that
had been installed in pure emulation, OpenGL through Mesa in the guest.

| Step | Result |
|------|--------|
| Boot of the installed guest until its service polls | 16 s and 26 s |
| Launch of the client until the pack is fetched | 21 to 24 s |
| Launch of the client until it has joined and applied the pack | 32 to 36 s |
| Command-to-frame interval of an actionbar | 0.4 s |
| Phase F with the delay of the upstream sender (0.65 s) | 93 s for 144 fonts |
| Native stage | reproduced in 2 of 3 passes that started from a clean guest |

The two passes in which it fired:

| Pass | Delay between actionbars | Where it fired | What the watcher recorded |
|------|--------------------------|----------------|---------------------------|
| 1 | 1.23 s (three times the frame interval) | phase A, font 016 | the game left the server; Calculator on the desktop after the exit of the game |
| 2 | 0.65 s and 1.2 s (upstream) | phase A, font 053 | `CALCULATOR calc pid=6188 parent=1768`, 1768 being the game; `game exited with code 0 after 233 s` |

The pass without a hit went through two complete cycles of phase F and phase A
(576 actionbars) with the game staying in the world. The PoC addresses that
itself: it tries 144 fonts because only some of them get the heap placement
it needs, and it repeats phase A until the client exits.

Four things were needed for the game to run in this guest; the scripts set
them:

* Mesa for Windows reports OpenGL 4.2 by default (`MESA_GL_VERSION_OVERRIDE=4.6`).
* Without a graphics card Mesa otherwise selects its D3D12 driver on the
  software rasteriser of Windows, and the game process ends at once with exit
  code `0x80070057` (`GALLIUM_DRIVER=llvmpipe`).
* The logging configuration of the game has to be passed as a `file:///` URL;
  with a bare drive letter the game keeps no log file.
* Windows without the Game Bar asks for an app to open the `ms-gamingoverlay`
  link over every game; the prompt is closed by the watcher.

## Measured without KVM: pure emulation

QEMU 11.0.5, TCG, 10 vCPUs, 8 GB for the guest, Windows 10 Enterprise LTSC
Evaluation 19044.1288. The installation and the transfer of the game files
were made this way.

| Step | Result |
|------|--------|
| Unattended installation, boot from the DVD to the first logon | about 20 minutes, twice |
| Boot of the installed guest to the polling service | 81 s (multi-threaded TCG, 10 vCPUs); 8 minutes (single-threaded, 4 vCPUs) |
| Transfer of the game files into the guest (703 MB, stored zip) | 12 s |
| Unpacking 5640 files in the guest | 36 s and 343 s (Defender stayed active: tamper protection) |
| `java -version` of the guest runtime (Java 25.0.5.1) | 1.4 to 3.1 s |
| Client 26.3 under multi-threaded TCG | crashes 5 to 139 s after launch, before the game writes its log, in 4 of 4 configurations |
| Client 26.3 under single-threaded TCG (4 vCPUs) | no crash in 8 minutes, but the game log was still empty 5 minutes after the launch; abandoned |

The four crashes are all `EXCEPTION_ACCESS_VIOLATION` in JIT-compiled code
(tier 1) of the client, with the upstream JVM flags otherwise kept:

| Configuration | After | Thread | Signature |
|---------------|-------|--------|-----------|
| `-cpu max`, ZGC | 139 s | Worker-Main-2 | call to address 0 from `java.util.Comparator$$Lambda.compare` |
| `-cpu Nehalem`, ZGC | 107 s | Render thread | write to `0x000002a679ee4473` from compiled code |
| `-cpu Nehalem`, SerialGC | 109 s | Render thread | read of `0x0000000060166900` from `jdk.nio.zipfs.ZipConstants.CENFLG` |
| the same with `-XX:ActiveProcessorCount=4` and without `-XX:+AlwaysPreTouch` | 5 s | main | write to `0x000001ae4d0809dd` |

So the game itself does not run under pure emulation in this setup, and the
native stage of the PoC cannot be exercised there.

## Verified and not verified

Verified with KVM, on the guest that had been installed in pure emulation:
the boot of the guest and the polling of its service; the launch of the client
in the guest; the click on the first-run dialog; the join and the load of the
pack; the frame measurement; the trigger with the delays of the upstream
sender; the Calculator with the game as its parent and the exit of the game;
the recording, the capture and the result file of a pass; the clean shutdown
of the guest.

Verified without KVM: the unattended installation; the logon task and the
control channel; the transfer of the game files; the placement of the Mesa
libraries; `java -version`; the licence procedure.

Not verified: the snapshot and resume path (`vm.sh snap` and `run` with a
snapshot); `prepare-share.py` as a script (it compiles, its steps were carried
out by hand); `guest-license.ps1` as a script (its steps were carried out by
hand too); an installation under KVM (the guest was installed in emulation);
the whole lab from nothing on another host; how often the native stage fires
over many passes (two of three here); a status file per pass (the watchers of
the guest share one, see above).
