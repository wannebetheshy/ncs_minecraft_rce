# ncs_minacraft_rce

Application Security group project (Network and Cyber Security, F26): the
Minecraft client RCE published as **minecraft2shell**. The repository analyses
the underlying FreeType vulnerability, provides an isolated lab that reproduces
the chain up to the takeover of the client in a Windows guest, detects the
delivery on the network with Suricata, and verifies the mitigations.

> **Scope.** Everything here is made for an isolated lab: a server in Docker on
> one host and a client in a Windows VM on a host-only network; the same
> client under Wine on a single Linux host (`docs/wine-lab.md`); or in a
> Windows guest under QEMU on a Linux host with KVM (`lab/qemu/README.md`). The upstream
> PoC pack is a working exploit for Minecraft 26.3. Serve it only to the client
> of the lab, and never on a public server. The report is in
> [`report/report.md`](report/report.md).

## The attack chain

A malicious Minecraft server hands every player a resource pack. TrueType
fonts of a pack are rendered with FreeType, and loading a glyph runs the
hinting instructions stored in the font. A crafted font triggers an
out-of-bounds write in `Ins_SHZ` (FreeType 2.14.3, fixed in 2.15.0) and its
bytecode takes control of the game process. The server then only has to send
actionbar text that names the fonts of the pack one after another.

| Stage | On the wire | Where it is handled here |
|-------|-------------|--------------------------|
| Control: trigger to server console | RCON | `tools/trigger.py`, rules 1000201–1000202 |
| Join, resource pack push | Minecraft protocol | `tools/analyze_pcap.py`, rule 1000203 |
| Fetch and transfer of the pack | HTTP | rules 1000204–1000206, `tools/inspect_pack.py` |
| Actionbar trigger | Minecraft protocol | `tools/analyze_pcap.py`, rule 1000207 |
| Exploitation | not on the wire | host telemetry |

## Layout

```
docker-compose.yml        Minecraft server 26.3, pack host (nginx), Suricata 8.0 sensor
minecraft/               server image, entry point, server.properties template
resourcepack/             nginx configuration, staged pack (generated)
suricata/                 sensor image (Alpine 3.24 package), configuration, rules/ncs-minecraft.rules
tools/                    pack staging, benign twin, pack inspection, lab configuration,
                         RCON trigger, capture script, capture simulator, pcap analyzer,
                         alert correlation, vulnerable-build pinning, CVSS calculator
lab/wine/                 single-host lab: download and verify the files of the Windows
                         client, run it under Wine with server, pack host and trigger,
                         and a harness that measures the heap placement of the exploit
lab/linux-asan/           the memory error itself: the fonts of the pack against FreeType
                         2.14.3 and 2.15.0 built with the address sanitizer, on Linux
lab/qemu/                 a Windows 10 guest under QEMU for the client of the PoC: installed
                         without interaction, controlled from the host; the client needs KVM
tests/                    unit tests of the tools and of the detection rules
docs/                     topology, vulnerability analysis, client VM, runbook,
                         detection, mitigation, Wine lab, examples
report/                   the project report          demo/  storyboard of the demo video
```

## Quick start: the chain with a benign pack

On the Docker host (Linux, Docker Engine with the Compose plugin, Python 3.9 or
newer, `make`, `tcpdump`):

```sh
make env                 # then edit .env: HOST_IP, IDS_IFACE, EULA
make test                # unit tests
make sim                 # synthetic captures for the analyzer and the sensor
make ids-test            # replay a synthetic capture through Suricata
make benign              # benign twin of the pack + server.properties
tools/capture.sh start
make up
```

In the VM: Multiplayer > Direct Connect `HOST_IP:25565`, accept the pack.
Back on the host:

```sh
make trigger             # actionbar sequence over RCON
tools/capture.sh stop
make analyze             # stages on the wire, SHA-1 of the pack
make correlate           # incidents from suricata/log/eve.json
```

The benign twin has the layout of the PoC pack with an ordinary font: every
stage runs and nothing is exploited.

## Reproducing the RCE

1. Prepare the vulnerable client: in the VM (`docs/client-vm-setup.md`) or in
   the Windows guest under QEMU (`lab/qemu/README.md`).
2. `make poc` stages the upstream pack (downloads it at a pinned commit and
   checks the published SHA-1), then `make up` reloads the server configuration.
3. Join from the vulnerable client, accept the pack, `make trigger`.
4. Record the evidence as listed in `docs/reproduction-runbook.md`.

The native stage was reproduced in the third form of the lab, a Windows 10
guest under QEMU on a Linux host with KVM (`lab/qemu/`): with the unmodified
pack the game started Calculator from its own process and exited, in 2 of 3
runs (`docs/examples/qemu-rce-run.txt`). The run in the VM of the Docker lab is
prepared from documentation and the upstream PoC and has not been made yet.
In the single-host form (Wine lab) the pack was delivered and both phases
were accepted, but no Calculator appeared there (`docs/wine-lab.md`). The
memory error itself needs no Windows at all: `lab/linux-asan/` shows it on
Linux with an instrumented build of FreeType
(`docs/examples/asan-oob-write.txt`).

## Single host without Windows: the Wine lab

No Docker and no Windows machine are needed. The Windows client 26.3 runs under
Wine on a virtual display with OpenGL in software; the server, the pack host
and the trigger run on the same host, everything on `127.0.0.1`. On Alpine
Linux 3.24 (other distributions need the same tools):

