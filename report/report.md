# Application Security: Minecraft client RCE through a server resource pack

**Course:** Network and Cyber Security (F26), group project
**Topic:** *minecraft2shell* — out-of-bounds write in FreeType `Ins_SHZ`: exploitation and mitigation
**Repository:** <https://github.com/Troshkins/ncs_minacraft_rce>

| Member | GitHub | Responsibilities |
|--------|--------|------------------|
| Pavel Troshkin | troshkins | lab topology, client VM and the vulnerable build, reproduction runbook, mitigation and its verification |
| Alexander Bilalov | wannebetheshy | Docker lab (Minecraft server, pack host), vulnerability analysis, report |
| Egor Neyalov | meliman | resource pack tooling (PoC staging, benign twin, static inspection), RCON trigger, demo |
| Maksim Kalinin | enter_session | traffic capture and analysis, Suricata sensor, detection rules, alert correlation |

The sections follow both outlines of the assignment:

| Assignment (project) | Assignment (Application Security) | Section |
|----------------------|-----------------------------------|---------|
| I. Goal and tasks | | 1 |
| II. Execution plan, methodology | III. Environment preparation | 2, 5 |
| III. Development of solution and tests | | 6, 8 |
| | I. Attack surface and scenarios | 3 |
| | II. Vulnerabilities description, CWE and CVSS | 4 |
| | IV. Exploit steps and defense mechanisms observation | 7, 9 |
| IV. Difficulties faced, new skills | V. Difficulties faced | 10, 11 |
| V. Conclusion, contemplations, judgment | VI. Conclusion, contemplations and judgment | 12 |

## Status of the practical part

| Part | State |
|------|-------|
| Vulnerability analysis from primary sources | done, section 4 and `docs/vulnerability-analysis.md` |
| Lab, pack tooling, trigger, capture, analyzer, rules, correlation | implemented, 94 automated tests pass |
| Static triage of the PoC pack | done: 144 of 144 fonts flagged |
| The memory error itself, with an instrumented build | shown natively on Linux: FreeType 2.14.3 reads and writes past the point buffer in `Move_Zp2_Point` on 144 of 144 fonts; 2.15.0 reports nothing |
| Rules with the real engine (Suricata 8.0.8) | done: configuration and rules accepted; the replay of the simulated capture alerts from all seven rules and raises an incident |
| Chain with the real client 26.3 | done in the single-host lab (Wine): benign twin, delivery and trigger of the PoC pack, capture, analyzer, sensor |
| Native stage of the PoC | reproduced in a Windows 10 guest under QEMU with KVM (`lab/qemu/`): in 2 of 3 runs the game started Calculator from its own process and exited. Under Wine the same pack does not fire; the harness of the lab measures why (`docs/wine-lab.md`, section 6) |
| Reproduction in the VM, mitigation tests on Windows | T1 is observed in the guest under QEMU, which needs KVM (in pure emulation the client does not run). T2 to T4 are open: the client with the rebuilt library and the settings of a player were not run against the exploit |
| Demo video | recorded: every stage on the wire with the real client, the native stage in the Windows guest, the memory error under the address sanitizer, the evidence on the host; the storyboard is `demo/demo-script.md` |

## 1. Goal and tasks

**Goal.** Understand, reproduce in an isolated lab, detect and mitigate the
remote code execution that a malicious Minecraft server achieves against a
client through a crafted resource pack.

The approval asked for three things that the project answers explicitly: the
exact vulnerable versions of the client and of FreeType, the CVE or advisory
reference, and a focus on understanding and detecting the attack chain instead
of building a weaponised exploit. All exploitation stays in the isolated lab;
no public server is involved.

Tasks: analyse the vulnerability (root cause, versions, CWE, CVSS); deploy a
Minecraft server in Docker and a vulnerable client in a Windows VM; reproduce
the delivery of the PoC pack; capture and analyse the traffic; evaluate what an
IDS can detect and where it is blind; develop detection signatures; apply a
mitigation and verify it.

## 2. Execution plan and methodology

1. **Research.** Read the upstream PoC, the fix commit, the disclosure post and
   the launcher metadata. Every statement about versions in this report goes
   back to one of these sources.
2. **Safety first.** Build a *benign twin* of the PoC pack: same layout, an
   ordinary font. Every stage of the chain is developed and tested with it
   before the working exploit is used.
