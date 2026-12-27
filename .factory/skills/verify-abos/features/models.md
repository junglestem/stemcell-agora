# Models

## Sub-features

The tenant owner's composer model registry.

## How to get to it

As the tenant owner, open Models under Configure at `/configure/models/`. It is the sibling of Integrations and Client intakes. The view is `apps/console/views.py::composer_models`. A viewer who is not the tenant owner gets 404.

## Driving it

The heading is Models. The table is `#composer-models`. Columns are Model, Id, Selected by, and Actions. A removable row has a Remove button (`button[name=action][value=remove]`). When models remain to add, the form is `#add-model` with `select#available-model[name=model]` and a button labeled Add model. When none remain, the callout headline is Nothing to add. A catalog failure uses the callout headline Model catalog unavailable.

Read the heading and whether `#add-model` or the Nothing to add callout is present. Do not submit Add model or Remove. Do not copy model ids or the Selected by column into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure).

## Gotchas

Both posts change the registry and redirect back to this page. A refused change renders the page at status 400 with the callout Model couldn’t be changed. This pass does not post.
