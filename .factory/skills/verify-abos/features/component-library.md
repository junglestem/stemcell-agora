# Component library

## Sub-features

The OpenUI component reference linked from the user guide.

## How to get to it

From User guide, follow Component library to `/help/component-library/`. It is not a sidebar leaf. `apps/moab/component_help.py::component_library` renders it for a signed-in viewer.

## Driving it

The heading is Component library. The intro links to Dashboard examples. Each component is a `section` with an `h3` name and a props table whose columns are Name, Type, Required, and Description. There is no form.

Read the heading. Do not copy component text into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Input rules are inapplicable. A props table is reference text, not an E15/E16 stat table.

## Gotchas

The page is read-only (`@require_safe`) and is built from the component registry for the request. It is not stored.
