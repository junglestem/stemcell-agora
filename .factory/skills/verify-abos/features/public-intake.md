# Public intake form

## Sub-features

Public landing, the tokenized form, and save feedback.

## How to get to it

Unsigned, open `/client-intake/`. That page is the landing, not the wizard. The wizard is `/client-intake/r/<token>/` and its form is `#intake-form`. A signed-in owner who opens `/client-intake/` sees the same landing inside the shell. Judge the public surface unsigned.

## Driving it

On the landing, the action is `main button.primary[type=submit]`. The text is Start, or CONTINUE when a resume link was just issued. Do not activate Start unless a disposable fixture and a cleanup path are confirmed. On main `a99edec8`, Start (`apps/intake/views.py::start`) creates or reuses the intake, stores the issuance marker in the session, and redirects to the landing. It does not send mail.

On `#intake-form` at main `a99edec8`, department choices are `input[type=checkbox][name=department]` inside `.shell-checkbox`, and registry choices are `input[type=checkbox][name=registry]` inside `.shell-checkbox`. That is E13. Save feedback is `#intake-status` (`role=status`), a callout. `#intake-progress` is not in the public form. The save control is `button.primary[type=submit]` labeled SAVE.

#494 is merged through #497 at `a99edec8`. Those templates use the shell checkbox, omit the Digital Twins line, and omit the public section status pills. #495 is the welcome email, open as draft pull request #498, and it does not change these templates. Do not describe that email as part of this checkout.

The 2026-12-27 proof loaded unsigned `/client-intake/`. There was no shell, no `#intake-form`, no `#intake-progress`, and no `#intake-status`. Start was a primary submit button, 35.69px high, with a 12px radius. Start was not clicked. The tokenized wizard was not rendered. Checkbox type, section spacing, and the absence of public pills are template facts on `a99edec8`, not a deployment drive of `#intake-form`.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure) to what rendered. A missing form blocks the wizard check. It is not a pass.

## Gotchas

Never put a resume token or a client answer in evidence. If the deployed form shows section status pills, or a department or registry control other than the E13 checkbox, report that defect. Do not edit the product from this skill.