3. **Separation of stages.** Treat the attack as a chain of stages, decide for
   each stage whether it crosses the network, and build a tool per stage.
4. **Testable tooling.** All tools depend only on Python's standard library and
   come with unit tests. A simulator writes the wire format of the chain
   without any Minecraft software, so the analyzer and the rules can be tested
   before the lab exists.
5. **Reproduce, detect, mitigate, verify.** Run the chain in the VM with the
   sensor recording, then repeat it against the patched client and with the
   mitigations of a player, and compare. The chain was run in the
   single-host lab and, for the native stage, in a Windows guest under QEMU;
   the run in the VM of the original plan and the comparison with the
   patched client are open.

The lab consists of a Docker host (Linux) and a Windows VM connected by a
host-only network: `docs/lab-topology.md`. A second form of the lab runs the
Windows client under Wine on the Linux host itself, with the server and the
pack host next to it (`docs/wine-lab.md`). It was used where no Windows machine
was available. A third form holds the client in a Windows 10 guest under QEMU
on the same Linux host (`lab/qemu/`); it needs hardware virtualisation and
provided the real Windows heap for the native stage.

```
trigger (RCON) ──> Minecraft server 26.3 (container) ──pack push, actionbars──> client 26.3 (Windows VM)
                              │                                                        │
                              └── URL ──> nginx (container) <──── HTTP GET /resource-pack.zip ────┘
                                     Suricata (container, host network) captures the interface
```

## 3. Attack surface and scenarios

**Attack surface.** A Minecraft Java client renders TrueType fonts that a
resource pack provides with FreeType through LWJGL. A server can hand a pack to
every player who joins. Loading a glyph runs the hinting instructions stored in
the font, and the server decides which text the client renders, so it decides
which fonts are loaded and in which order.

**Scenario.**

1. The player joins the malicious server (any server address is enough).
2. The server announces a resource pack and requires it. The client asks the
   player, who accepts, or does not ask because the server is trusted.
3. The client downloads the pack over HTTP and applies it.
4. The server sends actionbar text that names the fonts of the pack one after
   another: "F" on faces 000–143, a pause, "A" on faces 000–143.
5. Rendering the text loads the glyphs; hinting reaches the out-of-bounds
   write; the font's bytecode takes control and starts a native program
   (Calculator in the PoC).

**Variations.** Online-mode servers (public servers) encrypt the stream after
the first login packet. A pack can be served over HTTPS. A player can decline
the pack, disable server packs, or play a patched client. Each variation is a
test in the verification matrix.

## 4. Vulnerability description

Full analysis: `docs/vulnerability-analysis.md`.

**Component and versions.**

| Layer | Vulnerable | Fixed |
|-------|------------|-------|
| FreeType | 2.14.3 and earlier releases with the old limit | 2.15.0 |
| `lwjgl-freetype` | stock `3.4.3`, bundling FreeType 2.14.3 | `3.4.3-mojang-2.15.0` |
| Minecraft Java Edition | 26.3 with the stock library | 26.3 with the rebuilt library from the launcher metadata |

**Reference.** No CVE is assigned (checked on 2026-12-16). The references are
Project Zero issue 505355061, FreeType work item 1420, the fix commit
`1803559c` of 2026-04-23 and the oss-security post of 2026-06-05.

**Root cause.** `Ins_SHZ` in `src/truetype/ttinterp.c` takes the number of
points to shift from the last entry of the zone's contour table, a value the
font supplies, instead of from the number of points the zone holds. A crafted
composite glyph reports more points than were allocated, and the loop writes
past the end of the heap buffer through `Move_Zp2_Point`. The fix computes the
limit as `zp2.n_points - 4`.

**Measured.** The fonts of the PoC pack, unmodified, were loaded with the
calls the client makes, against FreeType built with the address sanitizer on
Linux (`lab/linux-asan/`). With 2.14.3 the load of the trigger glyph moves a
zone of 5 points whose limit, 66, comes from its contour table while the zone
starts at point 65 of the 104-point buffer: 27 points lie beyond the buffer.
Each x coordinate is read and written there, changed by `+0x80` and put back,
and the glyph load still returns error 0. It happens on 144 of 144 fonts.
With 2.15.0 the same run gives no report
(`docs/examples/asan-oob-write.txt`).

**From the write to code execution.** The sweep corrupts FreeType's execution
context, which makes the interpreter run a program the font installed with
`IDEF` for opcode 0x36 (SHZ). That program builds a ROP chain with regular font
instructions, pivots the stack and calls `WinExec("calc.exe")`.

