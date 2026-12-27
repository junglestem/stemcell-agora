# ABOS feature map

Mapped against main `a99edec8` (merge of #497, which closed #494). #495 is open draft pull request #498 and is not in this commit. #496 is open.

1. [Integration health](integration-health.md)
2. [Partner integrations](partner-integrations.md)
3. [Analytics literal](analytics-literal.md)
4. [Analytics assisted](analytics-assisted.md)
5. [Sign-in](sign-in.md)
6. [Public intake form](public-intake.md)
7. [Admin intake list and detail](admin-intake.md)

## Rendered standards procedure

The jstem-devops file `docs/standards/register.md` is the factory STD-* register. It is not the ABOS element inventory E1–E24.

This checkout names these element rules in CSS:

- E13, in `apps/core/static/core/shell.css`: a checkbox is a plain square with a gray border and an ink check. Multi-select uses that checkbox, never a switch.
- E15/E16, in the same file: one stat strip over one table card.
- E18, in the same file: the shared empty state.
- E8c, in the same file: labeled-value badges are display, not a control.
- The stock signed-in primary radius is `--radius-button: var(--r-6)` in `apps/core/static/core/base.css`. Login is a separate rule: `.login input` uses `border-radius: 8px`, and `.login` uses a `0.75em` gap on a 15px card. Measure the rendered value. A token is not a result.

The Dec 19, 2026 prose inventory (`element-standards.md`) is not in this repo. If that file is not on the seat, record the full 24-rule verdict as blocked and still record the measurements below.

After each mapped interaction, from the live DOM at the pass viewport:

- tag, role, input type, and accessible name
- computed height, and the vertical gap between consecutive controls
- badge, pill, and status elements, and whether a named rule or the surface template includes them
- pass, defect, inapplicable, or blocked for each named rule above

Report a rendered control the template does not include. Do not invent a rule that is not in the shell CSS or the prose inventory.
