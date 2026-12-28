"""Smoke tests: the app boots, /healthz answers, the base layout renders, and the shell helpers behave."""
import json
import re
import subprocess
import tempfile
from datetime import date, datetime, timedelta, timezone as dt_timezone
from importlib.util import find_spec
from pathlib import Path
from shutil import which
from unittest import skipUnless

from django.apps import apps
from django.conf import settings
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings

from apps.core import services


class StatTableTests(SimpleTestCase):
    def test_the_shared_component_is_one_strip_over_one_card(self):
        from datetime import datetime, timezone as dt_timezone
        from types import SimpleNamespace

        raised = datetime(2026, 12, 18, 15, 0, tzinfo=dt_timezone.utc)
        event = SimpleNamespace(
            get_event_type_display=lambda: "Order shipped",
            title="Order SO-1 shipped",
            subtitle="Eagle",
            description="Packed",
            detail_lines=["2 pallets"],
            status_label="Open",
            status_class="badge-danger",
            is_cleared=False,
            raised_at=raised,
            cleared_at=None,
        )
        html = Template('{% include "core/stat_table.html" with table=table %}').render(Context({
            "events": [event],
            "table": {
                "section_title": "Events",
                "section_info": "Order and inventory events Agora has raised for sites you can read.",
                "view_all_url": "/health/business-events/",
                "view_all_label": "View All",
                "stats": [
                    {"icon": "flag", "label": "Events", "value": 1},
                    {"icon": "warning", "label": "Open", "value": 1},
                ],
                "count_label": "1 Event",
                "columns": [
                    {"label": "Event", "href": "?sort=title&dir=asc", "aria_sort": ""},
                    {"label": "Raised", "href": "?sort=raised&dir=asc", "aria_sort": "descending"},
                ],
                "rows_template": "notifications/_event_rows.html",
                "empty": None,
                "ranges": [{"value": "all", "label": "All"}, {"value": "today", "label": "Today"}],
                "range_value": "today",
                "preserve": [{"name": "sort", "value": "raised"}],
                "pagination": {"previous": "", "next": "?page=2", "pages": [{"n": 1, "current": True}]},
            },
        }))
        self.assertEqual(html.count('class="stat-strip"'), 1)
        self.assertEqual(html.count("stat-table-card"), 1)
        self.assertIn("View All", html)
        self.assertIn("1 Event", html)
        self.assertIn("Order SO-1 shipped", html)
        self.assertIn(">Open</span>", html)
        self.assertIn('aria-sort="descending"', html)
        self.assertNotIn("empty-state", html)
        self.assertIn('class="stat-table-page"', html)
        self.assertIn("selected", html)
        self.assertIn(">Today<", html)

        empty = Template('{% include "core/stat_table.html" with table=table %}').render(Context({
            "table": {
                "section_title": "Events",
                "stats": [{"icon": "flag", "label": "Events", "value": 0}],
                "count_label": "0 Events",
                "columns": [{"label": "Event", "href": "", "aria_sort": ""}],
                "empty": {
                    "icon": "flag",
                    "heading": "No recent events",
                    "body": "Subscribed events from this date range show up here.",
                    "action_url": "/settings/subscriptions/",
                    "action_label": "Manage subscriptions",
                },
            },
        }))
        self.assertIn("No recent events", empty)
        self.assertEqual(empty.count('class="empty-state"'), 1)
        self.assertIn('<a class="primary" href="/settings/subscriptions/">Manage subscriptions</a>', empty)
        self.assertIn("<th", empty)
        self.assertIn('<td class="empty-state-cell" colspan="1">', empty)
        self.assertNotIn("event-card", empty)

    def test_stat_strip_geometry_follows_the_measured_scale(self):
        from pathlib import Path

        css = Path(settings.BASE_DIR, "apps/core/static/core/shell.css").read_text()
        base = Path(settings.BASE_DIR, "apps/core/static/core/base.css").read_text()
        block = css[css.index("/* E15/E16:"):]
        self.assertIn("font-size: var(--type-48)", block)
        self.assertIn("line-height: var(--leading-48)", block)
        self.assertIn("--type-48: 48px", base)
        self.assertIn("--leading-48: 56px", base)
        self.assertIn("font-variant-numeric: tabular-nums", block)
        self.assertIn("border-radius: var(--radius-card)", block)
        self.assertIn("--radius-card: var(--r-12)", base)
        self.assertIn("--r-12: 12px", base)
        self.assertIn("background: var(--bubble)", block)
        self.assertIn("border-inline: 0", block)
        self.assertIn("border-radius: 0", block[block.index(".stat-table-page"):])
        self.assertNotIn("nth-child(even)", block)

    def test_signed_in_type_uses_the_measured_plaid_scale(self):
        from pathlib import Path

        base = Path(settings.BASE_DIR, "apps/core/static/core/base.css").read_text()
        shell = Path(settings.BASE_DIR, "apps/core/static/core/shell.css").read_text()
        for step in ("12/16", "14/20", "16/24", "18/24", "20/28", "24/32", "48/56", "60/72"):
            size, leading = step.split("/")
            self.assertIn(f"--type-{size}: {size}px", base)
            self.assertIn(f"--leading-{size}: {leading}px", base)
        signed = shell.split(".app-signed-in {\n  background:", 1)[1].split("}", 1)[0]
        self.assertIn("font-size: var(--type-14)", signed)
        self.assertIn("line-height: var(--leading-14)", signed)
        self.assertNotRegex(shell, r"font-size:\s*\d+px")
        self.assertIn("font-feature-settings:\"tnum\"", base)
        moab = Path(settings.BASE_DIR, "apps/moab/static/shell/shell.css").read_text()
        tiles = moab.split("\n.src {", 1)[1].split("}", 1)[0]
        self.assertIn("font-size:var(--type-12)", tiles)
        self.assertIn("line-height:var(--leading-12)", tiles)
        editor = moab.split(".src-edit {", 1)[1].split("}", 1)[0]
        self.assertIn("font-size:var(--type-12)", editor)
        self.assertIn("line-height:var(--leading-12)", editor)
        description = moab.split(".moab-b-card-head p {", 1)[1].split("}", 1)[0]
        self.assertIn("font-size:var(--type-12)", description)
        self.assertIn("line-height:var(--leading-12)", description)
        self.assertNotIn(".82rem", description)
        header = moab.split(".moab-table th {", 1)[1].split("}", 1)[0]
        self.assertIn("font-size:var(--dt-th-size)", header)
        self.assertIn("line-height:var(--leading-14)", header)
        pinned = moab.split(".selector-views .view {", 1)[1].split("}", 1)[0]
        self.assertIn("font-size:var(--type-12)", pinned)
        self.assertIn("line-height:var(--leading-12)", pinned)
        board_description = moab.split(".board-description {", 1)[1].split("}", 1)[0]
        self.assertIn("font-size:var(--type-14)", board_description)
        self.assertIn("line-height:var(--leading-14)", board_description)
        context = moab.split(".ctx-tile {", 1)[1].split("}", 1)[0]
        self.assertIn("font-size:var(--type-14)", context)
        self.assertIn("line-height:var(--leading-14)", context)
        guide_h4 = moab.split(".guide-system h4 {", 1)[1].split("}", 1)[0]
        self.assertIn("font-size:var(--type-12)", guide_h4)
        self.assertIn("line-height:var(--leading-12)", guide_h4)
        # Reading text comes from the shared tokens. The document-type letters
        # sit in the paper band, so that one graphic stays 7.4px.
        reading = re.findall(r"font-size:\s*(?!var\()[^;}]+", moab)
        self.assertEqual(reading, [])
        self.assertEqual(moab.count("font:700 7.4px/1 var(--font-ui)"), 1)