**CWE.**

| CWE | Role |
|-----|------|
| CWE-787 Out-of-bounds Write | Effect: writing past the end of the point array |
| CWE-805 Buffer Access with Incorrect Length Value | Cause: a loop limit that is not the length of the buffer |
| CWE-122 Heap-based Buffer Overflow | Location: heap memory of other objects |

**CVSS 3.1.** No official score exists; `tools/cvss31.py` computes ours.

| Vector | Score | Situation |
|--------|-------|-----------|
| `AV:N/AC:H/PR:N/UI:R/S:U/C:H/I:H/A:H` | **7.5 High** | Default: the player has to accept the pack |
| `AV:N/AC:H/PR:N/UI:N/S:U/C:H/I:H/A:H` | **8.1 High** | No prompt: trusted server or packs allowed |
| `AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H` | 9.8 Critical | If the exploit were reliable; it is not |

`AC:H` reflects that the exploit depends on the heap layout, tries 144 font
variants and is made for one exact FreeType build.

## 5. Environment preparation

| Component | Where | Details |
|-----------|-------|---------|
| Minecraft server 26.3 | container | vanilla jar from Mojang, checked against the SHA-1 of the version manifest; runs as an unprivileged user; RCON enabled; `require-resource-pack=true` |
| Resource pack host | container | nginx serving only `/resource-pack.zip` over HTTP |
| Suricata 8.0.8 | container, host network; image `ncs/suricata:8.0` (Alpine 3.24 package). In the single-host lab: the Suricata package of the host | local rule set, files stored, `eve.json` and `fast.log` |
| Trigger | Docker host | `tools/trigger.py`, the actionbar sequence over RCON |
| Client 26.3 | Windows VM, host-only network | vulnerable instance with the stock `lwjgl-freetype:3.4.3`, and the patched stock installation as reference |
| Single-host lab (Wine) | Linux host, everything on `127.0.0.1` | the Windows client 26.3 under Wine 11 on a virtual display with OpenGL in software; server and pack host on the same host; `lab/wine/prepare.py` downloads and verifies the files of the client and pins the vulnerable library |
| Windows guest under QEMU | Linux host with KVM; the guest on the user-mode network of QEMU, the server and the pack host on the host | Windows 10 Enterprise LTSC Evaluation, installed without interaction and controlled from the host; the stock client 26.3 with the stock library inside, OpenGL in software through Mesa; `lab/qemu/README.md` |

Steps: `make env` and edit `.env`; `make benign` or `make poc` to stage a pack;
`make up` to start the lab. The client is prepared as described in
`docs/client-vm-setup.md`: because Mojang fixed the bug through the launcher
metadata, the vulnerable library is pinned on purpose with
`tools/pin_vulnerable_natives.py`, and the `freetype.dll` is verified by its
SHA-256 before the test.

## 6. The solution as a proof of concept

| Tool | Purpose |
|------|---------|
| `tools/fetch_poc.py` | Downloads the upstream pack at a pinned commit, verifies the published SHA-1 and stages it for the pack host |
| `tools/build_benign_pack.py` | Builds the benign twin of the pack with the same layout |
| `tools/inspect_pack.py` | Static triage of a pack: file list, font definitions, TrueType font programs, anomalous `IDEF` definitions |
| `tools/configure_lab.py` | Renders `server.properties`: pack URL, SHA-1, pack UUID, RCON password |
| `tools/trigger.py` | Sends the actionbar sequence of the PoC over RCON and logs what the server accepted |
| `tools/capture.sh` | Starts and stops tcpdump on the lab interface |
| `tools/simulate_delivery.py` | Writes a synthetic capture of the chain without Minecraft software |
| `tools/analyze_pcap.py` | Reassembles a capture and reports the stages that are visible on the wire |
| `suricata/rules/ncs-minecraft.rules` | Seven rules for the visible stages, with stage metadata |
| `tools/correlate_alerts.py` | Groups alerts by client and raises an incident when stages add up |
| `tools/cvss31.py` | Base score of a CVSS v3.1 vector |
| `lab/wine/prepare.py` | Single-host lab: downloads and verifies the files of the Windows client 26.3 and pins the vulnerable library |
| `lab/wine/run.py` | Single-host lab: server, pack host, client under Wine, trigger and the watch for Calculator, in one run |

