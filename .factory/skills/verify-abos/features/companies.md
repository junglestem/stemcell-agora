# Companies

## Sub-features

The company list and the tenant company record. Create, retire, theme, and logo actions stay unsubmitted.

## How to get to it

As the tenant owner, open Companies under Organizations at `/organizations/companies/`. The tenant company name links to `/organizations/companies/<uuid>/` when the viewer is the owner and the node is the corporate root.

## Driving it

The heading is Companies. A callout headline is The Company list, with an action Sites. The table columns are Name, Level, Active sites, and State. Create company posts to `console:company_create` from `#add-company`. Retire posts to `console:company_retire`. The empty state heading is No companies.

Read the list heading. Do not submit Create company or Retire. Do not screenshot rows.

Open the tenant company link with a GET. The record heading is the company name, followed by Tenant company. Theme is `select#tenant-theme[name=theme]` inside `#tenant-theme-form`. Changing it posts. Logo markup is `#company-logos`. Do not change the theme select, do not upload or remove a logo, and do not copy the company name into evidence. Return to the list.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

`apps/console/views.py::company` is the tenant company page only. A client company row has no record link. Theme and logo posts change the signed-in shell. This pass does not post.
