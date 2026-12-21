"""Worked prompts for an exact dashboard layout on this deployment's Websites schema.

Each example is what a person types into Analytics with Websites selected and Smart
Board off, the OpenUI Lang that prompt is written to produce, and why the registry
lands it that way. The query id is the entity name. `queries` is the read the Lang
binds, checked by `test_dashboard_examples` through the same generation path Analytics
uses. No tenant rows are in an example.
"""


def _lang(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _query(entity: str, *fields: str) -> dict:
    return {"id": entity, "entity": entity, "select": list(fields), "where": [], "order_by": [], "limit": 100}


_STATUS = ("state", "site", "latency_ms", "status_code")


EXAMPLES = (
    {
        "id": "kpi-table",
        "goal": "A KPI strip of site counts over a table of the same probe rows.",
        "prompt": (
            "Build a dashboard from the Websites http_status entity. Name the query http_status. "
            "Open with a Kpis strip: a Kpi labeled Sites that counts the rows, then a Kpi labeled Latency that sums latency_ms. "
            "Under that strip, one row with a full-width card titled Sites, and in the card a Table of http_status. "
            "Put state first, then site, latency_ms, and status_code."
        ),
        "query": _query("http_status", *_STATUS),
        "lang": _lang(
            "root = Dashboard([section])",
            'section = Section("", [strip, row])',
            "strip = Kpis([site_count, latency_sum])",
            'site_count = Kpi("Sites", "http_status", "count")',
            'latency_sum = Kpi("Latency", "http_status", "sum", "latency_ms")',
            "row = Row([sites_card])",
            'sites_card = Card("Sites", [sites_table], "full")',
            'sites_table = Table("http_status", [state, site, latency, code])',
            'state = Column("state", "State", "badge")',
            'site = Column("site", "Site", "primary")',
            'latency = Column("latency_ms", "Latency", "number")',
            'code = Column("status_code", "Status")',
        ),
        "why": (
            "The root is a Dashboard. The Section is board tier and opens with one Kpis strip, then a Row. "
            "Each Kpi reads http_status: a count, and a sum of latency_ms. The Table sits in a full-width Card under the strip, "
            "which is the board reading order. state is the decision column, so it is first. A Table's column cap is eight; this one uses four."
        ),
    },
    {
        "id": "chart-table",
        "goal": "A bar chart of latency by site beside the probe table.",
        "prompt": (
            "Build a dashboard from the Websites http_status entity. Name the query http_status. "
            "One row, two cards side by side, each half the row. "
            "On the left, a card titled Latency by site with a Bars chart: group by site, one series named Latency that sums latency_ms, drawn vertical. "
            "On the right, a card titled Sites with a Table of the same http_status query: site first, then state, latency_ms, and status_code."
        ),
        "query": _query("http_status", *_STATUS),
        "lang": _lang(
            "root = Dashboard([section])",
            'section = Section("", [row])',
            "row = Row([site_card, sites_card])",
            'site_card = Card("Latency by site", [bars], "half")',
            'bars = Bars("http_status", "site", [latency_series], null, "vertical")',
            'latency_series = Series("Latency", "sum", "latency_ms")',
            'sites_card = Card("Sites", [sites_table], "half")',
            'sites_table = Table("http_status", [site, state, latency, code])',
            'site = Column("site", "Site", "primary")',
            'state = Column("state", "State", "badge")',
            'latency = Column("latency_ms", "Latency", "number")',
            'code = Column("status_code", "Status")',
        ),
        "why": (
            "Bars and Table are board-tier visuals, each in its own Card. The two Cards share one Row at half and half, so the widths fill the row. "
            "The chart card is on the left and the table card is on the right, and both read http_status. site is the Bars category and the table's first column."
        ),
    },
    {
        "id": "filter-bar",
        "goal": "A filter bar with a state picker that re-cuts every widget.",
        "prompt": (
            "Build a dashboard from the Websites http_status entity. Name the query http_status. "
            "Start with a FilterBar. Put a SelectFilter on state, labeled State. That filter re-cuts every widget that reads http_status. "
            "Do not add a period picker: http_status has no date field. "
            "Under the bar, one section with a full-width card titled Sites and a Table: state, site, latency_ms, and status_code."
        ),
        "query": _query("http_status", *_STATUS),
        "lang": _lang(
            "root = Dashboard([bar, section])",
            "bar = FilterBar([state_pick])",
            'state_pick = SelectFilter("http_status", "state", "State")',
            'section = Section("", [row])',
            "row = Row([sites_card])",
            'sites_card = Card("Sites", [sites_table], "full")',
            'sites_table = Table("http_status", [state, site, latency, code])',
            'state = Column("state", "State", "badge")',
            'site = Column("site", "Site", "primary")',
            'latency = Column("latency_ms", "Latency", "number")',
            'code = Column("status_code", "Status")',
        ),
        "why": (
            "FilterBar is the first child of the Dashboard, before the Section, which is the board grid rule. "
            "SelectFilter narrows http_status on state. It is a control, and it is allowed because the Table reads the same http_status query, so a choice re-cuts that table. "
            "A PeriodPicker binds a date field. This deployment's Websites schema does not declare one, so the prompt does not ask for one."
        ),
    },
    {
        "id": "multi-section",
        "goal": "Two sections: a hero site count, then latency by site and the probe table.",
        "prompt": (
            "Build a dashboard from the Websites http_status entity. Name the query http_status. Two sections. "
            "The first, titled Sites, holds only a Kpis strip with one hero tile, Sites, counting the rows. "
            "The second, titled Latency, opens with a full-width card titled Latency by site: Bars grouped by site, "
            "one series named Latency that sums latency_ms, drawn vertical. "
            "Its next row is a full-width card titled Sites with a Table: site, state, latency_ms, and status_code."
        ),
        "query": _query("http_status", *_STATUS),
        "lang": _lang(
            "root = Dashboard([sites_section, latency_section])",
            'sites_section = Section("Sites", [strip])',
            "strip = Kpis([site_count])",
            'site_count = Kpi("Sites", "http_status", "count")',
            'latency_section = Section("Latency", [chart_row, table_row])',
            "chart_row = Row([chart_card])",
            'chart_card = Card("Latency by site", [bars], "full")',
            'bars = Bars("http_status", "site", [latency_series], null, "vertical")',
            'latency_series = Series("Latency", "sum", "latency_ms")',
            "table_row = Row([sites_card])",
            'sites_card = Card("Sites", [sites_table], "full")',
            'sites_table = Table("http_status", [site, state, latency, code])',
            'site = Column("site", "Site", "primary")',
            'state = Column("state", "State", "badge")',
            'latency = Column("latency_ms", "Latency", "number")',
            'code = Column("status_code", "Status")',
        ),
        "why": (
            "The board has two Sections, inside the board's section cap. The first section is the hero: one Kpis strip with a single Sites tile. "
            "The second section's first Row is a Bars card, and its next Row is the Table. "
            "A TimeSeries groups a date field. This entity has none, so the comparison is Bars. Every widget reads http_status."
        ),
    },
    {
        "id": "leaderboard-donut",
        "goal": "A site leaderboard beside a donut of probes by state.",
        "prompt": (
            "Build a dashboard from the Websites http_status entity. Name the query http_status. One row, two half-width cards. "
            "On the left, a card titled Slowest sites with a Leaderboard: group by site, sum latency_ms. "
            "On the right, a card titled Sites by state with a Donut: group by state, count the rows, and label the center Sites."
        ),
        "query": _query("http_status", "site", "state", "latency_ms"),
        "lang": _lang(
            "root = Dashboard([section])",
            'section = Section("", [row])',
            "row = Row([rank_card, share_card])",
            'rank_card = Card("Slowest sites", [ranking], "half")',
            'ranking = Leaderboard("http_status", "site", "sum", "latency_ms")',
            'share_card = Card("Sites by state", [ring], "half")',
            'ring = Donut("http_status", "state", "count", null, null, "Sites")',
        ),
        "why": (
            "Leaderboard and Donut are board-tier visuals in one Row, half and half, so the widths fill the row. "
            "The Leaderboard ranks site by the sum of latency_ms. The Donut counts http_status rows by state, which is the parts of one whole, and only while those parts stay few."
        ),
    },
    {
        "id": "column-cap",
        "goal": "Every verdict field in one table, adapted to the table's column cap.",
        "prompt": (
            "Build a dashboard from the Websites verdict entity. Name the query verdict. "
            "Put one full-width card titled Verdicts on the board, with a Table of verdict. "
            "A table shows at most eight columns, so leave app_state off. "
            "Decision column first: state, then site, failing_level, latency_ms, disagreement, dns_state, tls_state, and http_state."
        ),
        "query": _query(
            "verdict",
            "state", "site", "failing_level", "latency_ms", "disagreement", "dns_state", "tls_state", "http_state",
        ),
        "lang": _lang(
            "root = Dashboard([section])",
            'section = Section("", [row])',
            "row = Row([verdict_card])",
            'verdict_card = Card("Verdicts", [verdict_table], "full")',
            'verdict_table = Table("verdict", [state, site, failing, latency, disagreement, dns, tls, http])',
            'state = Column("state", "State", "badge")',
            'site = Column("site", "Site", "primary")',
            'failing = Column("failing_level", "Failing")',
            'latency = Column("latency_ms", "Latency", "number")',
            'disagreement = Column("disagreement", "Disagreement")',
            'dns = Column("dns_state", "Dns")',
            'tls = Column("tls_state", "Tls")',
            'http = Column("http_state", "Http")',
        ),
        "why": (
            "A Table's composition cap is eight columns, so the table stays readable. The verdict entity also has app_state. "
            "Naming it would exceed the cap, and the server would reject the Lang and ask for it again. "
            "This prompt keeps eight columns and puts state, the decision column, first. The tier is board."
        ),
    },
)