**Tests.** `make test` runs 94 unit tests. They cover the checksum handling of
the pack staging, the layout of the benign twin, the bytecode scanner of the
inspector, the RCON client against a simulated server, the reassembly of TCP
streams (retransmissions, gaps, cut packets), both capture file formats, the
structure of the detection rules and the meaning of their patterns on the
simulated wire format, the alert correlation and the CVSS calculation.

**Results obtained so far.**

* Static triage of the PoC pack (`docs/examples/inspect-poc-pack.txt`): 289
  entries, 144 font definitions and 144 TrueType fonts; every font program
  starts with an `IDEF` on SHZ (opcode 0x36); verdict `SUSPECT`, 144 of 144.
  Among the 44 fonts installed on the development machine (32 with a font
  program) none is flagged.
* Analysis of the synthetic capture of the offline-mode chain
  (`docs/examples/analyze-sim-delivery.txt`): RCON control channel with 288
  actionbar commands; resource pack push; 288 `Set Action Bar Text` packets
  with 144 fonts; HTTP download of 53,895 bytes whose SHA-1 equals the announced
  hash (`SHA-1 MATCH`).
* The same chain in online mode (`docs/examples/analyze-sim-online-mode.txt`):
  after the encryption request 8,334 bytes in both directions are unreadable
  and neither the push nor the actionbars are visible.
* The rules with the real engine, Suricata 8.0.8: the configuration is
  accepted and all seven rules load. The replay of the simulated capture
  alerts from all seven rules (2; 295; 1; 1; 1; 1; 5), stores the pack and
  reports an incident for the client with four stages
  (`docs/examples/suricata-replay.txt`). This replay caught two mistakes that
  the unit tests could not: the rule for the download assumed a User-Agent
  that the real client does not send, and the simulated TCP handshake carried
  wrong acknowledgement numbers, so the engine never saw established flows.
  Both were corrected, and the real client confirmed the User-Agent.
* The real client 26.3 in the single-host lab (`docs/wine-lab.md`), with the
  upstream pack: the pack is fetched and loaded, phase F and phase A are
  accepted for all 144 faces. The analyzer reads the capture of the real
  protocol 777: the resource pack push, the answers of the client, 288
  actionbar packets on 144 fonts, and the download of 319,477 bytes with
  `SHA-1 MATCH` (`docs/examples/lab-capture-analysis.txt`).
* The same client with a benign twin whose font renders at a visible size:
  the actionbar stays blank for the fonts of the pack. The text is drawn with
  the blank space glyph of the first provider, while the TrueType provider is
  still asked for the glyph (`docs/examples/visible-actionbar.jpg`). A blank
  bar is therefore the expected picture for this pack, not a sign that the
  trigger failed.
* The heap of the game process under Wine, traced on the allocation call
  sites of `freetype.dll` while the pack was applied: 288 blocks of 832
  bytes, 144 interpreter contexts and 144 point buffers; 271 of the 287 gaps
  between neighbouring blocks are multiples of 0x360, and no point buffer has
  an interpreter context 0x350 above it.
* The same capture through Suricata 8.0.8: 317 alerts, alerts from all seven
  rules (2; 288; 1; 1; 1; 1; 23), the pack stored and flagged `SUSPECT` by
  the inspector, and one incident with all five stages
  (`docs/examples/lab-capture-suricata.txt`).
* The native stage in a Windows 10 guest under QEMU with KVM (`lab/qemu/`):
  with the unmodified pack and the trigger timing of the upstream PoC the
  game started Calculator from its own process and exited, in 2 of 3 runs.
  In the recorded run it happened in phase A, after the actionbar on font
  `ctf:deferred-053`: the watcher in the guest logged
  `CALCULATOR calc pid=6188 parent=1768`, the parent being the `javaw.exe` of
  the game, and the game exited with code 0. The capture of that run shows
  the same stages as a run without code execution
  (`docs/examples/qemu-rce-run.txt`).

The first three results come from synthetic captures: they show that the
tooling decodes the wire format. The others come from the real engine and
from the real client.

## 7. Exploit steps and observation of defense mechanisms

The full procedure with commands is `docs/reproduction-runbook.md`. Summary:

