# Agora marks

- `suite-agora.png`, `suite-bazaar.png`, `suite-canopy.svg`, `suite-moab.svg`: the four icon-bar marks, copied byte-for-byte from stemcell-moab's
  `apps/shell/static/shell/img/` (`suite-moab.svg` is Moab's `favicon.svg`), which took them from the live junglestem.com Solutions menu.
- `favicon-32.png`, `apple-touch-icon.png`: **derived, not official.** The junglestem brand set's temple-mark source files are not in this repo
  (or anywhere on the build machine), so these composite the 96px `suite-agora.png` temple onto the suite's dark surface (`#181819`).
  The apple icon is upscaled from 96px and is soft. Replace both with the brand set's own favicon exports when someone with the brand set drops them in.

- `agora-login-wallpaper-approved.webp`: the login-screen wallpaper (2096x1184, a newly built Greek agora in its day), **owner-approved on Dec 9, 2026
  (stemcell-agora #40) and bundled byte for byte**: sha256 `0865a231a121288a679e23a02deb3819e059ad46a34119997156eb008a9eed42`. Do not regenerate,
  recompress or substitute it; a test pins the digest. Agora's own wallpaper: Moab and Canopy each keep their own themed one.
