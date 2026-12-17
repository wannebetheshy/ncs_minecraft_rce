# Detection: what a network sensor sees of the attack chain

This note explains the rule set in `suricata/rules/ncs-minecraft.rules`, what it can and
cannot see, how the alerts are correlated into incidents, and how both were validated.

## 1. The chain on the wire

| Stage | Who talks to whom | Channel | Readable for a sensor? | Rule |
|-------|-------------------|---------|------------------------|------|
| 0. Control | trigger -> server console | RCON, TCP 25575, password in clear | Yes | 1000201, 1000202 |
| 1. Join | client -> server | Minecraft protocol, TCP 25565 | Only in offline mode | - (context) |
| 2. Resource pack push | server -> client | Minecraft protocol, configuration state | Only in offline mode | 1000203 |
| 3. Fetch and transfer | client -> pack host | HTTP | Yes; with HTTPS only the server name and sizes | 1000204, 1000205, 1000206 |
| 4. Trigger | server -> client | Minecraft protocol, play state | Only in offline mode | 1000207 |
| 5. Exploitation | inside the client process | - | Not on the wire | host telemetry |

Two properties of the Minecraft stream decide whether stages 2 and 4 are readable:

* **Encryption.** A server in online mode asks for encryption after the first login packet and
  everything after that is AES-CFB8 ciphertext. The lab runs in offline mode so that the stream
  stays readable, but a public server is in online mode. `captures/sim-online-mode.pcap`
  (`make sim`) shows the effect: `tools/analyze_pcap.py` reports all bytes after the login
  start as unreadable.
* **Compression.** With the default `network-compression-threshold` of 256 a packet smaller than
  256 bytes travels uncompressed. The resource pack push and the actionbar packets are far below
  that threshold. A capture of the real 26.3 client confirms both: the analyzer shows the
  threshold, the push packet and every actionbar packet.

## 2. The rules

Every rule carries `metadata:chain_stage <stage>, client_role <src|dest>;`. The correlation
script reads these two values to group alerts by Minecraft client.

| SID | Stage | Match | Why it matters, and what it misses |
|-----|-------|-------|------------------------------------|
| 1000201 | 0 | RCON login packet by its structure, on any port: type field 3 at offset 8 and two zero bytes at the end of the packet | The console password crosses the network in clear. Visible only when the capture point lies between the trigger and the server |
| 1000202 | 0 | RCON command `title ... actionbar {... "font": ...}` that names a font outside the `minecraft` namespace, on any port | The server operator making the client render a pack font. Same visibility limit as above |
| 1000203 | 2 | Add Resource Pack packet by its structure: packet id, 16-byte UUID, URL, optional 40-digit SHA-1, two flag bytes | Works for every packet below the compression threshold in a clear-text stream; blind in online mode. Packet ids: 0x09 (configuration) and 0x52 (play) for 26.1-26.3, 0x07 in older releases |
| 1000204 | 3 | HTTP `GET` of a URI ending in `.zip` with a User-Agent starting with `Minecraft Java/` | The fetch by the game. The User-Agent is the one the real 26.3 client sends (`Minecraft Java/26.3`) |
| 1000205 | 3 | HTTP response body that starts with the ZIP magic and contains `pack.mcmeta` | Any Minecraft resource pack delivered over plain HTTP; the file is stored |
| 1000206 | 3 | As 1000205, plus `/font/` and `.ttf` in the body | A pack that ships TrueType fonts: the vehicle of the exploit. The file is stored |
| 1000207 | 4 | Server text whose NBT names a font outside the `minecraft` namespace | The trigger of the exploit: the PoC sends 144 actionbars per phase. Blind in online mode |

Known weaknesses:

* Rules 1000205 and 1000206 also fire for legitimate packs with fonts. Many public servers ship
  their own pack, some with TrueType fonts. They are indicators, not proof.
* Rule 1000207 fires for any server that sends text in a pack font. Servers use pack fonts for
  icons, so a busy scoreboard or chat can look similar. A stream without an application layer
  parser is inspected in stretches of about 2.5 KB, so the rule fires once per stretch that
  contains such text, not once per packet: the burst shows as several alerts, and the
  correlation with a pack download is what makes it useful.
* The counts of rules 1000202 and 1000207 are not packet counts. Both inspect a stream without
  an application layer parser, and where the stretches fall differs slightly between replays:
  on three replays of the same real capture rule 1000202 raised 288 to 293 alerts for 288
  console commands and rule 1000207 raised 20 to 23 for 288 actionbar packets. The packet
  counts come from `tools/analyze_pcap.py`.
* An attacker who serves the pack over HTTPS defeats rules 1000204 to 1000206. Only the TLS
  server name and the byte count remain (`tools/analyze_pcap.py` prints the server name).
