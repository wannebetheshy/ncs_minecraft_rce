# Lab topology

The whole scenario runs on one physical host inside an isolated lab network. No public
server is involved and nothing is reachable from the Internet.

## Components

| # | Component | Runs where | Role in the scenario |
|---|-----------|------------|----------------------|
| 1 | Minecraft server (vanilla 26.3) | container `minecraft` | The malicious server: pushes the crafted resource pack and sends the actionbar text |
| 2 | Resource pack host | container `resourcepack` (nginx) | Serves `resource-pack.zip` over plain HTTP so that the download can be observed |
| 3 | IDS sensor | container `suricata` (host network), image `ncs/suricata:8.0`: Suricata 8.0 from the Alpine 3.24 repository | Captures the lab interface, applies the local rule set, stores extracted files |
| 4 | Trigger | `tools/trigger.py` on the Docker host | Plays the server operator: sends the fixed actionbar sequence over RCON |
| 5 | Vulnerable Minecraft Java client | Windows VM (host-only network) | Receives the pack, renders the text and parses the fonts; this is the vulnerable component |

## Diagram

```mermaid
flowchart LR
    subgraph VM["Windows VM (isolated, host-only network)"]
        C["Minecraft Java client 26.3<br/>stock lwjgl-freetype 3.4.3<br/>FreeType 2.14.3"]
    end

    subgraph HOST["Docker host"]
        T["tools/trigger.py<br/>RCON client"]
        subgraph BR["Compose network"]
            S["minecraft<br/>vanilla server 26.3<br/>:25565 / RCON :25575"]
            P["resourcepack<br/>nginx<br/>:80"]
        end
        I["suricata<br/>sniffs IDS_IFACE"]
    end

    T -- "0. RCON: title ... actionbar" --> S
    C -- "1. join server<br/>Minecraft protocol, TCP 25565" --> S
    S -- "2. resource pack push<br/>URL + SHA-1 + required flag" --> C
    C -- "3. HTTP GET /resource-pack.zip" --> P
    P -- "3. ZIP: 144 font definitions + 144 TTF" --> C
    S -- "4. actionbar packets<br/>font ctf:deferred-000..143" --> C
    C -. "5. glyph hinting, out-of-bounds write<br/>calc.exe (not on the wire)" .-> C
    I -.- C
```

## Traffic of the attack chain

| Stage | Direction | Channel | Encrypted? | What an IDS can see |
|-------|-----------|---------|------------|---------------------|
| 0. Operator control | trigger -> server :25575 | RCON over TCP, password in clear | No | Server management traffic between the operator and their own server. The victim never sees it |
| 1. Join the server | client -> server :25565 | Minecraft Java protocol | Offline mode: no. Online mode: AES after the first login packet | Handshake and login start. Everything after that is readable only in offline mode |
| 2. Resource pack push | server -> client | Minecraft protocol, configuration phase | Same as stage 1 | One packet with the pack UUID, URL, SHA-1 hash and the required flag |
| 3. Pack download | client -> pack host | HTTP | No in this lab; an attacker can use HTTPS | The whole request and response: file names inside the ZIP, font definitions, TTF files |
| 4. Trigger | server -> client | Minecraft protocol, play phase | Same as stage 1 | A burst of actionbar packets whose text names one of the pack's fonts |
| 5. Exploitation | inside the client process | - | - | Nothing. Only host telemetry shows it: a new `calc.exe` process and the client exiting |

Stages 2, 3 and 4 are the ones a network sensor can work with. Stage 5 is invisible on
the wire by design, which is the main limitation analysed in [detection.md](detection.md).

## Sensor placement

The `suricata` container uses `network_mode: host` and captures on `IDS_IFACE`. Two capture
points exist and both carry the same payload:

| Capture point | View | Addresses seen | Default |
|---------------|------|----------------|---------|
| Host-only adapter (for example `vboxnet0`) | Before Docker NAT | VM IP <-> `HOST_IP`:`MC_PORT` and `HOST_IP`:`PACK_HTTP_PORT` | yes |
| Docker bridge of the compose network | After Docker NAT | VM IP <-> container IP :25565 and :80 | no |