| Step | Action | Expected | Observed |
|------|--------|----------|----------|
| 1 | Stage the PoC pack: `make poc` | SHA-1 `f2e28593...` verified, configuration rendered | |
| 2 | Start capture and lab: `tools/capture.sh start`, `make up` | server, pack host and sensor run | |
| 3 | Verify the client: SHA-256 of `freetype.dll` | `fcac5b5a...`, the vulnerable build | `fcac5b5a...` in the single-host lab; the preparation script stops on any other build |
| 4 | Join the server from the VM, accept the pack prompt | the pack is downloaded and applied | single-host lab: pack fetched, client joined, resources reloaded with the pack; the same in the Windows guest |
| 5 | `make trigger` | phase F: 144 actionbars accepted; pause; phase A | single-host lab: 144 of 144 accepted in phase F (93 s) and in phase A (172 s), pause 15 s. Windows guest, recorded run: 144 of 144 in phase F (93 s); in phase A accepted up to the actionbar on font `ctf:deferred-053`, then the server answered "No player was found" |
| 6 | Watch the VM | in phase A the game exits and Calculator opens | **observed in the Windows guest under QEMU with KVM:** Calculator started by the game (`calc` pid 6188, parent the `javaw.exe` of the game, pid 1768), the game exited with code 0; in 2 of 3 runs. Under Wine: no Calculator, the client stayed in the game |
| 7 | `tools/capture.sh stop`, `make analyze` | stages 0–4 on the wire, `SHA-1 MATCH` | as expected, with the PoC hash |
| 8 | `make correlate`, `fast.log`, file store | incident with four stages; the stored pack is flagged by the inspector | incident with all five stages, because the operator and the client share one address in this lab; stored pack: `SUSPECT`, 144 of 144 fonts |

The column *Observed* holds the results of the single-host lab
(`docs/wine-lab.md`), steps W1 to W8 of the runbook, and for steps 4 to 6
those of the Windows guest under QEMU (`docs/examples/qemu-rce-run.txt`). The
run in the VM of the original plan has not been made.

## 8. Network traffic: analysis and IDS detection

Details: `docs/detection.md`.

**What crosses the network.**

| Stage | Channel | Visible to a sensor? |
|-------|---------|----------------------|
| Control: trigger to server console | RCON, clear text | Yes, if the capture point lies on that path |
| Resource pack push | Minecraft protocol | Only when the stream is not encrypted and the packet is below the compression threshold (256 bytes by default) |
| Fetch and transfer of the pack | HTTP | Yes; with HTTPS only the server name and the size |
| Actionbar trigger | Minecraft protocol | Same conditions as the push |
| Exploitation | inside the client | No |

**Detection.** Seven Suricata rules cover the stages: the RCON login and the
actionbar command (1000201, 1000202), the resource pack push by its packet
structure (1000203), the HTTP fetch (1000204) and the transfer of a resource
pack, plain and with TrueType fonts (1000205, 1000206), and a burst of text
packets that name pack fonts (1000207). The two transfer rules store the pack
for offline inspection. `tools/correlate_alerts.py` raises an incident when at
least three stages are seen for one client within 300 seconds. The sensor
image runs Suricata 8.0.8, the package of Alpine 3.24.

**Limitations.**

* An online-mode server encrypts everything after the first login packet: the
  push and the trigger are invisible. A sensor then depends on the download of
  the pack.
* With HTTPS the pack content is invisible.
* Whether the exploit succeeded never shows on the network. Nothing of the
  last step crosses it, so the traces of a successful and of a failed exploit
  are identical: the capture of the run in which nothing happened contains
  every stage, and the capture of the recorded run with code execution in the
  Windows guest shows the same stages, with 144 actionbars on `F` and 54 on
  `A` (`docs/examples/qemu-rce-run.txt`). Host telemetry is required: a
  process started by the game process.
* Legitimate packs with fonts and servers that use pack fonts for icons
  resemble the indicators. Single packets are weak evidence; the correlation of
  stages is what makes the rules useful.

**Validation state.**

