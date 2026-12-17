# Harness: where the Wine heap puts the FreeType interpreter context

`ftprobe.c` replays the FreeType calls that the Minecraft 26.3 client makes for a TrueType font
provider, on the 144 fonts of the minecraft2shell pack, and records where the process heap puts
the two objects whose adjacency the exploit needs. It answers one question for the Wine lab: can
the native stage of the PoC fire under Wine 11, and if not, why not.

## What is replayed

The calls were read from `com.mojang.blaze3d.font.TrueTypeGlyphProvider` and
`NativeImage.copyFromFont` of the 26.3 client jar:

* one library for all faces; per face `FT_New_Memory_Face`, `FT_Set_Pixel_Sizes(face, 1, 1)`,
  `FT_Set_Transform(face, NULL, {0, 0})` and a pass over the character map;
* every glyph load is `FT_Load_Glyph(face, index, 0x400008)`, which keeps hinting on, so the
  font's bytecode runs; a displayed glyph is loaded twice (glyph info, then bitmap upload);
* at the pack reload each face loads the characters that the `space` provider before it does not
  carry (the PoC font has one, `@`); the trigger loads `F` on faces 000-143 and, after a quiet
  period, `A` on faces 000-143.

The library is the stock `freetype.dll` of lwjgl-freetype 3.4.3. It is created with a memory
manager that calls `HeapAlloc`/`HeapReAlloc`/`HeapFree` on the process heap exactly as the static
C runtime inside that DLL does, so every allocation of FreeType is logged without changing the
heap behaviour. A second run with plain `FT_Init_FreeType` finds the contexts by scanning memory:
it gives the same block sizes and totals and the same glyph results for all 288 loads; the delta of
five of the 144 faces differs.

The exploit needs the interpreter context (`TT_ExecContextRec`, 832 bytes, allocated by
`TT_New_Context` when a face loads its first hinted glyph) to start at `P + 0x350`, where `P` is
the 104-point buffer (832 bytes) that `FT_GlyphLoader_CheckPoints` grows for the F glyph. Only
then does the out-of-bounds SHZ sweep reach the `error` field of the context that is executing.

## Running it

    python3 lab/wine/harness/analyze.py --fonts DIR [--root DIR] [--natives DIR] [--timing]

`DIR` holds `deferred-000.ttf` .. `deferred-143.ttf` (unpacked from the PoC pack); `--natives`
is the directory with the `freetype.dll` that `lab/wine/prepare.py` verified. The script downloads
the FreeType 2.14.3 sources for the headers (checksum pinned), builds `ftprobe.exe` and the
`calc.exe` stand-in with mingw-w64, creates its own Wine prefix and X display, runs the replays
and prints one table. `ftprobe.exe` reports every `calc.exe` that it starts. `analyze.py` exits
with 0 when every replay ran and none started the calculator, and with 1 otherwise.

## Measurements (Wine 11.0)

Block size for an 832-byte allocation on the process heap (`--stride`):

| Live blocks of that size | Block | Gap to the next block |
|--------------------------|-------|-----------------------|
| 1st to 16th | 0x350 | 0x350 |
| 17th, the switch to the LFH | 0x370 | 0x370 |
| from the 18th on (LFH) | 0x360 | 0x360 |

Replay on the 144 faces, placement of the context relative to the point buffer (one run per row;
the last three columns move by a few faces from run to run, the second one did not):

| Replay | Context at `P + 0x350` | Context below `P` | Context at `P - 0x360` | Point buffer from LFH |
|--------|-----------------------|------------------|------------------------|-----------------------|
| plain | 0 of 144 | 143 | 131 | 136 of 144 |
| default allocator (`FT_Init_FreeType`) | 0 of 144 | 144 | 131 | 136 of 144 |
| 200,000 allocations freed before the replay | 0 of 144 | 144 | 131 | 136 of 144 |
| 4 threads allocating and freeing concurrently | 0 of 144 | 133 | 130 | 134 of 144 |
| 16 such threads | 0 of 144 | 144 | 139 | 144 of 144 |
| faces created by 8 threads | 0 of 144 | 143 | 131 | 136 of 144 |
| delays of the upstream sender (0.65 s / 15 s / 1.2 s), 4 threads | 0 of 144 | 136 of 139 found | 129 | 134 of 144 |

No replay started `calc.exe`, none crashed, every glyph load returned 0, and after each replay
the 4781 blocks that FreeType still held had intact headers. The F glyph does run its bytecode:
it grows the persistent storage to 65,536 bytes in place, as the upstream writeup describes. When
the sweep misses the executing context, the appended inverse SHZ undoes its writes.

## Why

Both objects come from the first hinted glyph load of a face: the context first, then the point
buffer, with five other allocations of the face in between. What follows is from
`dlls/ntdll/heap.c` of Wine 11:

* **Size classes.** Low fragmentation heap blocks between 0x200 and 0x3ff bytes are rounded to
  multiples of 0x20 (`BIN_SIZE_STEP_2`), so a block for 832 bytes is 0x360 bytes, not 0x350.
  For a point buffer that comes from the LFH, the lane at `P + 0x350` lies inside the tail of
  the block of `P` itself and cannot be the `error` field of a context.
* **When the LFH is used.** A size class below 0x400 switches to the LFH once more than 16 of
  its blocks have been taken without being given back (`bin_try_enable`), and never switches
  back; the LFH serves the 18th live block of the size onwards. The pack keeps two such blocks
  per face, so the switch happens while the 9th face loads; any other user of that size class
  in the process only makes it earlier. Before the switch the backend packs blocks of all sizes
  in allocation order, which puts the context 0x1cb90 bytes below the point buffer, with the
  other arrays of the face in between.
* **Order inside a group.** `group_find_free_block` takes the lowest free slot of the thread's
  group. In the replays without delays a block taken later never lands below the one taken just
  before, so the context sits at `P - 0x360` in most faces, and the sweep, which writes upwards
  from `P`, does not reach it. With the delays of the sender between the loads, the context of
  a face can also end up above its point buffer; that happened in a few faces of that replay.

## Conclusion

Under Wine 11 the native stage of the PoC did not fire in any replay: in seven configurations
the interpreter context never started at `P + 0x350`, in none of the 144 faces. For the faces
whose point buffer comes from the LFH (136 of 144, from the 9th face on) the block size rules
that placement out. For the first eight faces, which the backend places, it is a measurement
rather than a proof: there the context lies far below the point buffer or, in a few faces of
the replay with delays, above it, but never exactly 0x350 above it.

Showing Calculator needs a Windows host. A variant of the exploit for Wine's allocator would be
a different exploit and is outside the scope of the course task.