class PersonInitialTests(SimpleTestCase):
    def test_a_person_tile_uses_two_initials_and_a_single_name_uses_one(self):
        from apps.core.context_processors import person_initials

        self.assertEqual(person_initials("Olive Owner"), "OO")
        self.assertEqual(person_initials("Mary Jane Watson"), "MW")
        self.assertEqual(person_initials("Ada"), "A")
        self.assertEqual(person_initials("olive@acme.example"), "O")
        self.assertEqual(person_initials(""), "?")


class ShapeAuditTests(SimpleTestCase):
    """Stock-pair fields follow Plaid. Signal, Elevation, and Kind keep their shapes and lose the resting border."""

    def test_configure_fields_follow_the_theme_field_line_and_density(self):
        chrome = which("google-chrome") or which("google-chrome-stable")
        if not chrome:
            self.skipTest("Chrome is required to measure rendered geometry")
        root = Path(__file__).resolve().parents[2]
        page = f"""<!doctype html>
<html data-palette="junglestem">
<head>
<link rel="stylesheet" href="{(root / "apps/core/static/core/base.css").as_uri()}">
<link rel="stylesheet" href="{(root / "apps/moab/static/shell/shell.css").as_uri()}">
<link rel="stylesheet" href="{(root / "apps/core/static/core/shell.css").as_uri()}">
<style id="logo-theme">
:root[data-palette="junglestem"][data-logo-palette="1"],
:root[data-palette="junglestem"][data-logo-palette="1"] .app-signed-in {{
  --accent:#156ef5; --accent-hover:#0a54c4; --sel-bg:#e5effe;
  --accent-fill:#156ef5; --accent-fill-hover:#0a54c4; --on-accent:#ffffff;
  --tenant-tile:#156ef5; --tenant-initial:#ffffff;
}}
</style>
</head>
<body class="app-frame"><div class="app-signed-in"><main class="page">
<form class="stack" id="configure">
  <label id="dept-label">Department
    <select id="department" name="department"><option value="">Select a department</option><option>Operations</option></select>
  </label>
  <label>API key <input id="apikey" type="password" value="secret"></label>
</form>
<button type="submit" class="primary" id="save" form="configure">Save</button>
<button type="button" id="copy">Copy</button>
<div class="stat-range"><select id="range"><option>30 days</option></select></div>
<div class="moab-seg"><button type="button" class="moab-btn" aria-pressed="true" id="seg-on">Month</button></div>
<button type="button" class="moab-btn" id="pill">Save new version</button>
</main></div>
<script src="{(root / "apps/core/static/core/dropdown.js").as_uri()}"></script>
<script>
function pack(el) {{
  const s = getComputedStyle(el);
  const r = el.getBoundingClientRect();
  return {{h: r.height, radius: s.borderTopLeftRadius, bw: s.borderTopWidth, bc: s.borderTopColor,
    os: s.outlineStyle, ow: s.outlineWidth, oc: s.outlineColor, pad: s.padding, fs: s.fontSize, ff: s.fontFamily,
    bg: s.backgroundColor, mh: s.minHeight, oo: s.outlineOffset}};
}}
function snap() {{
  const trigger = document.querySelector("#department").closest("abos-dropdown").querySelector(".abos-dropdown-trigger");
  const input = document.querySelector("#apikey");
  const range = document.querySelector("#range").closest("abos-dropdown").querySelector(".abos-dropdown-trigger");
  input.blur();
  trigger.blur();
  range.blur();
  const rows = {{
    label: pack(document.querySelector("#dept-label")),
    input: pack(input),
    trigger: pack(trigger),
    save: pack(document.querySelector("#save")),
    range: pack(range),
    pill: pack(document.querySelector("#pill")),
    font: getComputedStyle(document.body).fontFamily,
  }};
  input.focus();
  rows.inputFocus = pack(input);
  trigger.focus();
  rows.triggerFocus = pack(trigger);
  return rows;
}}
const html = document.documentElement;
const out = {{}};
for (const name of ["junglestem", "signal", "elevation", "kind"]) {{
  html.setAttribute("data-palette", name);
  html.removeAttribute("data-logo-palette");
  out[name] = snap();
}}
html.setAttribute("data-palette", "junglestem");
html.setAttribute("data-logo-palette", "1");
out.logo = snap();
const pre = document.createElement("pre");
pre.id = "measure";
pre.textContent = JSON.stringify(out);
document.body.append(pre);
</script>
</body></html>"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shapes.html"
            path.write_text(page)
            dump = subprocess.run(
                [chrome, "--headless", "--disable-gpu", "--no-sandbox", "--allow-file-access-from-files",
                 "--virtual-time-budget=3000", "--dump-dom", path.as_uri()],
                check=True, capture_output=True, text=True,
            ).stdout
        start = dump.find('<pre id="measure">')
        self.assertGreater(start, 0, dump[-400:])
        payload = dump[start + len('<pre id="measure">'):dump.find("</pre>", start)]
        measured = json.loads(payload)
        stem = measured["junglestem"]
        signal = measured["signal"]
        elevation = measured["elevation"]
        kind = measured["kind"]
        logo = measured["logo"]
        ink = "rgb(24, 24, 25)"
        field = "rgb(201, 196, 184)"
        self.assertEqual(stem["label"]["fs"], "14px")
        self.assertEqual(stem["input"]["h"], 48)
        self.assertEqual(stem["input"]["radius"], "6px")
        self.assertEqual(stem["input"]["bw"], "1px")
        self.assertEqual(stem["input"]["bc"], field)
        self.assertEqual(stem["inputFocus"]["bw"], "2px")
        self.assertEqual(stem["inputFocus"]["bc"], ink)
        self.assertEqual(stem["inputFocus"]["os"], "none")
        self.assertEqual(stem["trigger"]["h"], 48)
        self.assertEqual(stem["trigger"]["radius"], "12px")
        self.assertEqual(stem["trigger"]["bw"], "2px")
        self.assertEqual(stem["trigger"]["bc"], ink)
        self.assertEqual(stem["save"]["h"], 40)
        self.assertEqual(stem["save"]["radius"], "6px")
        self.assertEqual(stem["save"]["bg"], "rgb(46, 94, 26)")
        self.assertEqual(stem["pill"]["radius"], "999px")
        self.assertEqual(stem["range"]["mh"], "32px")
        self.assertEqual(stem["range"]["bc"], "rgba(0, 0, 0, 0)")
        self.assertIn("Inter", stem["font"])
        self.assertEqual(signal["input"]["h"], 28)
        self.assertEqual(signal["input"]["bw"], "0px")
        self.assertEqual(signal["input"]["radius"], "0px")
        self.assertEqual(signal["input"]["pad"], "4px 8px")
        self.assertEqual(signal["inputFocus"]["bw"], "0px")
        self.assertEqual(signal["inputFocus"]["os"], "solid")
        self.assertEqual(signal["inputFocus"]["oc"], "rgb(154, 52, 18)")
        self.assertEqual(signal["trigger"]["h"], 28)
        self.assertEqual(signal["trigger"]["bw"], "0px")
        self.assertEqual(signal["trigger"]["radius"], "0px")
        self.assertEqual(signal["triggerFocus"]["os"], "solid")
        self.assertEqual(signal["save"]["radius"], "0px")
        self.assertEqual(signal["save"]["bg"], "rgb(154, 52, 18)")
        self.assertIn("ui-monospace", signal["font"])
        self.assertEqual(elevation["input"]["h"], 44)
        self.assertEqual(elevation["input"]["bw"], "0px")
        self.assertEqual(elevation["input"]["radius"], "8px")
        self.assertEqual(elevation["trigger"]["radius"], "16px")
        self.assertEqual(elevation["save"]["radius"], "12px")
        self.assertEqual(elevation["save"]["bg"], "rgb(11, 87, 208)")
        self.assertIn("system-ui", elevation["font"])
        self.assertEqual(kind["input"]["h"], 36)
        self.assertEqual(kind["input"]["bw"], "0px")
        self.assertEqual(kind["input"]["radius"], "6px")
        self.assertEqual(kind["save"]["bg"], "rgb(42, 42, 38)")
        self.assertEqual(logo["input"]["h"], stem["input"]["h"])
        self.assertEqual(logo["input"]["radius"], stem["input"]["radius"])
        self.assertEqual(logo["input"]["bw"], stem["input"]["bw"])
        self.assertEqual(logo["input"]["bc"], field)
        self.assertEqual(logo["inputFocus"]["bc"], ink)
        self.assertEqual(logo["trigger"]["h"], stem["trigger"]["h"])
        self.assertEqual(logo["trigger"]["bw"], "2px")
        self.assertEqual(logo["trigger"]["bc"], ink)
        for palette in ("junglestem", "logo"):
            with self.subTest(palette=palette):
                rest = measured[palette]["trigger"]
                focus = measured[palette]["triggerFocus"]
                self.assertEqual(rest["os"], "none")
                self.assertEqual(focus["os"], "solid")
                self.assertEqual(focus["ow"], "2px")
                self.assertEqual(focus["oc"], ink)
                self.assertEqual(focus["oo"], "2px")
                self.assertEqual(focus["bw"], rest["bw"])
                self.assertEqual(focus["bc"], rest["bc"])
        self.assertEqual(logo["save"]["radius"], "6px")
        self.assertEqual(logo["save"]["bg"], "rgb(21, 110, 245)")
        self.assertEqual(logo["font"], stem["font"])


class CheckboxGeometryTests(SimpleTestCase):
    """E13 checks are paint. A checked box keeps the unchecked box's size and baseline (#606)."""

    def test_checked_and_unchecked_boxes_share_one_baseline(self):
        chrome = which("google-chrome") or which("google-chrome-stable")
        if not chrome:
            self.skipTest("Chrome is required to measure rendered geometry")
        root = Path(__file__).resolve().parents[2]
        page = f"""<!doctype html>
<html data-palette="junglestem" data-theme="light">
<head>
<link rel="stylesheet" href="{(root / "apps/core/static/core/base.css").as_uri()}">
<link rel="stylesheet" href="{(root / "apps/core/static/core/shell.css").as_uri()}">
</head>
<body class="app-frame"><div class="app-signed-in"><aside class="shell-sidebar"></aside><main class="page">
<section class="collector-scheduler-settings"><form id="snapshot-schedule"><fieldset>
<legend>Capture health snapshot</legend>
<label class="shell-checkbox" data-day="daily"><input type="checkbox" checked> Daily</label>
<label class="shell-checkbox" data-day="mon"><input type="checkbox"> Monday</label>
<label class="shell-checkbox" data-day="tue"><input type="checkbox" checked> Tuesday</label>
<label class="shell-checkbox" data-day="wed"><input type="checkbox"> Wednesday</label>
<label class="shell-checkbox" data-day="thu"><input type="checkbox" checked> Thursday</label>
<label class="shell-checkbox" data-day="fri"><input type="checkbox"> Friday</label>
<label class="shell-checkbox" data-day="sat"><input type="checkbox"> Saturday</label>
<label class="shell-checkbox" data-day="sun"><input type="checkbox" checked> Sunday</label>
<label class="row">Time (America/New_York) <input id="snapshot-time" type="time" value="06:00"></label>
</fieldset></form></section>
<p id="other-group">
<label class="shell-checkbox" data-day="on"><input type="checkbox" checked> Alpha</label>
<label class="shell-checkbox" data-day="off"><input type="checkbox"> Beta</label>
</p>
</main></div>
<script>
function rect(el) {{
  const r = el.getBoundingClientRect();
  return {{x: r.x, y: r.y, w: r.width, h: r.height}};
}}
function textBottom(label) {{
  const text = [...label.childNodes].find((node) => node.nodeType === 3 && node.textContent.trim());
  const range = document.createRange();
  range.selectNodeContents(text);
  return range.getBoundingClientRect().bottom;
}}
function snapshot() {{
  const labels = [...document.querySelectorAll(".shell-checkbox")].map((label) => {{
    const input = label.querySelector("input");
    const box = getComputedStyle(input);
    const after = getComputedStyle(input, "::after");
    return {{
      day: label.dataset.day, checked: input.checked,
      label: rect(label), input: rect(input), text: textBottom(label),
      bw: box.borderTopWidth, pad: box.padding, bg: box.backgroundColor, bc: box.borderTopColor,
      afterPos: after.position, afterW: after.width, afterH: after.height, afterInk: after.borderLeftColor,
    }};
  }});
  return {{labels, time: rect(document.querySelector("#snapshot-time"))}};
}}
function run(theme) {{
  document.documentElement.setAttribute("data-theme", theme);
  const before = snapshot();
  for (const input of document.querySelectorAll(".shell-checkbox input")) input.checked = !input.checked;
  const toggled = snapshot();
  return {{before, toggled}};
}}
const pre = document.createElement("pre");
pre.id = "measure";
pre.textContent = JSON.stringify({{light: run("light"), dark: run("dark")}});
document.body.append(pre);
</script>
</body></html>"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checks.html"
            path.write_text(page)
            dump = subprocess.run(
                [chrome, "--headless", "--disable-gpu", "--no-sandbox", "--allow-file-access-from-files",
                 "--window-size=1280,800", "--virtual-time-budget=3000", "--dump-dom", path.as_uri()],
                check=True, capture_output=True, text=True,
            ).stdout
        start = dump.find('<pre id="measure">')
        self.assertGreater(start, 0, dump[-400:])
        measured = json.loads(dump[start + len('<pre id="measure">'):dump.find("</pre>", start)])
        days = ("daily", "mon", "tue", "wed", "thu", "fri", "sat", "sun")
        colors = {
            "light": {"fill": "rgb(24, 24, 25)", "mark": "rgb(248, 246, 240)"},
            "dark": {"fill": "rgb(248, 246, 240)", "mark": "rgb(24, 24, 25)"},
        }
        for theme, expect in colors.items():
            pack = measured[theme]
            row = [item for item in pack["before"]["labels"] if item["day"] in days]
            self.assertEqual(len(row), 8, theme)
            self.assertEqual({item["label"]["y"] for item in row}, {row[0]["label"]["y"]}, theme)
            self.assertEqual({item["input"]["y"] for item in row}, {row[0]["input"]["y"]}, theme)
            self.assertEqual({item["text"] for item in row}, {row[0]["text"]}, theme)
            other = [item for item in pack["before"]["labels"] if item["day"] in ("on", "off")]
            self.assertEqual({item["label"]["y"] for item in other}, {other[0]["label"]["y"]}, theme)
            self.assertEqual({item["input"]["y"] for item in other}, {other[0]["input"]["y"]}, theme)
            for item, flipped in zip(pack["before"]["labels"], pack["toggled"]["labels"]):
                self.assertNotEqual(item["checked"], flipped["checked"], item["day"])
                self.assertEqual(item["label"], flipped["label"], item["day"])
                self.assertEqual(item["input"], flipped["input"], item["day"])
                self.assertEqual(item["input"]["w"], 16, item["day"])
                self.assertEqual(item["input"]["h"], 16, item["day"])
                self.assertEqual(item["bw"], "1px", item["day"])
                self.assertEqual(item["pad"], "0px", item["day"])
                if item["checked"]:
                    self.assertEqual(item["bg"], expect["fill"], theme)
                    self.assertEqual(item["bc"], expect["fill"], theme)
                    self.assertEqual(item["afterPos"], "absolute", theme)
                    self.assertEqual(item["afterW"], "8px", theme)
                    self.assertEqual(item["afterH"], "4px", theme)
                    self.assertEqual(item["afterInk"], expect["mark"], theme)
                else:
                    self.assertEqual(item["bc"], "rgb(118, 118, 118)", theme)
                    self.assertEqual(item["afterPos"], "static", theme)
            self.assertEqual(pack["before"]["time"], pack["toggled"]["time"], theme)


class GuideBuildTests(TestCase):
    def test_a_broken_process_definition_contributes_no_steps(self):
        from apps.core.guides import steps_from_bpmn

        self.assertEqual(steps_from_bpmn("<not xml"), [])
        self.assertEqual(steps_from_bpmn("<bpmn:definitions xmlns:bpmn=\"http://www.omg.org/spec/BPMN/20100524/MODEL\"/>"), [])


class SkeletonBootTests(TestCase):
    def test_core_is_installed_as_the_shared_shell(self):
        self.assertEqual(apps.get_app_config("core").name, "apps.core")

    def test_healthz_reports_ok_and_touches_the_database(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_the_sign_in_surfaces_use_the_shared_card_not_the_header(self):
        # the suite login pattern (issue #40): Canopy's box, the branding sitting directly on the card, no header, no theme control
        for path in ("/login/", "/password/reset/", f"/{settings.BREAKGLASS_LOGIN_PATH}/login/"):
            html = self.client.get(path).content.decode()
            self.assertIn('class="login-page"', html, path)
            self.assertIn('<div class="login-card">', html, path)
            self.assertIn('class="login-logo logo-dark" src="/static/core/img/junglestem-logo.png"', html, path)  # the logo follows the card's theme
            self.assertIn('class="login-logo logo-light" src="/static/core/img/junglestem-logo-light.png"', html, path)
            self.assertNotIn('class="topbar"', html, path)
            self.assertNotIn("data-theme-option", html, path)  # no suite login screen has a theme toggle
            self.assertNotIn("AgoraTheme.set", html, path)
            self.assertEqual(html.count("<main"), 1, path)

    def test_the_login_box_is_moabs_and_the_strip_is_seamless(self):
        from django.contrib.staticfiles import finders

        css = open(finders.find("core/base.css")).read()
        card = re.search(r"\.login-card \{([^}]*)\}", css).group(1)
        self.assertIn("font-size:15px", card)  # Moab's card font (owner ruling, Dec 9, 2026, issue #72): the card's em lengths are px at 15
        self.assertIn("max-width:28em", card)  # Moab's width: 420px rendered with the border
        self.assertIn("padding:1.5em 2em 1.75em", card)  # and padding
        self.assertNotRegex(card, r"\d\s*rem\b")  # no rem on the card: it would not follow the card font
        self.assertIn("var(--login-edge)", card)  # the card has a defined edge against the bright wallpaper...
        self.assertIn("box-shadow", card)  # ...and a shadow
        self.assertIn("background:color-mix(in srgb, var(--login-card) 75%, transparent)", card)  # the surface is the suite recipe: 75% (owner ruling, Dec 10, 2026, issue #78, amended from 50%)...
        self.assertIn("backdrop-filter:blur(14px)", card)  # ...plus the 14px backdrop blur
        self.assertIn("-webkit-backdrop-filter:blur(14px)", card)
        self.assertNotRegex(card, r"(?<![-\w])opacity\s*:")  # ...as a translucent colour, never `opacity`, which would fade the contents too
        branding = re.search(r"\.login-branding \{([^}]*)\}", css).group(1)
        self.assertNotRegex(branding, r"\bborder\s*:")  # no border around the logo strip
        self.assertNotRegex(branding, r"\bbackground\s*:")  # and no colour of its own: it is the card's
        self.assertNotIn("border-radius", branding)

    def test_the_wallpaper_is_the_owners_hallstatt_photo_byte_for_byte(self):
        import hashlib

        from django.contrib.staticfiles import finders

        path = finders.find("core/img/agora-login-wallpaper-hallstatt.jpg")
        self.assertIsNotNone(path)
        self.assertEqual(hashlib.sha256(open(path, "rb").read()).hexdigest(), "2c1938fef7bdf60ce637236e22a17e411c825e7d06ac1f749bab6fe549595af8")
        self.assertIn('url("img/agora-login-wallpaper-hallstatt.jpg")', open(finders.find("core/base.css")).read())

    def test_profile_tiles_use_theme_tokens_and_the_menu_band_is_square(self):
        from django.contrib.staticfiles import finders

        css = open(finders.find("core/shell.css")).read()
        self.assertIn("--tenant-tile: var(--accent)", css)
        self.assertIn("--tenant-initial: var(--on-accent)", css)
        self.assertIn("--tenant-tile: oklch(from var(--accent) 46% c h)", css)
        self.assertIn("--user-tile-start: color-mix(in oklch, var(--accent)", css)
        self.assertIn("--user-tile-end: color-mix(in oklch, var(--accent)", css)
        self.assertIn("--user-initial: oklch(from var(--accent)", css)
        self.assertNotIn("#ddd8ff", css)
        self.assertNotIn("#d4ceff", css)
        tenant = re.search(r"\.shell-avatar-tenant \{([^}]*)\}", css).group(1)
        self.assertIn("background: var(--tenant-tile)", tenant)
        self.assertIn("color: var(--tenant-initial)", tenant)
        user = re.search(r"\.shell-avatar-user \{([^}]*)\}", css).group(1)
        self.assertIn("linear-gradient(155deg, var(--user-tile-start), var(--user-tile-end))", user)
        self.assertIn("color: var(--user-initial)", user)
        self.assertNotIn("#", user)
        card = re.search(r"\.shell-profile \{([^}]*)\}", css).group(1)
        self.assertIn("border-radius: var(--radius-card)", card)
        base = open(finders.find("core/base.css")).read()
        self.assertIn("--radius-card: var(--r-12)", base)
        self.assertIn("--r-12: 12px", base)
        self.assertIn("padding: 4px 0", card)
        self.assertIn("inset-inline: 8px", card)
        self.assertNotIn("328px", card)
        self.assertIsNone(re.search(r"\[data-collapsed\] \.shell-profile \{", css))
        self.assertNotIn("16rem", card)
        collapsed_identity = re.search(r"\[data-collapsed\] \.shell-identity \{([^}]*)\}", css).group(1)
        self.assertIn("flex-direction: column", collapsed_identity)
        self.assertIn("overflow-wrap: break-word", collapsed_identity)
        collapsed_label = re.search(
            r"\[data-collapsed\] \.shell-profile a span,\s*\[data-collapsed\] \.shell-profile button span \{([^}]*)\}",
            css,
        ).group(1)
        self.assertIn("white-space: nowrap", collapsed_label)
        self.assertIn("text-overflow: ellipsis", collapsed_label)
        self.assertNotIn("16rem", collapsed_identity)
        self.assertNotIn("16rem", collapsed_label)
        detail = re.search(r"\.shell-detail \{([^}]*)\}", css, re.S).group(1)
        self.assertIn("transform var(--side-card-motion)", detail)
        self.assertIn("display var(--side-card-motion) allow-discrete", detail)
        items = re.search(r"\.shell-profile a, \.shell-profile button \{([^}]*)\}", css).group(1)
        self.assertIn("border-radius: 0", items)
        band = re.search(r"\.shell-heading:has\(\.shell-account\[open\]\) \{([^}]*)\}", css).group(1)
        self.assertIn("background: var(--sel-bg)", band)
        self.assertNotIn("outline", band)
        self.assertNotIn("border", band)
        summary = re.search(r"\.shell-account summary \{([^}]*)\}", css).group(1)
        self.assertIn("border-radius: 0", summary)
        self.assertIn("border: 0", summary)
        self.assertIn("outline: none", re.search(r"\.shell-account summary:focus-visible \{([^}]*)\}", css).group(1))
        focused = re.search(
            r"\.shell-profile a:focus-visible, \.shell-profile button:focus-visible \{([^}]*)\}",
            css,
        ).group(1)
        self.assertIn("outline: none", focused)
        self.assertIn("background: var(--sel-bg)", focused)
        trigger = re.search(
            r"\.shell-heading:has\(\.shell-account\[open\] > summary:focus-visible\) \{([^}]*)\}",
            css,
        ).group(1)
        self.assertIn("color-mix(in srgb, var(--accent) 20%, var(--sel-bg))", trigger)
        self.assertNotIn("outline", trigger)

    def test_dismiss_glyphs_stay_bare_in_rest_hover_focus_and_active(self):
        from django.contrib.staticfiles import finders

        css = open(finders.find("core/shell.css")).read()
        bare = re.search(
            r"\.app-frame \.shell-dismiss,\s*\.app-signed-in \.abos-dropdown-close \{([^}]*)\}",
            css,
        ).group(1)
        self.assertIn("border: 0", bare)
        self.assertNotIn("outline", bare)
        self.assertIn("box-shadow: none", bare)
        self.assertIn("background: transparent", bare)
        self.assertIn("appearance: none", bare)
        self.assertIn("text-decoration: none", bare)
        glyphs = re.search(
            r"\.app-frame \.shell-dismiss:not\(\[data-policy-back\], \[data-shell-back\]\),\s*"
            r"\.app-signed-in \.abos-dropdown-close \{([^}]*)\}",
            css,
        ).group(1)
        self.assertIn("outline: none", glyphs)
        pointer = re.search(
            r"\.app-frame \.shell-dismiss:is\(:hover, :active\),\s*"
            r"\.app-signed-in \.abos-dropdown-close:is\(:hover, :active\) \{([^}]*)\}",
            css,
        ).group(1)
        self.assertIn("border: 0", pointer)
        self.assertIn("background: transparent", pointer)
        self.assertIn("box-shadow: none", pointer)
        self.assertIn("color: var(--accent)", pointer)
        self.assertNotIn("outline", pointer)
        states = re.search(
            r"\.app-frame \.shell-dismiss:not\(\[data-policy-back\], \[data-shell-back\]\):focus-visible,\s*"
            r"\.app-signed-in \.abos-dropdown-close:focus-visible \{([^}]*)\}",
            css,
        ).group(1)
        self.assertIn("border: 0", states)
        self.assertIn("outline: none", states)
        self.assertIn("box-shadow: none", states)
        self.assertIn("background: transparent", states)
        self.assertIn("color: var(--accent)", states)
        self.assertNotIn("outline-offset", states)

    def test_the_stack_instance_name_sits_under_the_product_name_and_is_optional(self):
        with self.settings(AGORA_INSTANCE_NAME="jungleSTEM"):
            html = self.client.get("/login/").content.decode()
        self.assertIn('<span class="login-instance">jungleSTEM</span>', html)
        self.assertLess(html.index('<span class="brand-name">Agora</span>'), html.index("login-instance"))
        with self.settings(AGORA_INSTANCE_NAME=""):
            self.assertNotIn("login-instance", self.client.get("/login/").content.decode())

    def test_the_root_requires_sign_in(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/login/"))

    def test_static_assets_resolve(self):
        from django.contrib.staticfiles import finders

        for name in (
            "core/base.css", "core/theme.js", "core/local-time.js", "core/shell.js", "core/dropdown.js", "core/vendor/htmx.min.js",
            "core/img/junglestem-logo.png", "core/img/junglestem-logo-light.png",
            "core/img/favicon-32.png", "core/img/apple-touch-icon.png", "core/img/agora-login-wallpaper-hallstatt.jpg",
        ):
            self.assertIsNotNone(finders.find(name), name)

class TimeStandardTests(SimpleTestCase):
    """UTC stored, viewer-local displayed."""

    def test_utc_time_tag_emits_utc_with_a_local_hook(self):
        # 14:30 at UTC-5 is 19:30 UTC; the server emits UTC whatever zone the value arrived in.
        eastern = dt_timezone(timedelta(hours=-5))
        value = datetime(2026, 12, 7, 14, 30, tzinfo=eastern)
        html = Template("{% load core_tags %}{% utc_time value %}").render(Context({"value": value}))
        self.assertEqual(html, '<time datetime="2026-12-07T19:30:00Z" data-local>Dec 7, 2026, 7:30 PM UTC</time>')

    def test_utc_time_tag_preserves_machine_facing_option_attributes(self):
        value = datetime(2026, 12, 25, 8, tzinfo=dt_timezone.utc)
        html = Template("{% load core_tags %}{% utc_time value option=True %}").render(Context({"value": value}))
        self.assertEqual(html, 'data-local="2026-12-25T08:00:00Z" data-local-fallback="Dec 25, 2026, 8:00 AM UTC"')

    def test_utc_time_tag_preserves_a_calendar_date(self):
        html = Template("{% load core_tags %}{% utc_time value %}").render(Context({"value": date(2027, 3, 7)}))
        self.assertEqual(html, '<time datetime="2027-03-07" data-local>Mar 7, 2027</time>')

    def test_utc_time_tag_refuses_naive_datetimes(self):
        with self.assertRaises(ValueError):
            Template("{% load core_tags %}{% utc_time value %}").render(Context({"value": datetime(2026, 12, 7)}))

    def test_utcnow_is_aware_utc(self):
        self.assertEqual(services.utcnow().utcoffset(), timedelta(0))

    def test_zone_of_falls_back_to_utc_and_never_assumes_a_deployment_zone(self):
        self.assertEqual(str(services.zone_of("America/Denver")), "America/Denver")
        for bad in (None, "", "Not/AZone", "x" * 200, "../etc"):
            self.assertEqual(str(services.zone_of(bad)), "UTC")


class BadgeWidthTests(SimpleTestCase):
    """Integration badges reserve every value their segments can show."""

    def render(self, badge, model=None, badge_id=""):
        return Template('{% include "core/labeled_value_badge.html" %}').render(
            Context({"badge": badge, "model": model, "badge_id": badge_id}),
        )

    def test_status_and_model_segments_reserve_every_value(self):
        names = ("Claude Sonnet 4.6", "Muse Wonder")
        muse = {
            "id": "meta/muse-wonder", "label": "Muse Wonder",
            "light_fill": "#F3E5F5", "light_ink": "#4A148C",
            "dark_fill": "#4A148C", "dark_ink": "#F3E5F5", "sizers": names,
        }
        neutral = {
            "id": "neutral", "label": "—",
            "light_fill": "#EEEEEE", "light_ink": "#424242",
            "dark_fill": "#424242", "dark_ink": "#EEEEEE", "sizers": names,
        }
        short = self.render(
            {"slug": "api", "label": "API", "value": "—", "tone": "neutral"}, muse,
        )
        long = self.render(
            {"label": "API", "value": "Connected", "tone": "positive"}, neutral,
        )
        for sample in ("Connected", "Partial", "Broken", "—", "86400s (manual)", *names):
            sizer = f'<span class="lv-badge-sizer" aria-hidden="true">{sample}</span>'
            self.assertIn(sizer, short)
            self.assertIn(sizer, long)
        self.assertIn('<span class="lv-badge-copy">—</span>', short)
        self.assertIn('<span class="lv-badge-copy">Muse Wonder</span>', short)
        self.assertIn('<span class="lv-badge-copy">Connected</span>', long)
        self.assertIn('aria-label="API | — | Muse Wonder"', short)
        self.assertIn('aria-label="API | Connected | —"', long)

    def test_list_cadence_keeps_the_health_tone_and_reserves_seconds(self):
        from apps.core.badges import cadence_status_badge

        health = {"slug": "api", "label": "API", "value": "Connected", "tone": "positive"}
        auto = cadence_status_badge(health, 1800, "auto")
        manual = cadence_status_badge(health, 60, "manual")
        missing = cadence_status_badge(health, None, "manual")
        self.assertEqual(auto["tone"], "positive")
        self.assertEqual(manual["tone"], "positive")
        self.assertEqual(auto["value"], "1800s (auto)")
        self.assertEqual(manual["value"], "60s (manual)")
        self.assertEqual(missing, {"slug": "cadence", "label": "API", "value": "—", "tone": "positive"})
        widest = '<span class="lv-badge-sizer" aria-hidden="true">86400s (manual)</span>'
        auto_html = self.render(auto)
        manual_html = self.render(manual)
        missing_html = self.render(missing)
        self.assertIn('<span class="lv-badge-copy">1800s (auto)</span>', auto_html)
        self.assertIn('data-cadence-mode="auto"', auto_html)
        self.assertIn('class="lv-badge lv-badge--positive"', auto_html)
        self.assertIn('data-cadence-mode="manual"', manual_html)
        self.assertIn(widest, auto_html)
        self.assertIn(widest, manual_html)
        self.assertIn(widest, missing_html)
        for word in ("Connected", "Partial", "Broken", "—"):
            reserved = f'<span class="lv-badge-sizer" aria-hidden="true">{word}</span>'
            self.assertIn(reserved, auto_html)
            self.assertIn(reserved, manual_html)
            self.assertIn(reserved, missing_html)
        self.assertNotIn('<span class="lv-badge-copy">Connected</span>', auto_html)
        self.assertIn('aria-label="API | 1800s (auto)"', auto_html)
        self.assertNotIn("data-cadence-mode", missing_html)
        self.assertNotIn("lv-badge-model", auto_html)

    def test_cadence_text_color_follows_the_mode(self):
        """Auto uses the standard text color. Manual uses warning ink. Both keep the health surface."""
        from apps.core.badges import cadence_status_badge

        chrome = which("google-chrome") or which("google-chrome-stable")
        if not chrome:
            self.skipTest("Chrome is required to measure rendered color")
        health = {"slug": "api", "label": "API", "value": "Connected", "tone": "positive"}
        auto = self.render(cadence_status_badge(health, 300, "auto"), badge_id="auto-badge")
        manual = self.render(cadence_status_badge(health, 60, "manual"), badge_id="manual-badge")
        root = Path(__file__).resolve().parents[2]
        page = """<!doctype html>
