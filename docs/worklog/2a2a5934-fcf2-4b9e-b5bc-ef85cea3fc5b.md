# Login screen conformance to the STEMcell pattern (issue #23)

Session: 2a2a5934-fcf2-4b9e-b5bc-ef85cea3fc5b

Branch `feat/23-login-conformance`. Input: issue #23 (owner report, Dec 8, 2026): Agora's login does not conform to the STEMcell pattern; conform it as in Moab and Canopy, note any genuine issuer difference in the PR.

## What the pattern is (read before changing anything)

Sources: stemcell-moab `origin/main` (`shell/auth.html`, `login.html`, `shell.css`), stemcell-canopy `main` (`registration/auth_base.html`, `login.html`, `static/css/theme.css`), and the owner rulings on their issues: Moab #26 and Canopy #39 (one shared login style, only the backdrop is product-specific), Moab #42 and Canopy #40 (the jungleSTEM logo goes inside the card's branding strip beside the typeset product name, nothing above the card), Moab #37 (the login keeps the original white-lettering logo in both themes), Canopy #39's closing ruling (the shared pattern stands as built: fixed dark strip, original logo in both themes, card #202022 in dark, an auth-surface scoping of STD-UI-05/07). The two apps agree on structure; Moab is the pattern source ("Canopy's login conforms to the Moab login", Dec 8).

The pattern: full-bleed backdrop; one centred 24rem card (`#faf7f0` light, `#202022` dark, 8px radius, deep shadow); inside it a branding strip (fixed `#0e1511` in both themes) holding the original logo and the typeset product name; placeholder-labelled fields (with `aria-label`), 8px radius, a >= 3:1 border; a full-width brand-green button; "Forgot password?" small, bottom-right; no header and so no theme or sound control (the page follows the effective theme through theme.js). The reset flow sits in the same card.

## What changed

- `core/auth_base.html` (new): the shared card, as Moab's `auth.html`. `core/base.html` gains a `main` block so the card supplies its own landmark rather than nesting one inside `.page`.
- `core/base.css`: the login tokens (`--login-card`, `--focus-ring`, `--field-line`, light and both dark paths) and the card, strip, form, note, error and aside rules, copied from Moab's `shell.css` and measured against it (below). The old `.login-card` rule is replaced.
- The sign-in, the password-reset request, the set-password (invite and reset), link-expired and password-saved pages, and the break-glass local sign-in now sit in the card. `change_password` is a signed-in page and keeps the console layout.
- Tests: two tests used `/login/` as their sample of the base layout's header; they now use the 404 page, which keeps it. New test: the sign-in surfaces use the card, the original logo only, one `<main>`, no topbar.

## Where Agora differs (genuinely, as the suite's issuer) and where it is undecided

- Email, not username, is the identifier (`type=email`, placeholder "email").
- `?reauth=1` (an app asked for a fresh sign-in, `prompt=login` / `max_age`): a note line above the fields in the pattern's `login-note` style carries the old "Confirm it is you" message; the form and the `next` field are kept.
- The break-glass local sign-in is the same card, "Local sign-in" as its note line. Its path stays unadvertised; nothing links to it.
- **Backdrop: undecided, owner's call.** The pattern says only the backdrop carries the product. Agora has no ruled backdrop, and the images in the other two apps are theirs (Moab: desert night; Canopy: the rainforest). So the ground is the suite's dark green-black `#0b1410` (Canopy's fallback colour) rather than another product's photo. One CSS line adds a backdrop when one is chosen. Filed on the issue.
- **Tagline: undecided.** Canopy's login strip carries its tagline; Moab's (the pattern source) does not, and Moab #42 specifies logo plus product name. Agora's tagline (set Dec 7, issue #26) is going into the header there. I followed Moab and left it off the login card. Filed on the issue.

## Verification

Rendered with headless Chromium (Playwright, real `prefers-color-scheme` emulation) at 1280x800 and 360x640, light and dark, against Moab's login rendered from its own templates and CSS. Measured with getBoundingClientRect and computed style: card, strip, logo, button and aside rects and colours are identical to Moab's in both themes (card 384x317.1 at 448,241.5; strip #0e1511; card #faf7f0 / #202022; button #4c7520; field border #7a857d / #6a766e). The only difference is the strip text width ("Agora" vs "Moab"). Also looked at: reauth, reset request, break-glass sign-in, narrow viewport.

Gates: `manage.py check`, `lint-imports` (5 kept), full test suite (329 tests: the first run had two failures, the header-sample tests above; after fixing them I re-ran core, console, accounts and breakglass, 78 tests, all OK, and did not repeat the full 329-test run). gitleaks and semgrep are not installed here and run in CI.

## Open

- The two owner decisions above.
- The PR is not merged, as instructed.