```sh
apk add wine xvfb-run mesa-dri-gallium mesa-gl ffmpeg xdotool mingw-w64-gcc openjdk25 python3
make wine-prepare                          # about 0.8 GB into ~/.cache/ncs_minacraft_rce
python3 tools/build_benign_pack.py          # or: python3 tools/fetch_poc.py --yes
make wine-run ARGS="--record demo.mp4"      # about seven minutes with the PoC trigger
```

Details, options and results are in `docs/wine-lab.md`. The chain was run this
way with the benign twin and with the upstream pack: the capture and the
sensor output are in `docs/examples/lab-capture-*.txt`. The native stage of the
PoC did not occur in this form in any replay; the harness of the lab measures
why (`docs/wine-lab.md`, section 6).

## The memory error itself, and a Windows guest under QEMU

Two more parts of the lab need no Windows machine:

* `lab/linux-asan/` builds FreeType 2.14.3 and 2.15.0 with the address
  sanitizer and loads the fonts of the pack with the calls of the client. The
  access past the point buffer appears with 2.14.3 on 144 of 144 fonts and not
  with 2.15.0 (`docs/examples/asan-oob-write.txt`).
* `lab/qemu/` installs a Windows 10 Enterprise LTSC Evaluation guest under
  QEMU without interaction and controls it from the host, for the native stage
  on a Linux machine. With KVM the native stage of the PoC fired there in 2 of
  3 runs; in pure emulation the client does not run (`lab/qemu/README.md`).

## Detection

`suricata/rules/ncs-minecraft.rules` covers the stages that are visible on the
wire. `tools/correlate_alerts.py` raises one incident per client when stages
add up. The rules see a clear-text Minecraft stream (offline mode) and plain
HTTP; an online-mode server or HTTPS hides the stages, and the success of the
exploit never shows on the network. Details and the validation state:
`docs/detection.md`. The rules were validated with the real engine, Suricata
8.0.8: `make ids-test` replays a capture in the sensor container, `make
ids-local` does the same with the Suricata package of the host.

## Tools

| Tool | Use |
|------|-----|
| `tools/fetch_poc.py --yes` | Stage the upstream PoC pack after verifying its SHA-1; `--check` verifies a staged file |
| `tools/build_benign_pack.py` | Build the benign twin; `--font`, `--faces` |
| `tools/inspect_pack.py PACK` | Static triage: files, font definitions, TrueType font programs, anomalous `IDEF` |
| `tools/configure_lab.py` | Render `minecraft/server.properties` from `.env` and the staged pack |
| `tools/trigger.py --env-file .env` | Send the actionbar sequence; `--dry-run`, `--phases F`, `--player NAME` |
| `tools/capture.sh` | `start [filter]`, `stop`, `status`, `plan` |
| `tools/simulate_delivery.py` | Synthetic capture; `--online-mode`, `--fast`, `--faces` |
| `tools/analyze_pcap.py CAPTURE` | Report of the visible stages; `--json` |
| `tools/correlate_alerts.py EVE` | Incidents from alerts; `--window`, `--min-stages`, `--json` |
| `tools/pin_vulnerable_natives.py` | On the VM: create the vulnerable launcher instance; `--verify DLL` |
| `tools/cvss31.py VECTOR` | Base score of a CVSS v3.1 vector |
| `lab/wine/prepare.py` | Single-host lab: download and verify the files of the Windows client 26.3 with the vulnerable library |
| `lab/wine/run.py --pack PACK` | Single-host lab: server, pack host, client under Wine, trigger; `--record`, `--shots`, `--phases` |
| `lab/wine/harness/analyze.py --fonts DIR` | Replay the FreeType calls of the client on the pack's fonts under Wine and tabulate where the heap puts the interpreter context |
| `lab/linux-asan/asan.py --fonts DIR` | Build FreeType 2.14.3 and 2.15.0 with the address sanitizer and load the pack's fonts with the calls of the client: the access past the point buffer appears with 2.14.3 only |
| `lab/qemu/host.py run --pack PACK` | Windows guest under QEMU (needs KVM): server, pack host, capture, recording, the client in the guest and the trigger; `lab/qemu/README.md` |

## Documentation

| Document | Content |
|----------|---------|
| `report/report.md` | The project report |
| `docs/vulnerability-analysis.md` | Root cause, versions, references, CWE, CVSS |
| `docs/lab-topology.md` | Components, traffic of the chain, sensor placement, isolation |
| `docs/client-vm-setup.md` | Patched reference client and vulnerable instance |
| `docs/reproduction-runbook.md` | Phases A to D with evidence tables |
| `docs/detection.md` | Rules, correlation, limits, validation |
| `docs/mitigation.md` | Fix, measures of a player, verification matrix |
| `docs/wine-lab.md` | Single-host lab under Wine: requirements, options, results |
| `lab/qemu/README.md` | Windows 10 guest under QEMU: hardware virtualisation, usage, measurements, what is verified |
| `demo/demo-script.md` | Storyboard of the demo video |

## References

* Upstream PoC and write-up: <https://github.com/bikini/minecraft2shell>
* FreeType fix: <https://github.com/freetype/freetype/commit/1803559c4ee407d0bcbf2a67dbe96690cee869d2>
* Disclosure: <https://www.openwall.com/lists/oss-security/2026/06/06/1>
* Project Zero issue: <https://project-zero.issues.chromium.org/issues/505355061>

Packet identifiers follow the tables for protocol 777 of
[minecraft.wiki](https://minecraft.wiki/w/Java_Edition_protocol/Packets)
(CC BY-SA 3.0).
