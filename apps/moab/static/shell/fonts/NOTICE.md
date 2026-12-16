# Fonts: third-party notice (#384)

`caveat-latin.woff2` is **Caveat** (Copyright 2014 The Caveat Project Authors, https://github.com/googlefonts/caveat), licensed under the SIL Open Font License 1.1 (`OFL-Caveat.txt`). It is the handwriting on the Documents drawer's floppy-disk label ("<name>'s docs"; #513, at the drawer foot).

Changed here: the variable weight axis is pinned to 600 and the font is subset to Basic Latin, Latin-1 Supplement, Latin Extended-A and the typographic quotes and ellipsis (about 29 KB), converted to WOFF2. A name in another script falls back to the system cursive face. It is self-hosted and loaded from this folder only; the page makes no external font request.

`monoton-latin.woff2` is **Monoton** (Copyright (c) 2011 by vernon adams (vern@newtypography.co.uk), with Reserved Font Name "Monoton", https://github.com/google/fonts/tree/main/ofl/monoton), licensed under the SIL Open Font License 1.1 (`OFL-Monoton.txt`). It is the lettering of the composer's placeholder ("Your data, but fun.") while Party Mode is on (#476), with a soft green glow.

Changed here: the font is subset to Latin (215 of the upstream 373 glyphs) and converted to WOFF2 (about 16 KB), which makes this a Modified Version under the OFL. Because the copyright statement reserves the name "Monoton", the font's name table (family, full and PostScript names) and the CSS `font-family` are renamed to "Moab Neon"; the glyph shapes are unchanged. It is self-hosted and loaded from this folder only; the page makes no external font request. Party Mode off, the placeholder stays in the standard face.
