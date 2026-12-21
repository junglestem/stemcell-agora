"""Worked prompts for an exact dashboard layout.

Each example is what a person types into Analytics, the OpenUI Lang that prompt
is written to produce, and why the registry lands it that way. The dataset is a
generic demo shape. It is not a tenant's data. `test_dashboard_examples` extracts
every Lang block from the rendered page and validates it against the live registry.
"""

DATASETS = {
    "orders": {
        "order_number": "string",
        "customer": "string",
        "status": "enum",
        "region": "string",
        "channel": "string",
        "ordered_on": "date",
        "amount": "decimal",
        "tax": "decimal",
        "note": "string",
        "owner": "string",
    },
}


def _lang(*lines: str) -> str:
    return "\n".join(lines) + "\n"


EXAMPLES = (
    {
        "id": "kpi-table",
        "goal": "A KPI strip of order totals over a table of the same orders.",
        "prompt": (
            "Build a dashboard from the orders dataset. Open with a Kpis strip: a Kpi labeled Orders that counts the rows, "
            "then a Kpi labeled Order amount that sums amount. Under that strip, one row with a full-width card titled Orders, "
            "and in the card a Table of orders. Put status first, then customer, ordered_on, and amount."
        ),
        "lang": _lang(
            'root = Dashboard([section])',
            'section = Section("", [strip, row])',
            "strip = Kpis([orders_count, order_amount])",
            'orders_count = Kpi("Orders", "orders", "count")',
            'order_amount = Kpi("Order amount", "orders", "sum", "amount")',
            "row = Row([orders_card])",
            'orders_card = Card("Orders", [orders_table], "full")',
            'orders_table = Table("orders", [status, customer, ordered, amount])',
            'status = Column("status", "Status", "badge")',
            'customer = Column("customer", "Customer", "primary")',
            'ordered = Column("ordered_on", "Ordered", "date")',
            'amount = Column("amount", "Amount", "number")',
        ),
        "why": (
            "The root is a Dashboard. The Section is board tier and opens with one Kpis strip, then a Row. "
            "Each Kpi reads orders: a count, and a sum of amount. The Table sits in a full-width Card under the strip, "
            "which is the board reading order. status is the decision column, so it is first. A Table's column cap is eight; this one uses four."
        ),
    },
    {
        "id": "chart-table",
        "goal": "A bar chart of amount by region beside the order table.",
        "prompt": (
            "Build a dashboard from the orders dataset. One row, two cards side by side, each half the row. "
            "On the left, a card titled Amount by region with a Bars chart: group by region, one series named Amount that sums amount, drawn vertical. "
            "On the right, a card titled Orders with a Table of the same orders dataset: region first, then customer, status, and amount."
        ),
        "lang": _lang(
            'root = Dashboard([section])',
            'section = Section("", [row])',
            "row = Row([region_card, orders_card])",
            'region_card = Card("Amount by region", [bars], "half")',
            'bars = Bars("orders", "region", [amount_series], null, "vertical")',
            'amount_series = Series("Amount", "sum", "amount")',
            'orders_card = Card("Orders", [orders_table], "half")',
            'orders_table = Table("orders", [region, customer, status, amount])',
            'region = Column("region", "Region", "primary")',
            'customer = Column("customer", "Customer")',
            'status = Column("status", "Status", "badge")',
            'amount = Column("amount", "Amount", "number")',
        ),
        "why": (
            "Bars and Table are board-tier visuals, each in its own Card. The two Cards share one Row at half and half, so the widths fill the row. "
            "The chart card is on the left and the table card is on the right, and both read orders. region is the Bars category and the table's first column."
        ),
    },
    {
        "id": "filter-bar",
        "goal": "A filter bar with a period and a status picker that re-cuts every widget.",
        "prompt": (
            "Build a dashboard from the orders dataset. Start with a FilterBar. First a PeriodPicker on ordered_on, labeled Period. "
            "Then a SelectFilter on status, labeled Status. Those filters re-cut every widget that reads orders. "
            "Under the bar, one section with a full-width card titled Orders and a Table: status, customer, ordered_on, and amount."
        ),
        "lang": _lang(
            "root = Dashboard([bar, section])",
            "bar = FilterBar([period, status_pick])",
            'period = PeriodPicker("orders", "ordered_on", "Period")',
            'status_pick = SelectFilter("orders", "status", "Status")',
            'section = Section("", [row])',
            "row = Row([orders_card])",
            'orders_card = Card("Orders", [orders_table], "full")',
            'orders_table = Table("orders", [status, customer, ordered, amount])',
            'status = Column("status", "Status", "badge")',
            'customer = Column("customer", "Customer", "primary")',
            'ordered = Column("ordered_on", "Ordered", "date")',
            'amount = Column("amount", "Amount", "number")',
        ),
        "why": (
            "FilterBar is the first child of the Dashboard, before the Section, which is the board grid rule. "
            "PeriodPicker narrows orders on the date field ordered_on, and SelectFilter narrows orders on status. "
            "Both are controls, and they are allowed because the Table reads the same orders dataset, so a choice re-cuts that table."
        ),
    },
    {
        "id": "multi-section",
        "goal": "Two sections: a hero order count, then amount over time and the order table.",
        "prompt": (
            "Build a dashboard from the orders dataset with two sections. The first section is titled Orders and holds only a Kpis strip "
            "with one hero tile, Orders, counting the rows. The second section is titled By region. "
            "Its first row is a full-width card titled Amount over time with a TimeSeries of orders by ordered_on, "
            "one series named Amount that sums amount, drawn as a line. "
            "Its next row is a full-width card titled Orders with a Table: region, customer, status, and amount."
        ),
        "lang": _lang(
            "root = Dashboard([orders_section, region_section])",
            'orders_section = Section("Orders", [strip])',
            "strip = Kpis([orders_count])",
            'orders_count = Kpi("Orders", "orders", "count")',
            'region_section = Section("By region", [chart_row, table_row])',
            "chart_row = Row([chart_card])",
            'chart_card = Card("Amount over time", [chart], "full")',
            'chart = TimeSeries("orders", "ordered_on", [amount_series], "line")',
            'amount_series = Series("Amount", "sum", "amount")',
            "table_row = Row([orders_card])",
            'orders_card = Card("Orders", [orders_table], "full")',
            'orders_table = Table("orders", [region, customer, status, amount])',
            'region = Column("region", "Region", "primary")',
            'customer = Column("customer", "Customer")',
            'status = Column("status", "Status", "badge")',
            'amount = Column("amount", "Amount", "number")',
        ),
        "why": (
            "The board has two Sections, inside the board's section cap. The first section is the hero: one Kpis strip with a single Orders tile. "
            "The second section's first Row is a TimeSeries card, and its next Row is the Table. "
            "The table row comes after the chart row, which is the board reading order. Every widget reads orders."
        ),
    },
    {
        "id": "leaderboard-donut",
        "goal": "A customer leaderboard beside a donut of orders by status.",
        "prompt": (
            "Build a dashboard from the orders dataset. One row, two half-width cards. "
            "On the left, a card titled Top customers with a Leaderboard: group by customer, sum amount. "
            "On the right, a card titled Orders by status with a Donut: group by status, count the rows, and label the center Orders."
        ),
        "lang": _lang(
            'root = Dashboard([section])',
            'section = Section("", [row])',
            "row = Row([rank_card, share_card])",
            'rank_card = Card("Top customers", [ranking], "half")',
            'ranking = Leaderboard("orders", "customer", "sum", "amount")',
            'share_card = Card("Orders by status", [ring], "half")',
            'ring = Donut("orders", "status", "count", null, null, "Orders")',
        ),
        "why": (
            "Leaderboard and Donut are board-tier visuals in one Row, half and half, so the widths fill the row. "
            "The Leaderboard ranks customer by the sum of amount. The Donut counts orders by status, which is the parts of one whole, and only while those parts stay few."
        ),
    },
    {
        "id": "column-cap",
        "goal": "Every order field in one table, adapted to the table's column cap.",
        "prompt": (
            "Build a dashboard from the orders dataset. Put one full-width card titled Orders on the board, with a Table of orders. "
            "A table shows at most eight columns, so leave note and owner off. "
            "Decision column first: status, then customer, region, channel, ordered_on, order_number, amount, and tax."
        ),
        "lang": _lang(
            'root = Dashboard([section])',
            'section = Section("", [row])',
            "row = Row([orders_card])",
            'orders_card = Card("Orders", [orders_table], "full")',
            'orders_table = Table("orders", [status, customer, region, channel, ordered, number, amount, tax])',
            'status = Column("status", "Status", "badge")',
            'customer = Column("customer", "Customer", "primary")',
            'region = Column("region", "Region")',
            'channel = Column("channel", "Channel")',
            'ordered = Column("ordered_on", "Ordered", "date")',
            'number = Column("order_number", "Order")',
            'amount = Column("amount", "Amount", "number")',
            'tax = Column("tax", "Tax", "number")',
        ),
        "why": (
            "A Table's composition cap is eight columns, so the table stays readable. The orders dataset also has note and owner. "
            "Naming those would exceed the cap, and the server would reject the Lang and ask for it again. "
            "This prompt keeps eight columns and puts status, the decision column, first. The tier is board."
        ),
    },
)
