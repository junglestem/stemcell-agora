# Runbooks

## Sub-features

Published process automations, read when the page opens.

## How to get to it

Open Runbooks under Get Help at `/help/runbooks/`.

## Driving it

`apps/console/views.py::runbooks` renders `core/runbooks.html`. The heading is Runbooks. Each book is a `section` with an `h2` of the book key, a version line, and an `ol` of steps. A book with no readable steps uses the empty state heading No readable steps. No books uses No published process automations yet.

Read the page heading. Do not copy process ids into evidence. There is no submit control.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

A kernel-only stack that does not install `apps.workflow` still serves this page and lists nothing. An empty list is that state, not a missing route.
