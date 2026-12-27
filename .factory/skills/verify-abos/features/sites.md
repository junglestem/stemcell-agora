# Sites

## Sub-features

The site list, plus the create and retire forms that stay unsubmitted.

## How to get to it

As the tenant owner, open Sites under Organizations at `/organizations/sites/`. The link requires `identity.view` or `data.view`.

## Driving it

The heading is Sites. The table columns are Name, Company, Side, Type, and State. Create site posts to `console:site_create` from `#add-site`. Add customer site posts to `console:customer_site_create` from `#add-customer-site`. Retire posts to `console:site_retire`. The empty state heading is No sites.

Read the heading and the column headers. Do not submit Create site, Add customer site, or Retire. Do not screenshot rows. A customer row includes a street address. Leave it out of evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

Create and retire change the org tree. This pass does not post. A viewer with neither `identity.view` nor `data.view` gets 404.
