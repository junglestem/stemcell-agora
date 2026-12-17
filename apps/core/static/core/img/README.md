# Agora marks

- `suite-agora.png`, `suite-bazaar.png`, `suite-canopy.svg`, `suite-moab.svg`: the four icon-bar marks, copied byte-for-byte from stemcell-moab's
  `apps/shell/static/shell/img/` (`suite-moab.svg` is Moab's `favicon.svg`), which took them from the live junglestem.com Solutions menu.
- `favicon-32.png`, `apple-touch-icon.png`: **derived, not official.** The junglestem brand set's temple-mark source files are not in this repo
  (or anywhere on the build machine), so these composite the 96px `suite-agora.png` temple onto the suite's dark surface (`#181819`).
  The apple icon is upscaled from 96px and is soft. Replace both with the brand set's own favicon exports when someone with the brand set drops them in.
  The Agora door's tab icon is this 32px temple. The Canopy door's tab icon is `suite-canopy.svg` (the tree), the same file as its suite-switcher tile.
  The Moab door does not use this layout; its shell links `shell/img/favicon.svg`, which is byte-identical to `suite-moab.svg`.

- `agora-login-wallpaper-hallstatt.jpg`: the login-screen wallpaper (2048x1536 JPEG, Charlie's own Hallstatt photo), **owner ruling of Dec 9, 2026
  (stemcell-agora #58, superseding the Greek agora image approved on #40) and bundled byte for byte**: sha256
  `2c1938fef7bdf60ce637236e22a17e411c825e7d06ac1f749bab6fe549595af8`. Do not regenerate, recompress or substitute it; a test pins the digest.
  It still carries the camera's EXIF (including the GPS fix at Hallstatt), kept deliberately so the file stays the exact one supplied.
  Agora's own wallpaper: Moab and Canopy each keep their own themed one.
