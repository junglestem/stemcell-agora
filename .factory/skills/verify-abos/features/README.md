# ABOS feature map

Mapped against main `a99edec8` (merge of #497, which closed #494). #495 is open draft pull request #498 and is not in this commit. #496 is open.

The five priority entries and both intake entries stay first. Entries 8–32 are the other owner-sidebar destinations, taken from `apps/console/context_processors.py::shell`. A tenant owner sees the Canopy leaves because `apps/canopy/services.py::reachable` is true for that tier, and sees Units & Measures because the tenant-owner role includes `units.view`. Component library and Dashboard examples are linked from the user guide. They are not sidebar leaves. The All integrations rollup is the summary card on Integration health, not its own sidebar leaf.

1. [Integration health](integration-health.md)
2. [Partner integrations](partner-integrations.md)
3. [Analytics literal](analytics-literal.md)
4. [Analytics assisted](analytics-assisted.md)
5. [Sign-in](sign-in.md)
6. [Public intake form](public-intake.md)
7. [Admin intake list and detail](admin-intake.md)
8. [Home](home.md)
9. [Workflow events](workflow-events.md)
10. [User events](user-events.md)
11. [Twins](twins.md)
12. [Gateways](gateways.md)
13. [Sensors](sensors.md)
14. [Devices](devices.md)
15. [Thresholds](thresholds.md)
16. [Business events](business-events.md)
17. [Notification targets](notification-targets.md)
18. [Notification routing](notification-routing.md)
19. [Metrics](metrics.md)
20. [MQTT](mqtt.md)
21. [Webhooks](webhooks.md)
22. [Units and measures](units.md)
23. [Models](models.md)
24. [Users](users.md)
25. [Departments](departments.md)
26. [Sites](sites.md)
27. [Companies](companies.md)
28. [User guide](user-guide.md)
29. [Data dictionary](data-dictionary.md)
30. [Runbooks](runbooks.md)
31. [Account and security](account.md)
32. [Placeholder pages](placeholders.md)
33. [Component library](component-library.md)
34. [Dashboard examples](dashboard-examples.md)

## Routes that are not a separate drive

These exist on `a99edec8` and are not their own feature file:

- Search (`dialog#shell-search`) and Collapse (`#shell-collapse`) in `apps/core/templates/core/sidebar.html` are shell chrome. Search repeats the destinations above. Collapse only toggles the rail.
- The All integrations rollup is `#capture-totals` on [Integration health](integration-health.md). `/health/collector-state/` is not a route and returns 404. The sidebar does not link it.
- Log out is the cleanup step in [Sign-in](sign-in.md).
- Partner detail `/configure/partner-integrations/<slug>/` is the detail sub-feature of [Partner integrations](partner-integrations.md).
- Analytics query, clear, vote, pin, share, document, template, and smart-board routes under `/monitor/analytics/` and `/monitor/pinned-views/` belong to the two Analytics files. Do not submit them.
- Public intake field and save routes belong to [Public intake form](public-intake.md). Admin start, archive, unarchive, and export belong to [Admin intake list and detail](admin-intake.md).
- Invite, grants, department tier, remove, and account state belong to [Users](users.md). Site create, customer-site create, and retire belong to [Sites](sites.md). Company create, retire, theme, and logo routes belong to [Companies](companies.md). Unit, container, and pattern writes belong to [Units and measures](units.md). Registry create, edit, and detail routes belong to the matching Endpoint events file. Metric, threshold, target, route, credential, and webhook posts belong to those files. Do not submit them.
- `legacy_path` and `apps/console/views.py::legacy_section` redirect an old path onto a mapped route.
- `/observe/` mounts `apps/canopy/door.py::observe_routes`, the legacy Canopy door. The owner sidebar links the shell paths mapped above. `canopy_grafana` redirects to Metrics and is not a sidebar leaf.
- `/help/canopy/` renders `canopy/help.html` (heading Help). `shell()` does not link it, and `core/help.html` does not link it. The sidebar test asserts there is no Canopy guide title.
- `/help/moab/user/` and `/help/moab/overview/` render `shell/guide.html` with headings User guide and System overview. `shell()` does not link them, and `core/help.html` does not link them. The sidebar test asserts System overview is not a rail title.
- `/settings/moab/preferences` is the preferences endpoint `#appearance` posts to. [Account and security](account.md) says not to change that select. It is not a sidebar page.
- The Privacy Policy link in the user guide points at junglestem.com. It is not a route in this app.
- `/password/reset/` and `/password/set/<uidb64>/<token>/` are not in the owner sidebar. Submitting reset sends mail.
- `/s/<token>/` is a public share, not a sidebar destination. Do not record a share token.
- Breakglass is mounted from `BREAKGLASS_LOGIN_PATH` in `config/urls.py` and is not linked from the owner sidebar.
- OIDC routes in `apps/oidc/urls.py` (`/authorize/`, `/token/`, discovery, JWKS, and the backchannel reset) are protocol endpoints.
- `POST /account/subscriptions/` is not linked from the sidebar. `apps/notifications/views.py::save_subscriptions` says the settings grid no longer calls it.

## Rendered standards procedure

The jstem-devops file `docs/standards/register.md` is the factory STD-* register. It is not the ABOS element inventory E1–E24.

This checkout names these element rules in CSS:

- E13, in `apps/core/static/core/shell.css`: a checkbox is a plain square with a gray border and an ink check. Multi-select uses that checkbox, never a switch.
- E15/E16, in the same file: one stat strip over one table card.
- E18, in the same file: the shared empty state.
- E8c, in the same file: labeled-value badges are display, not a control.
- The stock signed-in primary radius is `--radius-button: var(--r-6)` in `apps/core/static/core/base.css`. Login is a separate rule: `.login input` uses `border-radius: 8px`, and `.login` uses a `0.75em` gap on a 15px card. Measure the rendered value. A token is not a result.

The Dec 19, 2026 prose inventory (`element-standards.md`) is not in this repo. If that file is not on the seat, record the full 24-rule verdict as blocked and still record the measurements below.

After each mapped interaction, from the live DOM at the pass viewport:

- tag, role, input type, and accessible name
- computed height, and the vertical gap between consecutive controls
- badge, pill, and status elements, and whether a named rule or the surface template includes them
- pass, defect, inapplicable, or blocked for each named rule above

Report a rendered control the template does not include. Do not invent a rule that is not in the shell CSS or the prose inventory.
