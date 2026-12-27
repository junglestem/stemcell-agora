# Units and measures

## Sub-features

Units, containers, and quantity patterns.

## How to get to it

As the tenant owner, open Units & Measures under Configure → Automations at `/configure/automations/units-and-measures/`. The link is present when `units.view` is on the root. The tenant-owner role has it.

## Driving it

The heading is `Operations / Units, Containers & Patterns`. Sections are Units (`#add-unit`), containers (`#add-container`), and patterns (`#add-pattern`). Authoring posts to `console:unit_create`, `console:container_create`, `console:pattern_edit`, `console:units_seed`, and the active toggles. A code in the units table links to the edit page.

Read the heading and the three section headings. Do not submit a form, do not follow a code link, and do not activate Load the starter set, Add unit, Add container, Save pattern, Retire, or Restore.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare an empty units state with E18 when it renders. Its heading is No units.

## Gotchas

`units.manage` is the tenant owner's. The page still renders authoring controls for that role. This pass does not use them. A viewer without `units.view` does not get the sidebar link and the view 404s. That is a blocked drive for that viewer, not a missing surface.