| Check | Result |
|-------|--------|
| Rules well formed; patterns match the simulated wire format as intended | 94 automated tests pass |
| Suricata accepts the rules and the configuration | yes with Suricata 8.0.8: 7 rules loaded, 0 failed. The same test in the sensor container (`make ids-test`) still needs the Docker host |
| Alerts on the replay of the simulated capture | alerts from all seven rules, the pack stored, one incident with four stages (`make ids-local`) |
| Alerts and incident on a real capture of the lab | yes, on the capture of the single-host lab: 317 alerts from all seven rules, the PoC pack stored, one incident with all five stages |
| Alerts and incident on the capture of the run with code execution (Windows guest) | 212 alerts from all seven rules (2; 199; 1; 1; 1; 1; 7), the pack stored, one incident with all five stages (`docs/examples/qemu-rce-run.txt`) |
| Console on another port | rules 1000201 and 1000202 first required port 25575 and stayed silent in the guest lab, whose console runs on 26575; they now recognise the console by the structure of its packets, and the synthetic capture gives the same picture as before |
| User-Agent of the real pack download | `Minecraft Java/26.3`; the rule assumed `Java/` and was corrected |
| Alert counts of rules 1000202 and 1000207 between replays | not stable: 288 to 293 and 20 to 23 alerts on three replays of the same capture. Both rules inspect the stream in stretches of about 2.5 KB; the analyzer gives the packet counts |

## 9. Mitigation and verification

Details: `docs/mitigation.md`.

| # | Measure | Against |
|---|---------|---------|
| M1 | Update: let the launcher update the libraries of 26.3, or play a current release | the vulnerable parser |
| M2 | *Server Resource Packs: Disabled* | the delivery |
| M3 | Do not accept packs of unknown servers | the delivery |
| M4 | Do not pre-trust unknown servers | the skipped prompt |
| M5 | Unofficial client patch that loads fonts without hinting (third party, not verified) | the hinting program |
| M6 | Standard user account, restriction of child processes of the game | the impact |

| Test | Client | Setting | Expected | Observed |
|------|--------|---------|----------|----------|
| T1 | vulnerable | PoC pack, trigger | code execution, Calculator, client exits | Windows guest under QEMU with KVM, recorded run: Calculator started by the game, the game exited with code 0; it fired in 2 of 3 runs. Under Wine: no code execution, the client stayed in the game (`docs/examples/qemu-rce-run.txt`) |
| T2 | patched | PoC pack, trigger | no code execution; the same network stages as T1 | |
| T3 | vulnerable | Server Resource Packs: Disabled | no download, the player is disconnected | |
| T4 | vulnerable | prompt declined | as T3 | |
| T5 | vulnerable | benign twin pack | the actionbar is rendered, blank for the fonts of the pack (their first provider is a blank space glyph); the client stays in the game | single-host lab: the twin pack was fetched and loaded and the server accepted all 144 actionbars of phase F; with a visible twin font the bar stayed blank for the fonts of the pack and showed a missing-glyph box for fonts that are not in the pack; the client stayed in the game. Not run on Windows |
| T6 | library level | FreeType 2.14.3 and 2.15.0 with the address sanitizer, the fonts of the pack | 2.14.3: access past the point buffer; 2.15.0: none | 2.14.3: read and write past the point buffer in `Move_Zp2_Point` on 144 of 144 fonts, every glyph load still returning error 0; 2.15.0: no report (`docs/examples/asan-oob-write.txt`) |

The rows without an observation need a client with the rebuilt library and
the settings of a player; they were not run. T1 shows the limit of the
single-host lab: under Wine the trace of a run without code execution
contains all the network stages, which is what section 8 states about a
successful exploit as well, and the capture from the Windows guest confirms
it.

## 10. Difficulties faced

Difficulties met while preparing the project:

* **No CVE, no advisory with an ID.** The versions and the root cause had to be
  established from primary sources: the fix commit, the Project Zero issue, the
  disclosure post and the launcher metadata. Third-party articles disagreed on
  details or were not reachable.
* **The upstream PoC no longer prepares its environment.** Mojang fixed the bug
  through the launcher metadata after the PoC was published. Its bootstrap
  script now downloads the patched library and stops at its own hash check.
  The vulnerable library has to be pinned deliberately
  (`tools/pin_vulnerable_natives.py`), and it is not documented how the
  official launcher treats such an instance; the hash check of `freetype.dll`
  is therefore part of every run.
* **The network shows only part of the chain.** Encryption in online mode and
  HTTPS hide the decisive stages, and the exploitation itself never crosses the
  wire. The lab runs in offline mode to make the stages observable, which had
  to be stated clearly to avoid overrating what the sensor sees.
* **Testing without the lab.** The development environment had no Minecraft
  client and no Suricata at first. The wire format is generated by a simulator
  and the patterns are tested against it. The replay through the real engine
  then caught two mistakes that the unit tests could not: the rule for the
  download assumed a User-Agent that the real client does not send, and the
  simulated TCP handshake carried wrong acknowledgement numbers, so the engine
  never saw established flows. The capture of the real client confirmed the
  corrected rule.