The default is the host-only adapter because it is stable across compose runs and shows the
ports the client really connects to. Find its name with `ip -br addr`.

## Isolation rules

* The VM gets a host-only adapter only (no NAT, no bridged adapter), so it cannot reach the Internet during the test.
* Container ports are published on `HOST_IP` only, not on `0.0.0.0`.
* RCON is published on `HOST_IP` as well and protected by a generated password.
* No port forwarding is configured on any router.
* The PoC pack is served only to the VM client. It is never used against a server or player outside the lab.

## Second form: one host without Windows

Where no Windows machine is available, the same Windows client build runs under
Wine on the Linux host itself ([wine-lab.md](wine-lab.md)). Docker is not used.
`lab/wine/run.py` starts the server, the pack host and the client and sends the
trigger itself.

| # | Component | Runs where | Role in the scenario |
|---|-----------|------------|----------------------|
| 1 | Minecraft server (vanilla 26.3) | Linux Java on the host | The malicious server, as above |
| 2 | Resource pack host | the HTTP server inside `lab/wine/run.py` | Serves `resource-pack.zip` on `127.0.0.1:8766` |
| 3 | Trigger | `tools/trigger.py`, called by `lab/wine/run.py` | The fixed actionbar sequence over RCON |
| 4 | Vulnerable Minecraft Java client | Wine on an Xvfb display, OpenGL in software | The vulnerable component, with the stock `lwjgl-freetype:3.4.3` |
| 5 | IDS sensor | the Suricata package of the host, replaying a capture of `lo` | Same rules and configuration as the container |

```mermaid
flowchart LR
    subgraph HOST["Linux host (everything on 127.0.0.1)"]
        T["tools/trigger.py<br/>called by lab/wine/run.py"]
        S["minecraft<br/>vanilla server 26.3<br/>:25565 / RCON :25575"]
        P["pack host<br/>:8766"]
        C["Windows client 26.3<br/>under Wine<br/>stock lwjgl-freetype 3.4.3"]
    end

    T -- "0. RCON: title ... actionbar" --> S
    C -- "1. join server" --> S
    S -- "2. resource pack push" --> C
    C -- "3. HTTP GET /resource-pack.zip" --> P
    S -- "4. actionbar packets" --> C
```

The traffic is the one in the table above, produced by the real client and the
real server. Two things differ from the VM lab:

* All roles share the address `127.0.0.1`. The capture is taken on the loopback
  interface, and the correlation cannot report the RCON stage separately for an
  operator host.
* Wine is not Windows. Delivery and trigger ran as expected on the wire; the
  native stage of the PoC did not occur there: in every replay of the harness
  the interpreter context never sat 0x350 above the point buffer, where the
  sweep needs it ([wine-lab.md](wine-lab.md), section 6). With the real Windows
  heap of the guest in the third form below it did, in 2 of 3 runs.

Isolation in this form: the server, the pack host and RCON bind to
`127.0.0.1` only; `lab/wine/prepare.py` needs the Internet once to download the
files of the client, the run itself does not. If the host has a network
connection, cut it for the run or run the lab in a sandbox without outbound
access, so that the client cannot reach anything outside the lab.

## Third form: a Windows guest under QEMU

Where no Windows machine is available but the Linux host has KVM, the stock
Windows client 26.3 with the stock `lwjgl-freetype:3.4.3` runs in a Windows 10
guest under QEMU on the same host (`lab/qemu/README.md`). `lab/qemu/host.py`
starts the server, the pack host, the capture and the recording, drives the
client in the guest and sends the trigger. The guest reaches the host as
`10.0.2.2` over the user-mode network of QEMU, which has no inbound port
forwards. In this form the native stage of the PoC was reproduced: the game
started Calculator from its own process and exited, in 2 of 3 runs.
