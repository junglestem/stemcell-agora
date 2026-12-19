"""Shared stat-strip + table-card presentation (E15/E16).

A page passes one table dict into ``core/stat_table.html``. The strip and the
card are that template; a page supplies its rows through ``rows_template``
and does not redraw the chrome.
"""


def count_label(count, singular):
    """``0 Events`` / ``1 Event`` — the table card's count header."""
    word = singular if count == 1 else f"{singular}s"
    return f"{count} {word}"


def sort_state(request, specs, *, default, default_dir, param="sort"):
    """Column headers for one table. ``specs`` is ``(key, label, first_dir)``.

    ``first_dir`` is the direction a header takes on its first click. A second
    click on the active header flips it. The query keys are ``param`` and
    ``dir`` (or ``<param>_dir`` when the page has more than one table).
    """
    keys = {key for key, _label, _first in specs}
    active = request.GET.get(param) or default
    if active not in keys:
        active = default
    dir_param = "dir" if param == "sort" else f"{param}_dir"
    direction = request.GET.get(dir_param) or default_dir
    if direction not in ("asc", "desc"):
        direction = default_dir
    columns = []
    for key, label, first in specs:
        nxt = ("asc" if direction == "desc" else "desc") if active == key else first
        query = request.GET.copy()
        query[param] = key
        query[dir_param] = nxt
        columns.append({
            "key": key,
            "label": label,
            "href": "?" + query.urlencode(),
            "aria_sort": ("ascending" if direction == "asc" else "descending") if active == key else "",
        })
    return columns, active, direction