* **A new major version of the sensor.** The Alpine 3.24 package brings
  Suricata 8.0.8. Two settings of the configuration differ from 7.0: the event
  type for files is called `files` (the old name `fileinfo` is rejected) and
  the file store is an output module. The sensor image is `ncs/suricata:8.0`.
* **No Windows machine for the reproduction.** At first the build environment
  had neither a Windows host nor hardware virtualisation for a Windows VM. The Windows
  client therefore runs under Wine in the single-host lab
  (`docs/wine-lab.md`). That needed the complete set of assets of the client,
  a click on the first-run welcome of the game and a newer Java 25 runtime than
  the one of the upstream PoC (Mojang no longer offers 25.0.1). Delivery and
  trigger could be validated with the real client this way. The native stage
  did not occur under Wine, and a harness that replays the FreeType calls of
  the client on the 144 fonts of the pack measured why (`docs/wine-lab.md`,
  section 6): for the 136 faces whose point buffer comes from the low
  fragmentation heap of Wine, blocks of that size are 0x360 bytes, so the lane
  at +0x350 lies inside the block of the buffer itself; in the other eight
  faces the interpreter context was never exactly 0x350 above the buffer
  either. It was 0 of 144 faces in every replay. The reproduction of this
  step needs the real Windows heap; it was made afterwards in a Windows guest
  under QEMU, the next point.
* **A Windows guest under QEMU: emulation first, KVM later.** To get the real
  Windows heap anyway, a Windows 10 Enterprise LTSC Evaluation guest was
  installed under QEMU without hardware virtualisation (`lab/qemu/`). The
  guest installed without interaction in about 20 minutes, was controlled
  from the host and received the game files within seconds. The client itself
  did not run: under multi-threaded emulation it crashed in JIT-compiled code
  in four of four configurations, 5 to 139 seconds after the launch, and
  under single-threaded emulation its log was still empty after five
  minutes. With KVM, available later on the same host, the same guest ran the
  client: boot in 16 to 26 seconds, the client in the world with the pack
  applied after 32 to 36 seconds, and the native stage fired in 2 of 3 runs.
  Two details had to be found. Mesa inside the guest had to be told to serve
  OpenGL 4.6 through llvmpipe (`MESA_GL_VERSION_OVERRIDE=4.6`,
  `GALLIUM_DRIVER=llvmpipe`); otherwise it went through D3D12 on WARP and the
  game ended with 0x80070057. And the watcher has to keep waiting for the
  Calculator after the exit of the game, because the Calculator appears in
  the moment in which the game leaves.
* **The console on another port.** Rules 1000201 and 1000202 required the
  standard console port 25575. In the guest lab the console runs on 26575,
  and the replay of the capture from the recorded run raised no alert for
  the control stage. The rules now recognise the console by the structure of
  its packets on any port; the synthetic capture gives the same picture as
  before.
* **Counts of the stream rules.** Rules 1000202 and 1000207 inspect a stream
  without an application layer parser, in stretches of about 2.5 KB. Their
  alert counts differ slightly between replays of the same capture and are not
  packet counts; the counts of the analyzer are the reference.

Still open: the mitigation tests T2 to T4, that is the client with the
rebuilt library and the settings of a player against the exploit.

## 11. New skills acquired

Each member describes the skills of their area in their own words before
submission. Starting points:

* **Pavel:** pinning a library version through the version JSON of a launcher;
  verifying binaries by hash; Windows process creation auditing.
* **Alexander:** reading a fix commit of a C library and mapping it to CWE and
  CVSS; packaging a service safely in a container (unprivileged user, verified
  download, ports bound to one address).
* **Egor:** the structure of resource packs and TrueType fonts; static triage
  with a bytecode scanner; Source RCON protocol; safe testing with a benign twin.
* **Maksim:** TCP stream reassembly and capture file formats; the Minecraft
  protocol; writing Suricata rules with file inspection; correlating alerts to
  incidents.

## 12. Conclusion, contemplations and judgment

**Conclusion.** Joining a server and accepting its resource pack is enough to
expose a Minecraft client to attacker-controlled font bytecode, and one
out-of-bounds write in FreeType's interpreter turns that into native code
execution. The bug is a small mistake, a loop limit taken from the wrong place,
and it had a precedent in the same function sixteen years earlier. The fix
exists, Mojang delivers it through the launcher, and players are protected as
soon as their installation has the rebuilt library.

