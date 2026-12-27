# Admin intake list and detail

## Sub-features

Owner list, record detail, and lifecycle actions.

## How to get to it

As the tenant owner, open Client intakes at `/console/client-intakes/`. Detail is `/console/client-intakes/<uuid>/`.

## Driving it

The list heading is Client intakes. `nav.list-tabs` has Open (`?tab=open`) and Archived (`?tab=archived`). A row link opens detail. Start intake creates a record. Archive, Unarchive, and Capture deployment packet change or export a record. Do not use those actions without a disposable fixture and a cleanup path.

On main `a99edec8` the list and detail extend `console/base.html`, so they sit in the signed-in shell. They still render progress badges from `intake/_progress.html` (`Contact`, `Departments`, `Integrations`, `Questions` plus a state label). Detail still prints a `Vapi call …` paragraph. #496 is open for that presentation. Badges or a Vapi line on a drive are the open defect. A present shell does not close #496.

The 2026-12-27 proof loaded the list inside the shell, with Open and Archived tabs and two rows. Progress badges on the list used those four labels in the In progress and Not started states. One row was opened with a GET. The detail stayed in the shell. Its headings were Contact, Departments, and Integrations. Its buttons were Capture deployment packet and Archive. Its progress badges were Contact In progress, Departments In progress, Integrations In progress, and Questions Not started. One other badge was present and its label was not copied. A Vapi call line and a resume field were present. `#intake-progress` was absent. No start, archive, or export was submitted. The organization name, email, phone, and resume URL were not copied. The browser returned to the list.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). #497 removed public progress pills and #496 says to remove them here too. Report them when they render. Do not screenshot rows or detail bodies.

## Gotchas

#497 changed the public wizard. It did not finish #496. #498 is the welcome email and is still a draft. The shell search dialog includes a hidden "No results" empty state. That node is not an empty intake list.