<html>
<head>
<link rel="stylesheet" href="BASE">
<link rel="stylesheet" href="SHELL">
</head>
<body>
<div class="app-frame app-signed-in">
AUTO
MANUAL
</div>
<script>
function paint(color) {
  const canvas = document.createElement("canvas");
  canvas.width = 1; canvas.height = 1;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#000";
  ctx.fillStyle = color;
  ctx.fillRect(0, 0, 1, 1);
  const [red, green, blue] = ctx.getImageData(0, 0, 1, 1).data;
  return [red, green, blue].join(",");
}
function read(token) {
  const probe = document.createElement("span");
  probe.style.color = token;
  document.querySelector(".app-signed-in").appendChild(probe);
  const color = getComputedStyle(probe).color;
  probe.remove();
  return paint(color);
}
function sample(id) {
  const badge = document.querySelector("#" + id);
  const value = badge.querySelector(".lv-badge-value");
  const label = badge.querySelector(".lv-badge-label");
  return {
    value: paint(getComputedStyle(value).color),
    valueBg: paint(getComputedStyle(value).backgroundColor),
    label: paint(getComputedStyle(label).color),
    badgeBg: paint(getComputedStyle(badge).backgroundColor),
  };
}
const pre = document.createElement("pre");
pre.id = "measure";
pre.textContent = JSON.stringify({
  auto: sample("auto-badge"),
  manual: sample("manual-badge"),
  text: read("var(--text)"),
  warn: read("var(--warn)"),
  ok: read("var(--ok)"),
  success: read("var(--success-surface)"),
});
document.body.append(pre);
</script>
</body></html>"""
        page = (
            page.replace("BASE", (root / "apps/core/static/core/base.css").as_uri())
            .replace("SHELL", (root / "apps/core/static/core/shell.css").as_uri())
            .replace("AUTO", auto)
            .replace("MANUAL", manual)
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cadence-ink.html"
            path.write_text(page)
            dump = subprocess.run(
                [chrome, "--headless", "--disable-gpu", "--no-sandbox", "--allow-file-access-from-files",
                 "--window-size=1280,800", "--virtual-time-budget=3000", "--dump-dom", path.as_uri()],
                check=True, capture_output=True, text=True,
            ).stdout
        start = dump.find('<pre id="measure">')
        self.assertGreater(start, 0, dump[-400:])
        measured = json.loads(dump[start + len('<pre id="measure">'):dump.find("</pre>", start)])
        self.assertEqual(measured["auto"]["value"], measured["text"])
        self.assertEqual(measured["manual"]["value"], measured["warn"])
        self.assertNotEqual(measured["auto"]["value"], measured["manual"]["value"])
        self.assertEqual(measured["auto"]["valueBg"], measured["success"])
        self.assertEqual(measured["manual"]["valueBg"], measured["success"])
        self.assertEqual(measured["auto"]["badgeBg"], measured["success"])
        self.assertEqual(measured["manual"]["badgeBg"], measured["success"])
        self.assertEqual(measured["auto"]["label"], measured["ok"])
        self.assertEqual(measured["manual"]["label"], measured["ok"])

    def test_beat_segment_reserves_the_widest_seconds_text(self):
        from apps.core.badges import CADENCE_VALUE_SIZER

        html = self.render({"slug": "beat", "label": "Beat", "value": "300s", "tone": "info"})
        pinned = self.render({"label": "Beat", "value": "60s", "tone": "warning"})
        widest = CADENCE_VALUE_SIZER
        sizer = f'<span class="lv-badge-sizer" aria-hidden="true">{widest}</span>'
        self.assertEqual(widest, "86400s (manual)")
        self.assertIn('<span class="lv-badge-copy">300s</span>', html)
        self.assertIn('<span class="lv-badge-copy">60s</span>', pinned)
        self.assertIn(sizer, html)
        self.assertIn(sizer, pinned)
        self.assertNotIn("lv-badge-model", html)

    def test_other_badges_keep_their_value_text(self):
        html = self.render({"slug": "mode", "label": "Mode", "value": "Shadow", "tone": "warning"})
        self.assertIn('<span class="lv-badge-label">Mode</span><span class="lv-badge-value">Shadow</span>', html)
        self.assertNotIn("lv-badge-sizer", html)

    def test_detail_stack_keeps_the_badge_at_its_intrinsic_width(self):
        """The detail stack is a column flex. List and detail share one outer width."""
        chrome = which("google-chrome") or which("google-chrome-stable")
        if not chrome:
            self.skipTest("Chrome is required to measure rendered geometry")
        names = ("Claude Sonnet 4.6", "Muse Wonder")
        model = {
            "id": "anthropic/claude-sonnet-4.6", "label": "Claude Sonnet 4.6",
            "light_fill": "#E8EAF6", "light_ink": "#1A237E",
            "dark_fill": "#1A237E", "dark_ink": "#E8EAF6", "sizers": names,
        }
        from apps.core.badges import cadence_status_badge

        health = {"slug": "api", "label": "API", "value": "Connected", "tone": "positive"}
        list_badge = self.render(cadence_status_badge(health, 300, "auto"), model, badge_id="list-badge")
        detail_badge = self.render(health, model, badge_id="detail-badge")
        root = Path(__file__).resolve().parents[2]
        page = """<!doctype html>
