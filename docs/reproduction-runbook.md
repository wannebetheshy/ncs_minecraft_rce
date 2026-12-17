# Reproduction runbook

The runbook goes from a simulated check that needs no game client to the
reproduction of the RCE in the isolated VM and the verification of the
mitigations. Commands run on the Docker host in the repository directory unless
stated otherwise. Record every observation in the tables; the report quotes them.

The PoC pack is a working exploit. Serve it only to the client of the lab.

The lab has three forms ([lab-topology.md](lab-topology.md)): the Docker host
with the Windows VM; one Linux host where the Windows client runs under Wine
([wine-lab.md](wine-lab.md)); and a Linux host with KVM where the client runs
in a Windows 10 guest under QEMU (`lab/qemu/README.md`). Phases A, B and C of
the runbook describe the VM lab; phase C has a table for each of the two other
forms.

## Phase A: tooling check without a client

| Step | Command | Expected | Observed |
|------|---------|----------|----------|
| A1 | `make test` | all unit tests pass | 94 tests, OK |
| A2 | `make sim` | `captures/sim-delivery.pcap` and `captures/sim-online-mode.pcap` are written (synthetic) | both written |
| A3 | `python3 tools/analyze_pcap.py captures/sim-delivery.pcap` | one Minecraft session, the pack push, 288 actionbars, the download, `SHA-1 MATCH` | as expected; `examples/analyze-sim-delivery.txt` |
| A4 | `python3 tools/analyze_pcap.py captures/sim-online-mode.pcap` | the stream after login is reported as unreadable (encrypted) | as expected; `examples/analyze-sim-online-mode.txt` |
| A5 | `make ids-test` | `suricata -T` succeeds, the replay produces alerts, the correlation prints `INCIDENT client 192.168.56.20` | |
| A6 | `make ids-local` | the same with the Suricata package of the host, without Docker | 7 rules loaded, 0 failed (Suricata 8.0.8); alerts from all seven rules; the pack is stored; `INCIDENT client 192.168.56.20`; `examples/suricata-replay.txt` |

A5 replays in the sensor container (image `ncs/suricata:8.0`, Suricata 8.0 from
the Alpine 3.24 repository); A6 runs the same replay outside a container. The
sensor configuration was validated with the real engine in A6; A5 needs the
Docker host.

## Phase B: the chain end to end with the benign twin pack

The benign twin has the layout of the PoC pack but an ordinary font: every
stage runs and nothing is exploited. Do this first, with any client.

| Step | Where | Command or action | Expected |
|------|-------|-------------------|----------|
| B1 | host | `make env`, then edit `.env`: `HOST_IP`, `IDS_IFACE`, `EULA=TRUE` | - |
| B2 | host | `make benign` | `resourcepack/www/resource-pack.zip` and `minecraft/server.properties` are written |
| B3 | host | `tools/capture.sh start` | tcpdump writes `captures/<time>.pcap` |
| B4 | host | `make up` | server, pack host and sensor start; `docker compose ps` shows them running |
| B5 | host | `curl -s -o /dev/null -w "%{http_code} %{size_download}\n" http://HOST_IP:PACK_HTTP_PORT/resource-pack.zip` | `200` and the pack size |
| B6 | VM | client: Multiplayer > Direct Connect `HOST_IP:25565` | the pack prompt appears; accept it; the client joins the flat, peaceful world |
| B7 | host | `make trigger` | phase F then phase A run; the log shows `accepted` for every face |
| B8 | VM | watch the action bar | the bar is rendered, blank for the fonts of the twin pack (their first provider is a blank space glyph); the client stays in the game |
| B9 | host | `tools/capture.sh stop`, `make analyze`, `make correlate` | the analyzer prints stages 0 to 4 and `SHA-1 MATCH`; the sensor reports an incident |

## Phase C: reproduction on the vulnerable client