In our lab the chain was reproduced end to end with the unmodified 26.3
client: the pack is delivered and applied, the actionbar text that names the
fonts of the pack reaches the client, and every stage up to that point is on
the wire. The last step, the takeover of the process, happened in a Windows 10
guest under QEMU with KVM: in 2 of 3 runs the game started Calculator from its
own process and exited, with the trigger timing of the upstream PoC. Under
Wine the same pack did not fire in any replay; the harness of the single-host
lab measured why. The description of this step follows the upstream write-up,
and the observation of the run agrees with it.

**Contemplations.**

* *The gap between the library and the game.* The fix was committed to FreeType
  in April 2026. Minecraft 26.3 was released in September 2026 with FreeType
  2.14.3, and the first FreeType release containing the fix followed in
  October. Software that bundles a library inherits its vulnerabilities on its
  own schedule, and a font parser is a realistic target for any application
  that loads fonts from untrusted input.
* *Silent fixes.* No statement of Mojang about this fix was found in a primary
  source; the launcher metadata is the evidence. Versions 1.20.5 to 1.21.11
  still list the stock library there. Players of those versions have to rely on
  the delivery measures, and defenders cannot read the change from an advisory.
* *The limits of network detection.* The stages that prove an attack, the push
  and the trigger, are readable only in an unencrypted stream, and the success
  of the exploit is invisible on the wire by design. A sensor helps with the
  delivery stage, stores the pack for inspection and shows the sequence of
  stages; it cannot replace host telemetry.
* *Working with a public exploit.* The approval asked for understanding and
  detection rather than a weaponised exploit. The project therefore references
  the upstream pack by commit and hash instead of copying it, and builds every
  stage with a benign twin first. The pack itself was not changed: in the lab
  it was served as published, and nothing was added to it.

**Judgment.** We rate the vulnerability 7.5 (High), 8.1 without the consent
prompt. The fragility of the public exploit lowers the likelihood, not the
impact: the affected population is every player of an unpatched client, and the
exploit is tied to one build only until someone adapts it. In our guest it
fired in 2 of 3 runs, which agrees with that assessment. Updating the client
is sufficient and should be the first measure; the client setting for server
packs is the second line for those who cannot update.

## Appendix A: commands

| Purpose | Command |
|---------|---------|
| Unit tests | `make test` |
| Synthetic captures | `make sim`, then `python3 tools/analyze_pcap.py captures/sim-delivery.pcap` |
| Rules through Suricata, the package of the host | `make ids-local` (with `REPLAY=path` for another capture) |
| Rules through Suricata in the sensor container | `make ids-test` |
| Lab configuration | `make env`, edit `.env`, `make benign` or `make poc` |
| Start, state, stop | `make up`, `make ps`, `make down` |
| Capture | `tools/capture.sh start`, `tools/capture.sh stop` |
| Trigger | `make trigger` |
| Analysis | `make analyze`, `make correlate` |
| Pack inspection | `make inspect` |
| Single-host lab | `make wine-prepare`, then `make wine-run ARGS="--record demo.mp4"`; details in `docs/wine-lab.md` |
| Windows guest under QEMU | `lab/qemu/README.md`: `lab/qemu/vm.sh`, `lab/qemu/vmctl.py`, `python3 lab/qemu/host.py run --pack resourcepack/www/resource-pack.zip` |

## Appendix B: references

* Upstream PoC and write-up: <https://github.com/bikini/minecraft2shell>
* FreeType fix: <https://github.com/freetype/freetype/commit/1803559c4ee407d0bcbf2a67dbe96690cee869d2>
* Disclosure: <https://www.openwall.com/lists/oss-security/2026/06/06/1>
* Project Zero issue: <https://project-zero.issues.chromium.org/issues/505355061>
* Mojang version metadata: <https://piston-meta.mojang.com/mc/game/version_manifest_v2.json>
* CWE-787, CWE-805, CWE-122: <https://cwe.mitre.org/>
* CVSS 3.1: <https://www.first.org/cvss/v3.1/specs-document>
* Minecraft protocol and server settings: <https://minecraft.wiki/w/Java_Edition_protocol/Packets>, <https://minecraft.wiki/w/Server_properties> (CC BY-SA 3.0)
* Suricata documentation: <https://docs.suricata.io/>
