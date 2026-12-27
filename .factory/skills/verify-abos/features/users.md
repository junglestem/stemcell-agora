# Users

## Sub-features

The people list. Person detail, invite, grants, and account actions are the same surface and stay unsubmitted.

## How to get to it

As the tenant owner, open Users under Organizations at `/organizations/users/`. The sidebar label is Users. The page heading is People. The link requires `identity.view`.

## Driving it

The table columns are Name, Email, and Membership. A name is a link to `/organizations/users/<uuid>/`. Invite is `a.list-add[href="#invite-person"]` and the form posts to `console:invite` with Send invitation. The empty state heading is No members yet.

Read the heading and the column headers. Do not open a person row, do not submit Send invitation, and do not screenshot the table. Person detail (`console/person.html`) shows the address and posts grants, department tier, Remove from the tenant, Deactivate account, and Rename. Those routes are this surface. Do not submit them, and do not copy a name or address into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

The sidebar says Users and the `h1` says People. Both are this page. A viewer without `identity.view` gets 404.
