# Client VM: a vulnerable Minecraft 26.3 and a patched reference

This note prepares the Windows VM of the lab. It was written from the launcher
metadata, the version JSON documentation and the upstream PoC. The steps that
depend on how the official launcher treats a custom version are marked
**to confirm**: check them the first time with the hash commands below.

## 1. Which build is vulnerable

| Component | Vulnerable | Fixed |
|-----------|------------|-------|
| FreeType | 2.14.3 (and earlier releases without the fix) | 2.15.0, the first release that contains commit `1803559c` |
| LWJGL `lwjgl-freetype` | stock `3.4.3`, whose Windows natives bundle FreeType 2.14.3 | `3.4.3-mojang-2.15.0`, Mojang's rebuilt library |
| Minecraft Java Edition | 26.3 with the stock `lwjgl-freetype:3.4.3` | 26.3 with the launcher metadata that now points to `3.4.3-mojang-2.15.0` |

The fix reached players through the launcher metadata: the version JSON of 26.3
lists `org.lwjgl:lwjgl-freetype:3.4.3-mojang-2.15.0` since then. A fresh install of
26.3 is therefore patched, and so is any installation that let the launcher
update its libraries. The vulnerable build is the stock library, which is still
published on Maven Central.

The upstream `bootstrap.py` follows the live metadata and now aborts with
"FreeType DLL differs from the tested Minecraft 26.3 build", because it
downloads the patched natives and then compares them with the hash of the
vulnerable `freetype.dll`. The vulnerable library has to be pinned on purpose.

## 2. The VM

* Windows 10 or 11, 64-bit, 2 vCPU, 8 GB RAM, 60 GB disk.
* One **host-only** adapter, so the VM can only reach the Docker host
  (`HOST_IP` in `.env`, for example `192.168.56.1` on a VirtualBox host-only
  network). No bridged adapter.
* The client needs OpenGL 3.2. Enable 3D acceleration and 128 MB of video
  memory. If the game reports a graphics driver error in the VM, try VMware
  Workstation or a spare Windows machine instead.
* Internet access is needed once, to let the launcher download the game and the
  stock natives from Maven Central. Detach that adapter before the
  reproduction: the lab must not be able to reach the Internet.
* On a Linux host, `lab/qemu/` creates a Windows 10 guest under QEMU without
  interaction and controls it from the host. With KVM the native stage of the
  PoC fired there in 2 of 3 runs; in pure emulation the client does not run
  (`lab/qemu/README.md`).

## 3. Software in the VM

1. 64-bit Python 3 from python.org ("Add python.exe to PATH"), needed by
   `tools/pin_vulnerable_natives.py`.
2. The official Minecraft Launcher. Sign in with a Microsoft account; the
   launcher requires it, the offline-mode lab server does not.
3. Copy `tools/pin_vulnerable_natives.py` into the VM.

## 4. Patched reference: the stock installation

In the launcher: **Installations > New installation**, version **26.3**, Play.
The launcher downloads the client, the Java 25 runtime and the libraries,
including `lwjgl-freetype-3.4.3-mojang-2.15.0-natives-windows.jar`. This
installation is the patched client of the mitigation tests.

## 5. Vulnerable instance

```
python pin_vulnerable_natives.py
```

The script copies the official `%APPDATA%\.minecraft\versions\26.3\26.3.json`
into `%APPDATA%\.minecraft\versions\26.3-vulnerable\26.3-vulnerable.json` and
replaces the four `lwjgl-freetype` entries with the stock LWJGL 3.4.3 artifacts:

| Artifact on Maven Central | SHA-1 | Size |
|---------------------------|-------|------|
| `lwjgl-freetype-3.4.3.jar` | `d2b12961d44f92860fb1ab501f9c69b7a2975236` | 468438 |
| `lwjgl-freetype-3.4.3-natives-windows.jar` | `0c01f319d5eeebaa143feb143cc746687c88075a` | 1152710 |
| `lwjgl-freetype-3.4.3-natives-windows-arm64.jar` | `c611e83aea59f960d621c79c78de06745bc95a9e` | 1010096 |
| `lwjgl-freetype-3.4.3-natives-windows-x86.jar` | `adc2db6b6f03612f908604ea6abd97220e23a2bc` | 964093 |

Then in the launcher: **Installations > New installation**, version
**26.3-vulnerable**, Play. The launcher downloads the stock natives from
`repo1.maven.org`.

**To confirm:** that the launcher installs a version whose JSON differs from
the official one, and where it extracts the natives. The hash check in the next
step answers both.

## 6. Verify which build is running

```
powershell -c "Get-ChildItem \"$env:APPDATA\.minecraft\versions\26.3-vulnerable\" -Recurse -Filter freetype.dll | Get-FileHash -Algorithm SHA256"
```

| SHA-256 of `freetype.dll` | Meaning |
|---------------------------|---------|
| `fcac5b5a9a8977f1bc76eccea5e71f6c57250ca5ab8605f06906377e91b6e6b7` | vulnerable: stock LWJGL 3.4.3 with FreeType 2.14.3, the build the upstream PoC was made for |
| anything else | patched (`-mojang-2.15.0`) or an unknown build |

`python pin_vulnerable_natives.py --verify <path to freetype.dll>` prints the same
verdict. Run the command for the stock `26.3` installation too: its hash must
differ from the vulnerable one, otherwise both instances are in the same state
and the mitigation test would prove nothing.

## 7. If the launcher does not install the custom version

**To confirm.** The wiki documents the format of the version JSON but not how
the launcher treats a custom one. Fallback, if the instance does not start or
ends up with the patched DLL:

1. Download `lwjgl-freetype-3.4.3-natives-windows.jar` from Maven Central and
   check its SHA-1 against the table above.
2. Extract `windows/x64/org/lwjgl/freetype/freetype.dll` (SHA-256 as in the
   table in section 6).
3. Put it into the natives directory that the launcher created for the
   instance, replacing the patched file, and start the client without letting
   the launcher extract its natives again (for example by starting the last
   played version from the launcher with the network disconnected, or with the
   command line the launcher shows under *Edit installation > More options*).

## 8. Client settings for the tests

* **Options > Online Options > Server Resource Packs.** Leave it at **Prompt**:
  the consent dialog of the pack is part of the scenario and of the demo. With
  **Disabled** the pack is not downloaded (mitigation test T3).
* **Multiplayer > Direct Connect:** `HOST_IP:25565` with the `HOST_IP` of `.env`.
* Optional for host evidence: enable process creation auditing
  (`wevtutil set-security-policy /subprocessauditing enable` or Sysmon) before
  the PoC run, so that the start of `calc.exe` is logged.