| Step | Where | Command or action | Expected | Observed |
|------|-------|-------------------|----------|----------|
| C1 | host | `make poc` | the upstream pack is staged, SHA-1 `f2e2859318152e32fc331d2291c2ec40ffb3c372`; `server.properties` is re-rendered | |
| C2 | host | `make up` | the server is recreated and loads the new pack hash | |
| C3 | host | `tools/capture.sh start` | capture running | |
| C4 | VM | start the **26.3-vulnerable** instance; check `freetype.dll` SHA-256 `fcac5b5a...` (see `client-vm-setup.md`) | vulnerable build confirmed | |
| C5 | VM | join `HOST_IP:25565`, accept the pack prompt | the client downloads and applies the pack, then joins the world | |
| C6 | host | `make trigger` | phase F: 144 actionbars accepted (about 95 s); quiet period 15 s; phase A begins | |
| C7 | VM | watch the game and the task bar | during phase A the game process exits and Calculator opens; the trigger log shows the client leaving | |
| C8 | host | `tools/capture.sh stop`, `make analyze` | stages 0 to 4 on the wire, `SHA-1 MATCH` with the PoC hash | |
| C9 | host | `make correlate`; `sudo less suricata/log/fast.log` | incident with stages `pack_push -> pack_fetch -> pack_transfer -> actionbar_font` | |
| C10 | host | `sudo ls suricata/log/filestore/*/` then `sudo python3 tools/inspect_pack.py <stored file>` | the stored file has the PoC SHA-1; verdict `SUSPECT`, 144 of 144 fonts flagged | |

Evidence to keep from phase C: a screen recording of C5 to C7, `captures/trigger.log`,
`docker compose logs minecraft > captures/server.log`, the client's `logs/latest.log`,
`captures/*.pcap`, `suricata/log/eve.json` and `fast.log`.

If Calculator does not open: the exploit depends on the heap layout and is
made for one exact FreeType build. Check C4 first, then confirm with the
benign twin that delivery and trigger work (phase B), and note the outcome as
it is. A run that does not execute code but crashes the client is still a
result. Under Wine the native stage did not occur in the runs made there
(table below); it did in a Windows guest under QEMU with KVM (the table after
it), which is the form to use where no Windows machine is at hand.

### Phase C on one host: the Wine lab

The same steps in the single-host form, run by `lab/wine/run.py`
([wine-lab.md](wine-lab.md)). Requirements: `apk add wine xvfb-run
mesa-dri-gallium mesa-gl ffmpeg xdotool mingw-w64-gcc openjdk25`, and
`tcpdump` and `suricata` for the capture.

| Step | Command or action | Expected | Observed (2026-12-16) |
|------|-------------------|----------|-----------------------|
| W1 | `make wine-prepare` | the files of the Windows client 26.3 are downloaded and verified; the stock `lwjgl-freetype:3.4.3` is pinned; `freetype.dll` SHA-256 `fcac5b5a...` | vulnerable build confirmed by the hash |
| W2 | `python3 tools/fetch_poc.py --yes` | the upstream pack is staged, SHA-1 `f2e28593...` | SHA-1 `f2e28593...` printed by `run.py` and matched in the capture |
| W3 | terminal 1: `tcpdump -i lo -w lab.pcap 'tcp port 25565 or tcp port 25575 or tcp port 8766'` | capture running on the loopback interface | `lab-run1.pcap`, 16,122 packets |
| W4 | terminal 2: `make wine-run ARGS="--record demo.mp4"` | the server starts, the client joins and fetches the pack, the trigger runs both phases | `PACK_SERVED`, `CLIENT_JOINED`, `STOCK_CLIENT_PACK_READY`; F 144 of 144 accepted (93 s), pause 15 s, A 144 of 144 accepted (172 s) |
| W5 | watch the display | during phase A the game process exits and `calc.exe` opens | **not observed:** no `calc.exe` process, the client stayed in the game; `POC_FAILURE` |
| W6 | Ctrl-C in terminal 1; `python3 tools/analyze_pcap.py lab.pcap` | stages 0 to 4 on the wire, `SHA-1 MATCH` with the PoC hash | as expected; `examples/lab-capture-analysis.txt` |
| W7 | `make ids-local REPLAY=lab.pcap` | incident with the stages of the chain; the pack is stored | `INCIDENT client 127.0.0.1` with all five stages (317 alerts in the saved replay); `examples/lab-capture-suricata.txt` |
| W8 | `python3 tools/inspect_pack.py build/suricata-local/filestore/8a/8ac18bc8...da01` | the stored file has the PoC SHA-1; verdict `SUSPECT`, 144 of 144 fonts flagged | as expected |

Because operator, server, pack host and client share `127.0.0.1` in this form,
the incident of W7 contains the RCON stage as well. What W5 means for the
reproduction is in [wine-lab.md](wine-lab.md), section 6.

