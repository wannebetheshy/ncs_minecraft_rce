# The out-of-bounds access of Ins_SHZ, natively on Linux

`asan.py` builds FreeType 2.14.3 and 2.15.0 with the address sanitizer, and `oobprobe.c`
replays the FreeType calls that the Minecraft 26.3 client makes for the TrueType font
providers of a resource pack, on the 144 fonts of the minecraft2shell pack. The sanitizer
reports what the font bytecode does to the memory of the process. This shows the memory
error itself: nothing is executed, there is no payload.

## What is replayed

The calls are the ones of `com.mojang.blaze3d.font.TrueTypeGlyphProvider` and
`NativeImage.copyFromFont` of the 26.3 client:

* one library for all faces; per face `FT_New_Memory_Face`, `FT_Set_Pixel_Sizes(face, 1, 1)`,
  `FT_Set_Transform(face, NULL, {0, 0})` and a pass over the character map;
* every glyph load is `FT_Load_Glyph(face, index, 0x400008)`, which keeps hinting on, so
  the instructions of the font run; a displayed glyph is loaded twice (glyph information,
  then the bitmap for the upload into the texture atlas);
* at the pack reload each face loads the character that the `space` provider before it does
  not carry (`@`); the trigger loads `F` on faces 000-143 and, later, `A` on faces 000-143.

## Running it

    unzip -j resource-pack.zip 'assets/ctf/font/*.ttf' -d FONTS     # the fonts, as they are
    python3 lab/linux-asan/asan.py --fonts FONTS [--work DIR] [--example FILE]

Requirements: clang with its sanitizer runtime, cmake and make (Alpine:
`apk add clang22 compiler-rt cmake`), and `addr2line` (binutils) or `llvm-symbolizer` for
readable reports. About 130 MB go into the work directory (default
`~/.cache/ncs_minacraft_rce/linux-asan`), the two source archives are downloaded once and
checked against pinned SHA-256 values, and a run from nothing takes about a minute.

The script builds three libraries: the two releases, and 2.14.3 once more with two small
additions that make `Ins_SHZ` print the zone it is about to move (`PATCHES` in `asan.py`).
It then prints a table of the runs and the lines of the zone printout. The outputs are in
`<work>/reports/`: the run that stops at the first error, the run of one face that shows the
read and the write of the first point, the complete control run and the zone printout;
`--keep-raw` also keeps the outputs of the runs that show every access. `--example FILE`
writes the trimmed reports and the numbers, as in `docs/examples/asan-oob-write.txt`.

## Result with FreeType 2.14.3

Measured on x86-64 Linux with clang 22.1.3 and the address sanitizer.

* **When.** The error occurs in every load of the glyph of `A`, the trigger of the PoC: 144
  faces, two loads each. There is no report while the pack is applied or in phase F.
* **Where.** `Move_Zp2_Point`, called by `Ins_SHZ` from the interpreter loop, through
  `TT_Hint_Glyph` and `TT_Process_Composite_Glyph`: the x coordinate of a point is read and
  written past the end of the point buffer. The buffer is the one that
  `FT_GlyphLoader_CheckPoints` grows for the face: 104 points, 1664 bytes here.
* **How far.** The zone that `Ins_SHZ` moves has 5 points and one contour. The loop takes its
  limit from the end of that contour, 66, and the zone begins at point 65 of the buffer, so
  points 65 to 130 are moved and 27 of them lie beyond the buffer; the last starts 416 bytes
  past its end.
* **What.** Each x coordinate is changed by `dx = +128` (`0x80`, two pixels in 26.6 format),
  and the next `SHZ` of the same glyph program changes it back by `-128`.
* **Numbers.** With every access shown: 31104 reports, 15552 reads and 15552 writes of 8
  bytes, all in phase A, on 144 of 144 faces, 27 points beyond the block on every face.
* **Silent.** All 432 glyph loads return a glyph of 1x1 pixels and the error code 0. Nothing
  outside the sanitizer notices the access.

With the default redzone the same run gives 9368 reports and 8 points beyond the block on
143 faces. The redzone is the poisoned memory that the sanitizer keeps behind every heap
block, 128 bytes for a block of this size, which covers 8 points; the other 19 lie beyond
it, in memory that the sanitizer holds for valid. The script therefore runs with a redzone
of 512 bytes and repeats the run once with the default, to show the difference.

## Control with FreeType 2.15.0

The same fonts, the same harness and the same settings: 0 reports, and 432 of 432 loads
return a glyph. In 2.15.0 `Ins_SHZ` takes the limit from the point count of the zone itself,
minus the four phantom points, and moves the points from the base of that zone. In 2.14.3
the limit was the end index of the last contour of the zone, an index into the whole
outline, while the points were moved relative to the start of the zone. The fix is commit
`1803559c` of FreeType; 2.15.0 is the first release with it.

| Release | Archive | SHA-256 |
|---------|---------|---------|
| 2.14.3 | freetype-2.14.3.tar.xz | `36bc4f1cc413335368ee656c42afca65c5a3987e8768cc28cf11ba775e785a5f` |
| 2.15.0 | freetype-2.15.0.tar.xz | `93cd47eb719c325107f2d3cf087d06299e944c3b48a40b55537302304dea1dd5` |

## A 64-bit Linux build against the Windows client

`FT_Pos` is a `long`: 8 bytes here, 4 bytes on Windows. `FT_Vector` is therefore 16 bytes
here and 8 there, and the 104-point buffer is 1664 bytes instead of `0x340`. The geometry in
points is the same: the zone at point 65, the limit of 66, 27 points beyond the buffer, the
displacement of `0x80`. The byte offsets double: the last coordinate touched starts at
`P + 0x410` on Windows, which is the figure of the upstream write-up, and 416 bytes past the
end of the buffer here.

The exploit is tied to the Windows layout, not this error: the interpreter context and the
library functions it uses sit at offsets that this build does not have. Here every `+128`
sweep is followed by its `-128` counterpart and the glyph program ends with a glyph.

## Reading the reports

* The library and the probe are built with `-O0`. At `-O1` the compiler folds the read and
  the write of a coordinate into one instruction, and the sanitizer reports that access as a
  read only.
* The run that shows every access sets `halt_on_error=0` and `suppress_equal_pcs=false`;
  without the second option this runtime reports each instruction only once.
* Leak detection is switched off so that the output holds the overflow and nothing else.
  Addresses differ from run to run.
* With `addr2line` as the symbolizer some frames print `DWARF error` lines; the script drops
  them. `llvm-symbolizer` is used when it is installed.
* In the run that stops at the first error the probe exits with code 1; in the other runs
  with code 0 whether or not accesses were reported.
