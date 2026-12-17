# Mitigation and how to verify it

## 1. The fix

The root cause is fixed in FreeType by commit
[`1803559c`](https://github.com/freetype/freetype/commit/1803559c4ee407d0bcbf2a67dbe96690cee869d2),
"(Ins_SHZ): Fix the range limit", first released in FreeType 2.15.0. There is
no 2.14.x maintenance release with the fix.

Mojang shipped it to players through the launcher metadata: version 26.3 now
resolves `lwjgl-freetype` to `3.4.3-mojang-2.15.0`, a rebuilt library with the
patched FreeType. Players are protected when

* they start the game through the official launcher and
* the launcher was allowed to update its libraries since that change.

The metadata of 26.1, 26.2 and 26.4 points to rebuilt libraries as well
(`3.4.1-mojang-2.15.0.3` and `3.4.3-mojang-2.15.0`). Older versions that
already use FreeType through `lwjgl-freetype` (1.20.5 to 1.21.11) still list
the stock `lwjgl-freetype:3.3.3` in their metadata, as read on 2026-12-16.
Whether the PoC works on those versions was not tested here.

The fix itself was verified at the library level, without a Windows machine:
with an instrumented build of FreeType on Linux (`lab/linux-asan/`), the 144
fonts of the PoC pack make 2.14.3 read and write past the point buffer in
every load of the trigger glyph, and 2.15.0 reports nothing
(`examples/asan-oob-write.txt`). That is test T6 below. T2, the client with
the rebuilt library, is still open.

## 2. What a player can do

| # | Measure | Effect | Limit |
|---|---------|--------|-------|
| M1 | Update: let the official launcher update the libraries of 26.3, or play a current release | The vulnerable parser is replaced | Only for versions whose metadata Mojang updated |
| M2 | Options > Online Options > **Server Resource Packs: Disabled** | The game does not download a server pack | A server can only ship its pack with the player's consent. Since 1.20.3 a server that requires its pack no longer overrides this setting; the expected outcome is then a disconnect (test T3, to confirm in the lab) |
| M3 | Do not accept resource packs of unknown servers | The malicious font never reaches the client | Relies on attention: the prompt looks like any other pack prompt |
| M4 | Do not pre-trust unknown servers in the server list | The consent prompt is not skipped | The upstream PoC uses a pre-trusted server entry to avoid the prompt |
| M5 | Unofficial client patch ([`sunrisemc-tw/minecraft2shell-fix`](https://github.com/sunrisemc-tw/minecraft2shell-fix)): loads fonts with `FT_LOAD_NO_HINTING` | The hinting program that carries the exploit does not run | Third-party code injected into the game; changes glyph rendering; not verified by this project |
| M6 | Run the game as a standard user and restrict child processes of the game process (AppLocker, WDAC or an EDR rule) | Limits what an exploit can do after code execution | Does not prevent the exploit |

M2 and M3 address the delivery, M1 and M5 the vulnerable code itself.

## 3. What server operators and defenders can do

* Server operators: none of the measures on the server side protects clients;
  the attack needs only a server address. A server must not push packs that it
  did not check, and it should not require a pack unless it is needed.
* Network detection: `suricata/rules/ncs-minecraft.rules` with
  `tools/correlate_alerts.py` (see `detection.md`). It works for clear-text
  streams and plain HTTP downloads and is blind against online-mode servers and
  HTTPS, so it is an addition to host telemetry, not a replacement.
* Host telemetry: a process started by the game process (`javaw.exe` starting
  `calc.exe`, `cmd.exe`, PowerShell) is the most direct sign of success.

## 4. Verification matrix

Each test uses the same lab. "Network" is what `tools/analyze_pcap.py` reports.

| Test | Client | Setting | Expected result | Expected network evidence | Observed |
|------|--------|---------|-----------------|---------------------------|----------|
| T1 | vulnerable 26.3 | PoC pack, trigger | Code execution: Calculator opens, the client exits | stages 0-4, pack SHA-1 `f2e28593...` | Windows 10 guest under QEMU with KVM (`lab/qemu/`), recorded run: Calculator started by the game, the client exited with code 0; it fired in 2 of 3 runs. Stages 0-4 as expected, the actionbars of phase A ending after the font `ctf:deferred-053` (`examples/qemu-rce-run.txt`). Under Wine: no code execution, the client stayed in the game; stages 0-4 as expected |
| T2 | patched 26.3 | PoC pack, trigger | No code execution; the client stays in the game | the same stages 0-4: the network cannot tell success from failure | |
| T3 | vulnerable 26.3 | Server Resource Packs: Disabled, `require-resource-pack=true` | No download; the player is disconnected | push without a following HTTP request; no actionbars | |
| T4 | vulnerable 26.3 | prompt declined | as T3 | as T3 | |
| T5 | vulnerable 26.3 | benign twin pack | The actionbar is rendered, blank for the fonts of the pack: their first provider is a blank space glyph. The client stays in the game | stages 0-4 with the SHA-1 of the twin pack | single-host lab under Wine: the twin pack was fetched and loaded and the server accepted all 144 actionbars of phase F; with a visible twin font the bar stayed blank for the fonts of the pack and showed a missing-glyph box for other fonts; the client stayed in the game. Not run in the Windows guest |
| T6 | library level, Linux | FreeType 2.14.3 and 2.15.0 built with the address sanitizer; the fonts of the pack, loaded with the calls of the client (`lab/linux-asan/`) | 2.14.3: access past the point buffer; 2.15.0: none | not on the wire | 2.14.3: a read and a write past the point buffer in `Move_Zp2_Point` on 144 of 144 fonts, 27 points beyond the buffer, while every glyph load returns error 0; 2.15.0: no report (`examples/asan-oob-write.txt`) |

The observations come from two forms of the lab: the single-host lab
([wine-lab.md](wine-lab.md)), where the client runs under Wine and the native
stage of the exploit did not occur, and the Windows guest under QEMU with KVM
(`lab/qemu/README.md`), where T1 was observed. T2 to T4 are open; see
[reproduction-runbook.md](reproduction-runbook.md), phase D.

For T2 compare the two `freetype.dll` hashes first (`client-vm-setup.md`,
section 6): the test is meaningful only if the patched client really runs the
other build.

## 5. Why the network trace of T1 and T2 looks the same

The exploit is carried out inside the client: the font is parsed and the
hinting program runs after the pack has been downloaded. Nothing of that
crosses the network. A sensor can show that a pack was delivered and that the
server made the client use its fonts; whether the exploit succeeded is visible
only on the host. That is the central limitation of network detection for this
attack and the reason to combine it with process telemetry. The capture of the
run of T1 in the Windows guest confirms it: it shows the same stages as the
runs without code execution, the actionbars of phase A ending after the font
`ctf:deferred-053` (`examples/qemu-rce-run.txt`).