### Phase C in a Windows guest under QEMU

Where no Windows machine is at hand, the same phase runs in the Windows 10
guest of `lab/qemu/` on a Linux host with KVM (`lab/qemu/README.md`). The
host runs the server, the pack host, the capture and the recording;
`lab/qemu/host.py` drives the client in the guest.

| Step | Command or action | Expected | Observed (2026-12-17) |
|------|-------------------|----------|-----------------------|
| G1 | `VM_DISPLAY=:96 lab/qemu/vm.sh run` | the guest boots and its service polls the host | boot in 16 to 26 s |
| G2 | `python3 lab/qemu/vmctl.py serve --share share --inbox inbox &`; once: `python3 lab/qemu/host.py setup` | the files of the client and the software OpenGL are in the guest | done once; the game files were transferred within seconds |
| G3 | `python3 lab/qemu/host.py run --pack resourcepack/www/resource-pack.zip --frame-factor 1.5 --cycles 4 --later-phases A` | server, pack host, capture and recording start; the client joins and fetches the pack | in the world with the pack applied after 32 to 36 s; pack SHA-1 `f2e28593...` |
| G4 | watch the guest | during phase A the game exits and Calculator opens | **observed** in the recorded run: phase F 144 of 144; after the actionbar on font `ctf:deferred-053` the server answered "No player was found"; the watcher logged `CALCULATOR calc pid=6188 parent=1768` (the `javaw.exe` of the game); the game exited with code 0. It fired in 2 of 3 runs |
| G5 | `python3 tools/analyze_pcap.py <run>/run.pcap` | stages 0 to 4 on the wire, `SHA-1 MATCH` | as expected: 198 actionbar packets on 144 fonts, `F` x144 and `A` x54; `examples/qemu-rce-run.txt` |
| G6 | `make ids-local REPLAY=<run>/run.pcap` | incident with all five stages, as in the Wine lab | `INCIDENT client 127.0.0.1` with all five stages; 212 alerts (2; 199; 1; 1; 1; 1; 7) |

The exploit does not fire in every pass: in the second of the three runs all
576 actionbars were accepted and the client stayed in the world.

## Phase D: mitigation and verification

Detailed in `mitigation.md`. Summary of the tests:

| Test | Client | Setting | Expected |
|------|--------|---------|----------|
| T1 | vulnerable | PoC pack, trigger | code execution: Calculator, client exits (phase C) |
| T2 | patched (stock 26.3) | PoC pack, trigger | no code execution, the client stays in the game; the capture shows the same network stages |
| T3 | vulnerable | Server Resource Packs: Disabled, required pack | no download (no HTTP request in the capture), the player is disconnected |
| T4 | vulnerable | prompt declined | as T3 |
| T5 | vulnerable | benign twin pack | the actionbar is rendered, blank for the fonts of the pack (their first provider is a blank space glyph); the client stays in the game |

The blind spot of encryption has not been exercised with a real client yet.
The synthetic capture of `make sim` shows it: the analyzer reports the stream
as unreadable after the login start (`docs/examples/analyze-sim-online-mode.txt`),
and the sensor raises no alert on `captures/sim-online-mode.pcap`. A run of
the Docker lab with `ONLINE_MODE=true` remains to be made.

T1 was observed in the Windows guest under QEMU with KVM: in 2 of 3 runs the
game started Calculator from its own process and exited
(`examples/qemu-rce-run.txt`). In the Wine lab with the vulnerable library:
T1 gave no code execution, the client stayed in the game and the network
stages were those of phase C; in T5 the twin pack was fetched and loaded, the
server accepted all 144 actionbars of phase F, and with a visible twin font
the bar stayed blank for the fonts of the pack
([wine-lab.md](wine-lab.md), section 6). T2 to T4, and T5 in the Windows
guest, are open.

## Isolation checklist

- [ ] The VM has a host-only adapter and no route to the Internet during the test.
- [ ] In the single-host form, the lab host has no outbound network access during the run (the server, RCON and the pack host bind to `127.0.0.1` only).
- [ ] Container ports are published on `HOST_IP` only (default of `docker-compose.yml`).
- [ ] The PoC pack is removed from the pack host after the tests (`make benign` or `make down`).
- [ ] No capture, log or stored file leaves the lab except for the report.
