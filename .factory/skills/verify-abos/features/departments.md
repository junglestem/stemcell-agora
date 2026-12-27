# Departments

## Sub-features

The department list and the owner add/remove forms.

## How to get to it

As the tenant owner, open Departments under Organizations at `/organizations/departments/`. The link requires `identity.view`.

## Driving it

The heading is Departments. The table column is Name, plus Actions for an owner. Remove is `button[name=action][value=remove]`. The add form posts `input[name=name]` with `button[name=action][value=add]` labeled Add department. An empty list says No departments yet.

Read the heading. Do not submit Add department or Remove. Do not copy department names into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure).

## Gotchas

`apps/console/views.py::departments` allows the add and remove posts only for the tenant owner. This pass does not post. A viewer without `identity.view` gets 404.
