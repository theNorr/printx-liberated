# Swath / image format

The ESP32 drives the HP-style thermal inkjet cartridge directly with its I2S peripheral in
parallel ("LCD") mode (`components/I2S_Drive.c` in the firmware). The bytes you send are,
more or less, the GPIO waveform that ends up on the cartridge. Both encoders in
`printx.py` reproduce the app's output **byte for byte** (verified against 4 mono and
42 color swaths captured from the app).

The print head moves back and forth: **every other swath is mirrored** horizontally
(swath 0, 2, 4 ... reversed). Fire bits are **active low** (0 = fire).

## Blocks

A swath is a sequence of 9-byte blocks. Bytes 0..7 carry fire bits in bits 0..2,
bytes 5..8 also carry flag bits:

* blank block: `07 07 07 07 07 07 07 07 00`

## Mono (black cartridge, mode `01`)

* 21 700 blocks = 195 300 bytes: block 0 blank, then **1549 columns x 14 blocks**,
  then 13 blank blocks.
* A column is 168 nozzle rows = 12 bands x 14 rows. Within a column the 14 blocks are
  stored in reverse order (block 13 first).
* Each block has 12 fire bits: bytes 0, 1, 4, 5, bits 0..2. Fire-bit index
  `j = group*3 + bit` (group 0..3 = byte 0, 1, 4, 5). Bands top to bottom use
  `j = 0, 3, 1, 4, 2, 5, 6, 9, 7, 10, 8, 11`; row = band*14 + k.
* Flags: bit 3 of bytes 5, 6, 7 = something fires in bytes 0/1;
  bit 4 of byte 8 = something fires in bytes 4/5.
* Solid black block: `00 00 07 07 00 08 0F 0F 10`.

Geometry (measured): 168 rows per 12.5 mm swath (~341 rows/inch), columns ~214/inch,
1549 columns ~ 184 mm.

## Color (tri-color cartridge, mode `00`)

* 21 896 blocks = 197 064 bytes = **1564 columns x 14 blocks** (no extra blocks).
* In every byte 0..7, **bit 0 = yellow, bit 1 = magenta, bit 2 = cyan**.
* Each color has 98 rows. Row `n` of color `b` sits in byte `(n+7)//14`,
  block `k = (K0[b] + 5n) % 14` of its column, with `K0 = {Y: 7, M: 4, C: 1}`.
  (Rows fire interleaved in steps of 5 blocks; bytes 0 and 7 hold half a band each.)
* Flags: bit 3 of bytes 5..7 = something fires in bytes 0..3;
  bit 4 of byte 8 = something fires at all.
* The color banks sit 7 columns apart: yellow at x, magenta at x+7, cyan at x+14.
  The app starts the image at column 16 and uses 1520 columns. It also sends one blank
  swath first.

Geometry: ~305 rows/inch, so a color swath advances ~8.2 mm.

## Image pipeline in printx.py

1. Scale the image to the printable width, keeping the aspect ratio with the dpi above.
2. Mono: grayscale + Floyd-Steinberg. Color: C = 255-R, M = 255-G, Y = 255-B, each
   dithered separately (the app does the same, no black generation).
3. Split into swaths, encode, mirror every other swath, drop trailing blank swaths.