<html data-palette="junglestem">
<head>
<link rel="stylesheet" href="BASE">
<link rel="stylesheet" href="SHELL">
</head>
<body>
<div class="app-frame app-signed-in">
<aside class="shell-sidebar"></aside>
<main class="page">
<article class="list-card capture-card">
  <header class="list-heading">
    <h2>GitHub</h2>
    <div class="capture-card-actions">LIST_BADGE</div>
  </header>
</article>
<section id="partner-integration-detail" class="stack">
  <h1>GitHub</h1>
  DETAIL_BADGE
  <label>Department <select><option>Operations</option></select></label>
</section>
</main>
</div>
<script>
function width(el) { return el.getBoundingClientRect().width; }
function segments(badge) { return [...badge.children].map(width); }
const list = document.querySelector("#list-badge");
const detail = document.querySelector("#detail-badge");
const stack = document.querySelector("#partner-integration-detail");
const pre = document.createElement("pre");
pre.id = "measure";
pre.textContent = JSON.stringify({
  list: width(list),
  detail: width(detail),
  stack: width(stack),
  listSegments: segments(list),
  detailSegments: segments(detail),
  detailInStack: detail.parentElement === stack,
});
document.body.append(pre);
</script>
</body></html>"""
        page = (
            page.replace("BASE", (root / "apps/core/static/core/base.css").as_uri())
            .replace("SHELL", (root / "apps/core/static/core/shell.css").as_uri())
            .replace("LIST_BADGE", list_badge)
            .replace("DETAIL_BADGE", detail_badge)
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "badge-width.html"
            path.write_text(page)
            dump = subprocess.run(
                [chrome, "--headless", "--disable-gpu", "--no-sandbox", "--allow-file-access-from-files",
                 "--window-size=1280,800", "--virtual-time-budget=3000", "--dump-dom", path.as_uri()],
                check=True, capture_output=True, text=True,
            ).stdout
        start = dump.find('<pre id="measure">')
        self.assertGreater(start, 0, dump[-400:])
        payload = dump[start + len('<pre id="measure">'):dump.find("</pre>", start)]
        measured = json.loads(payload)
        self.assertIn('<span class="lv-badge-copy">300s (auto)</span>', list_badge)
        self.assertIn('<span class="lv-badge-copy">Connected</span>', detail_badge)
        self.assertNotIn('<span class="lv-badge-copy">Connected</span>', list_badge)
        self.assertNotIn('<span class="lv-badge-copy">300s</span>', detail_badge)
        self.assertIn('aria-label="API | 300s (auto) | Claude Sonnet 4.6"', list_badge)
        self.assertIn('aria-label="API | Connected | Claude Sonnet 4.6"', detail_badge)
        self.assertTrue(measured["detailInStack"])
        self.assertEqual(len(measured["listSegments"]), 3)
        self.assertEqual(len(measured["detailSegments"]), 3)
        for index in range(3):
            self.assertAlmostEqual(
                measured["listSegments"][index], measured["detailSegments"][index], delta=0.5,
            )
        self.assertAlmostEqual(measured["list"], measured["detail"], delta=1)
        # .stack caps the detail column at 26rem. Each badge stays as wide as its own segments.
        self.assertAlmostEqual(measured["stack"], 26 * 16, delta=1)
        self.assertAlmostEqual(measured["list"], sum(measured["listSegments"]), delta=1)
        self.assertAlmostEqual(measured["detail"], sum(measured["detailSegments"]), delta=1)
        self.assertLess(measured["detail"], measured["stack"] - 100)
        self.assertLess(measured["list"], measured["stack"] - 100)


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render viewer-local times")
class ViewerLocalTimeBrowserTests(SimpleTestCase):
    def test_health_poll_and_workflow_log_show_viewer_local_time(self):
        from playwright.sync_api import expect, sync_playwright

        instant = datetime(2026, 12, 25, 8, tzinfo=dt_timezone.utc)
        row = {"key": "square", "figures": [{"slug": "last-success", "when": instant}]}
        health = render_to_string("console/_health_figures_region.html", {"row": row})
        logs = render_to_string("console/_logs_data.html", {"entries": [{"at": instant}]})
        row["figures"][0]["when"] = instant + timedelta(minutes=1)
        refresh = render_to_string("console/_health_figures_region.html", {"row": row, "poll": True})

        scripts = Path(__file__).parent / "static" / "core"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page(locale="en-US", timezone_id="America/New_York")
                page.route("https://agora.test/health", lambda route: route.fulfill(body=refresh, content_type="text/html"))
                page.route("https://agora.test/", lambda route: route.fulfill(
                    body=f'<script>{(scripts / "vendor/htmx.min.js").read_text()}</script>'
                         f'<script>{(scripts / "local-time.js").read_text()}</script>'
                         f'<button hx-get="/health" hx-swap="none">Refresh</button>{health}{logs}',
                    content_type="text/html",
                ))
                page.goto("https://agora.test/")
                figure = page.locator("#capture-last-success-square time")
                expect(figure).to_have_text("Dec 25, 2026, 3:00 AM")
                expect(page.locator("table time")).to_have_text("Dec 25, 2026, 3:00 AM")
                page.get_by_role("button", name="Refresh").click()
                expect(figure).to_have_attribute("datetime", "2026-12-25T08:01:00Z")
                expect(figure).to_have_text("Dec 25, 2026, 3:01 AM")
            finally:
                browser.close()