* An online-mode server defeats rules 1000203 and 1000207 as well.
* Rule 1000201 goes by a simple structure, a type field with the value 3 at offset 8 and two
  zero bytes at the end of the packet. Without a port it can match other binary traffic that
  carries the same bytes, so the correlation with the other stages is what makes its alert
  count. Until their revision 2 the two console rules required port 25575 and stayed silent
  in the lab with the Windows guest, whose console runs on 26575.

## 3. Correlation

One packet rarely proves an attack. `tools/correlate_alerts.py` reads `eve.json`, assigns every
alert to the Minecraft client it concerns (`client_role` says whether that is the source or the
destination) and looks for distinct stages within a time window (300 s by default). Three or
more stages make an incident:

```
python3 tools/correlate_alerts.py suricata/log/eve.json
INCIDENT client 192.168.56.20: stages pack_push -> pack_fetch -> pack_transfer -> actionbar_font
```

The RCON stage is reported separately for the operator host: it is management traffic between
the attacker and their own server, not something the victim receives. That needs distinct
addresses. In the single-host lab ([wine-lab.md](wine-lab.md)) the operator, the server, the
pack host and the client all have `127.0.0.1`, and the RCON stage becomes part of the incident
of the client.

## 4. Beyond the network sensor

* **Stored files.** Rules 1000205 and 1000206 store the pack in
  `suricata/log/filestore/<xx>/<sha256>`. `tools/inspect_pack.py` inspects such a file offline.
* **Static triage of a pack.** The TrueType font program of every PoC font starts with an `IDEF`
  that redefines SHZ (opcode 0x36), an instruction the specification already defines.
  `tools/inspect_pack.py` flags this pattern. Measured on the development machine: 144 of 144
  fonts of the PoC pack are flagged, 0 of 32 fonts with a font program among the 44 installed
  system fonts. The check is a heuristic for triage: a clean result means none of the scanned
  indicators fired, not that the pack is safe.
* **Host telemetry for stage 5.** The exploit ends with the game process starting a child
  process and exiting. On Windows this shows up as a process creation event: a child of
  `javaw.exe` such as `calc.exe` (Sysmon event 1 or Security event 4688 with process tracking
  enabled), followed by the termination of the game. A game should never start calculator or a
  shell; an EDR rule on "child process of the Minecraft Java process" covers this stage. It
  was observed in the Windows guest: the watcher there logged `calc` with the `javaw.exe` of
  the game as its parent, and the game exited right after
  (`docs/examples/qemu-rce-run.txt`).

## 5. Validation

| Check | Result |
|-------|--------|
| Structure of the rules (syntax fields, unique SIDs 1000000-1999999, metadata) | unit tests, `make test` (94 tests) |
| Meaning of the patterns against the simulated wire format (`tests/test_rules.py`) | unit tests, `make test` |
| Suricata accepts the configuration and the rules (`suricata -T`) | yes with Suricata 8.0.8: 7 rules loaded, 0 failed |
| Replay of the synthetic capture through the engine | alerts from all seven rules, the pack stored, one incident for the client with four stages (`make ids-local`; `docs/examples/suricata-replay.txt`) |
| Real capture of the 26.3 client, run in the Wine lab | 317 alerts: 1000201: 2, 1000202: 288, 1000203: 1, 1000204: 1, 1000205: 1, 1000206: 1, 1000207: 23; the PoC pack stored and flagged by the inspector (`SUSPECT`, 144 of 144 fonts); one incident with all five stages (`docs/examples/lab-capture-analysis.txt`, `docs/examples/lab-capture-suricata.txt`) |
| Same replay in the sensor container (`make ids-test`) | prepared; to be run on the Docker host |
| Real capture of the 26.3 client in the Windows guest under QEMU with KVM, in the run in which the exploit fired | 212 alerts: 1000201: 2, 1000202: 199, 1000203: 1, 1000204: 1, 1000205: 1, 1000206: 1, 1000207: 7; the PoC pack stored; one incident with all five stages. The same stages as in a run without code execution (`docs/examples/qemu-rce-run.txt`) |
| Console on another port | the console rules of revision 1 required port 25575 and raised no alert for the control stage on the capture from the guest lab (console on 26575); revision 2 matches on any port, and the synthetic capture gives the same picture as before |

The first replay through the real engine caught two mistakes that the unit tests could not:
the simulated TCP handshake carried wrong acknowledgement numbers, so Suricata never treated
the flows as established, and the User-Agent rule assumed a value that the real client does
not send. The capture from the Windows guest caught a third: the console rules were tied to
the standard port. Running the rules against the engine and against real traffic is part of
the test, not an optional step.

The rules and the configuration were validated with Suricata 8.0.8, the version of the Alpine
3.24 package used by the sensor image.

Packet identifiers follow the tables for protocol 777 (Minecraft 26.3) of
[minecraft.wiki](https://minecraft.wiki/w/Java_Edition_protocol/Packets) (CC BY-SA 3.0).
