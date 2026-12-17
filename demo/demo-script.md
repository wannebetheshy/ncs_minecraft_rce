# Demo script

Storyboard for the demo video (about 9 minutes). Record the Docker host
terminal and the VM screen side by side. The demo follows
`docs/reproduction-runbook.md`; everything is recorded in the isolated lab.

The video shows only what happened in the lab. If the native stage was not
reproduced in the lab used for the recording, the speaker says so in scene 8
instead of showing Calculator.

| # | Time | Scene | What to show and say |
|---|------|-------|----------------------|
| 1 | 0:00 | Title | Topic, team members, repository. One sentence on scope: isolated lab, a server in Docker, a client in a VM, no public server |
| 2 | 0:30 | The chain | Diagram from `docs/lab-topology.md`: control, join, pack push, download, actionbar trigger, exploitation inside the client |
| 3 | 1:00 | Root cause | The two code snippets of `docs/vulnerability-analysis.md`: the limit of `Ins_SHZ` before and after the fix. Versions: Minecraft 26.3, stock `lwjgl-freetype:3.4.3`, FreeType 2.14.3; fixed in 2.15.0; no CVE |
| 4 | 1:45 | Lab | `docker compose ps`: server, pack host, sensor (Suricata 8.0). The VM settings: host-only adapter |
| 5 | 2:15 | What the pack is | `make poc`: the pack is fetched at a pinned commit and checked against the published SHA-1; `make inspect`: verdict `SUSPECT`, 144 of 144 fonts with an `IDEF` on SHZ |
| 6 | 3:00 | Start | `tools/capture.sh start`, `make up`, the server log reaches `Done` |
| 7 | 3:30 | Benign twin (short) | With the twin pack: join, accept, `make trigger`. The action bar stays blank, because the first provider of each font is a blank space glyph, and nothing else happens. One sentence: every stage ran, no exploit |
| 8 | 4:15 | Reproduction | In the VM: hash of `freetype.dll` of the `26.3-vulnerable` instance is `fcac5b5a...`. Join, accept the pack. On the host: `make trigger`. Screen recording of the VM until Calculator opens and the game exits |
| 9 | 6:00 | Evidence on the host | `tools/capture.sh stop`, `make analyze`: stages 0–4 and `SHA-1 MATCH`. `make correlate`: `INCIDENT` with four stages. `fast.log` with the alerts, the stored pack in `suricata/log/filestore` |
| 10 | 7:00 | Mitigation | The patched stock installation: the DLL hash differs; the same pack and the same trigger, nothing happens; the capture shows the same stages. Then *Server Resource Packs: Disabled*: no download in the capture. `captures/sim-online-mode.pcap`: the blind spot of encryption |
| 11 | 8:30 | Conclusion | What a sensor can and cannot see; update first, server packs off second; link to the report |

## Recording without a Windows machine: the Wine lab

Scenes 4 to 9 can be recorded in the single-host form (`docs/wine-lab.md`):
the Windows client runs under Wine on a virtual display, the server, the pack
host and the trigger on the same host. The recording of the display comes from
`lab/wine/run.py`; the terminal with its stage lines is recorded separately.

| # | Scene | What to record and say |
|---|-------|------------------------|
| 4 | Lab | The components on one host: `make wine-prepare` has downloaded the files of the client; `ls ~/.cache/ncs_minacraft_rce/deps`. One sentence: everything binds to `127.0.0.1` |
| 5, 6 | Pack and start | As above; instead of `make up`: terminal 1 `tcpdump -i lo -w lab.pcap 'tcp port 25565 or tcp port 25575 or tcp port 8766'`, terminal 2 `make wine-run ARGS="--record demo.mp4"` |
| 7 | Benign twin | `make wine-run PACK=<benign twin>`: the game window joins, `PACK_SERVED`, `STOCK_CLIENT_PACK_READY`, phase F runs; the action bar stays blank for the fonts of the pack |
| 8 | Reproduction | With the upstream pack: the stage lines `PACK_SERVED`, `CLIENT_JOINED`, `STOCK_CLIENT_PACK_READY`, then `F 001/144 ... accepted` up to `A 144/144`. State what happened on this host: whether `POC_SUCCESS` or `POC_FAILURE` was printed, and what that means |
| 9 | Evidence | `python3 tools/analyze_pcap.py lab.pcap`, `make ids-local REPLAY=lab.pcap`, `make correlate EVE=build/suricata-local/eve.json`, `python3 tools/inspect_pack.py build/suricata-local/filestore/8a/8ac18bc8...da01` |

`demo/record-host.sh` needs Docker for its scenes *lab*, *detect* and
*stored*; in this form it skips them and the commands of scene 9 are run by
hand.

## Scene 8 in the Windows guest under QEMU

The native stage was recorded in a Windows 10 guest under QEMU with KVM on
the Linux host (`lab/qemu/README.md`), with the stock client 26.3 and the
unmodified pack. The clip of 41.6 s shows the client starting and downloading
the pack, phases F and A in speed-up (24x and 8x), and the last seconds at
real speed: the game starts Calculator and exits. In the recorded run it
happened in phase A, after the actionbar on font `ctf:deferred-053`; the
exploit fired in 2 of 3 runs. `lab/qemu/make-clip.py` cuts the clip from the
recording of the guest display; `lab/qemu/host.py run` produces the recording
and the capture. The speaker states that it does not fire in every run.

## Checklist before recording

- [ ] `make test` passes.
- [ ] `make ids-local` passes: the rules are accepted by the engine and the replay raises an incident.
- [ ] `demo/record-host.sh` dry run: it walks through the host scenes with their captions and line to say, and lists what is still missing; on the recording press Enter between scenes.
- [ ] The benign twin run works end to end (phase B of the runbook, or `make wine-run`).
- [ ] Both client instances are installed and their `freetype.dll` hashes are known.
- [ ] For the Wine lab: `make wine-prepare` has run and `make wine-run` reaches `STOCK_CLIENT_PACK_READY`.
- [ ] For the Windows guest: `/dev/kvm` is usable by the user and `lab/qemu/vm.sh run` boots the guest until its service polls.
- [ ] The client has no route to the Internet during the recording (VM without a network adapter, or a host without outbound access).
- [ ] Terminal font is readable on video; the trigger log is visible.

## Evidence to collect while recording

Screen recording; `captures/*.pcap`; `captures/trigger.log` or the `run.log`
of `lab/wine/run.py`; `suricata/log/eve.json` and `fast.log` (or
`build/suricata-local/`); the stored pack file; the client's `logs/latest.log`;
a process listing that shows Calculator next to the game, if the native stage
was reproduced.

## After the recording

Remove the PoC pack from the lab (`make benign` or `make down`) and put the
video link into the report and Moodle.
