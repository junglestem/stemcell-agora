"""Read Meta profiles and insights using the assets assigned to a Business system user."""
import re
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from apps.commondata.collector.budget import note_secrets
from apps.commondata.collector.errors import BudgetExhausted, PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record, record_batch

from .common import require_credentials

TOKEN = "META_SYSTEM_USER_TOKEN"
GRAPH = "https://graph.facebook.com/v25.0"
PAGE_METRICS = (
    # Meta replaced Page impressions and unique impressions with these media measures.
    "page_media_view", "page_total_media_view_unique",
    "page_post_engagements", "page_total_actions", "page_follows", "page_daily_follows",
    "page_daily_follows_unique", "page_daily_unfollows_unique",
)
IG_TOTALS = (
    "views", "accounts_engaged", "total_interactions", "likes", "comments",
    "shares", "saves", "replies", "profile_views", "follows_and_unfollows",
    "profile_links_taps",
)
MEDIA_METRICS = {
    "FEED": ("reach", "views", "likes", "comments", "saved", "shares", "total_interactions"),
    "REELS": ("reach", "views", "likes", "comments", "saved", "shares", "total_interactions",
              "ig_reels_avg_watch_time", "ig_reels_video_view_total_time"),
    "STORY": ("reach", "views", "replies", "shares", "navigation", "total_interactions"),
}
METRIC_DATASETS = ("page_insight", "instagram_account_insight", "instagram_media_insight")
PROFILE_FIELDS = {
    "pages": (
        "id,name,username,about,category,category_list,description,fan_count,followers_count,"
        "is_published,link,website,location,phone,instagram_business_account"
        "{id,username,name,biography,website,followers_count,follows_count,media_count,profile_picture_url}"
    ),
    "ad_accounts": (
        "id,account_id,name,account_status,disable_reason,currency,timezone_id,timezone_name,"
        "timezone_offset_hours_utc,business_country_code,amount_spent,balance,spend_cap"
    ),
}
INSIGHT_DATASETS = (*METRIC_DATASETS, "ads_insight", "ads_conversion")
DATASETS = frozenset((
    *INSIGHT_DATASETS, "insight_failure", "page_profile", "ad_account_profile", "instagram_profile",
))
FAILURE_MARKERS = dict.fromkeys(INSIGHT_DATASETS, "insight_failure")
METRIC_NON_RESPONSES = {"meta_invalid_metric", "meta_story_viewer_threshold"}
THROTTLES = {4, 17, 32, 613, 80000, 80001, 80002, 80003, 80004, 80005}


class _BareBatchServerError(PollError):
    """A batched metric request received a 500 without a Graph error."""


def poll(credentials, settings, *, now, timeout, state_cursor, http):
    require_credentials(credentials, TOKEN)
    token = credentials[TOKEN]
    secrets = [token]
    page_tokens = {}
    pending = list((state_cursor or {}).get("pending", [
        {"edge": "pages", "path": "me/accounts", "params": {}},
        {"edge": "ad_accounts", "path": "me/adaccounts", "params": {}},
    ]))
    end = (state_cursor or {}).get("end", now.date().isoformat())
    error = (state_cursor or {}).get("error")
    split_recovered = bool((state_cursor or {}).get("split_recovered"))
    split_error = (state_cursor or {}).get("split_error")
    records = record_batch()
    while pending:
        task = pending[0]
        try:
            batch, children = _collect(http, token, secrets, page_tokens, task, end)
        except BudgetExhausted:
            if error:
                return Outcome(records, cursor={}, failed=True, error_class=error, secrets=secrets)
            return Outcome(records, cursor={"pending": pending, "end": end, "error": error,
                                            "split_recovered": split_recovered, "split_error": split_error},
                           partial=True, budget_limited=True, secrets=secrets)
        except PollError as exc:
            if exc.retry_after is not None:
                raise
            metrics = task["params"].get("metric", "").split(",")
            split_on_500 = isinstance(exc, _BareBatchServerError) and task["edge"] in METRIC_DATASETS
            if len(metrics) > 1 and (exc.error_class == "meta_invalid_metric" or split_on_500):
                # Keep the failure policy with each task across budget pauses and paging.
                split_task = {**task, "isolated_metric": True}
                split_recovered = False
                split_error = None
                pending[:1] = [{**split_task, "params": {**task["params"], "metric": metric}}
                               for metric in metrics]
                continue
            pending.pop(0)
            if exc.error_class not in METRIC_NON_RESPONSES:
                if exc.error_class != "meta_metric_refused" and not task.get("isolated_metric"):
                    error = exc.error_class
                account = task.get("account")
                params = task["params"]
                identity = ":".join(str(params.get(name, "")) for name in ("level", "metric", "since"))
                records.append(Record(
                    "insight_failure", f"{task['path']}:{identity}", state="failed", error_class=exc.error_class,
                    scope={"account": account} if account else {},
                ))
                if task.get("isolated_metric"):
                    split_error = exc.error_class
        else:
            records.extend(batch)
            pending[:1] = children
            if task.get("isolated_metric"):
                split_recovered = True
        if task.get("isolated_metric") and not (pending and pending[0].get("isolated_metric")):
            if split_error and not split_recovered:
                error = split_error
            split_recovered = False
            split_error = None
    return Outcome(records, cursor={}, failed=bool(error), error_class=error, secrets=secrets)


def _read(http, token, path, params):
    # Meta can report a quota error in an HTTP 400 response.
    response = http.request("GET", f"{GRAPH}/{path}", params=params,
                            headers={"Authorization": f"Bearer {token}"}, allow_redirects=False)

    if response.status_code != 200:
        http_error = status_error(response)
        try:
            body = response.json()
        except PollError:
            body = {}
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if code in THROTTLES:
            raise PollError("meta_throttled", retry_after=300)
        if http_error.retry_after is not None:
            raise http_error
        if "metric" in params:
            if code in (100, 3001):
                raise PollError("meta_invalid_metric")
            if code == 10 and "Not enough viewers for the media to show insights" in str(error.get("message", "")):
                raise PollError("meta_story_viewer_threshold")
            # Session and token errors affect all assets. Other Graph client refusals
            # on an insights request are recorded against the requested asset.
            if response.status_code in (400, 403) and isinstance(code, int) and code not in (102, 190):
                raise PollError("meta_metric_refused")
            if response.status_code == 500 and not error and "," in params["metric"]:
                raise _BareBatchServerError("HTTP_500")
        raise http_error
    body = response.json()
    if not isinstance(body, dict):
        raise PollError("invalid_response")
    return body


def _id(value, pattern=r"[0-9]+"):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise PollError("invalid_response")
    return value


def _next(task, payload):
    """Rebuild the next request on the pinned host without retaining a paging URL or token."""
    paging = payload.get("paging") or {}
    if not isinstance(paging, dict):
        raise PollError("invalid_response")
    next_url = paging.get("next")
    if not next_url:
        return []
    if not isinstance(next_url, str):
        raise PollError("invalid_response")
    try:
        query = parse_qs(urlsplit(next_url).query)
    except ValueError:
        raise PollError("invalid_response") from None
    params = {name: query[name][0] for name in ("after", "offset", "__after_id") if name in query}
    cursors = paging.get("cursors") or {}
    if not isinstance(cursors, dict):
        raise PollError("invalid_response")
    after = cursors.get("after")
    if isinstance(after, str) and after:
        params["after"] = after
    if not params and {"since", "until"} <= query.keys() and "since" in task["params"]:
        # Insights time paging links to adjacent windows. The sweep already schedules those.
        return []
    if not params or all(task["params"].get(name) == value for name, value in params.items()):
        raise PollError("invalid_response")
    return [{**task, "params": {**task["params"], **params}}]


def _job(edge, asset, account, params, suffix="insights", **extra):
    return {"edge": edge, "path": f"{asset}/{suffix}", "asset": asset,
            "account": account, "params": params, **extra}


def _windows(end, *, days, span):
    until = date.fromisoformat(end)
    start = until - timedelta(days=days)
    while start < until:
        stop = min(start + timedelta(days=span), until)
        yield {"since": _timestamp(start), "until": _timestamp(stop)}
        start = stop


def _timestamp(day):
    return int(datetime.combine(day, time.min, tzinfo=timezone.utc).timestamp())


def _page_jobs(row, end):
    page = _id(row.get("id"))
    for window in _windows(end, days=730, span=90):
        yield _job("page_insight", page, page, {
            "metric": ",".join(PAGE_METRICS), "period": "day", **window,
        }, page=page)
    linked = row.get("instagram_business_account")
    if linked:
        account = _id(linked.get("id") if isinstance(linked, dict) else None)
        today = date.fromisoformat(end)
        # Meta limits follower_count to the previous 30 completed days (inclusive).
        yield _job("instagram_account_insight", account, account, {
            "metric": "follower_count", "period": "day", "metric_type": "time_series",
            "since": _timestamp(today - timedelta(days=30)),
            "until": _timestamp(today) - 1,
        })
        for window in _windows(end, days=90, span=30):
            yield _job("instagram_account_insight", account, account, {
                "metric": "reach", "period": "day", "metric_type": "time_series", **window,
            })
            yield _job("instagram_account_insight", account, account, {
                "metric": ",".join(IG_TOTALS), "period": "day", "metric_type": "total_value", **window,
            })
        for edge in ("media", "stories"):
            yield _job("media", account, account, {"fields": "id,media_product_type,timestamp"}, suffix=edge)


def _ad_jobs(row):
    asset = _id(row.get("id"), r"act_[0-9]+")
    account = asset.removeprefix("act_")
    fields = "account_id,account_currency,date_start,date_stop,spend,impressions,reach,clicks,ctr,actions,conversions"
    for level, dimensions in (
        ("campaign", "campaign_id,campaign_name"),
        ("adset", "campaign_id,campaign_name,adset_id,adset_name"),
        ("ad", "campaign_id,campaign_name,adset_id,adset_name,ad_id,ad_name"),
    ):
        yield _job("ads_insight", asset, account, {
            "level": level, "fields": f"{fields},{dimensions}", "date_preset": "maximum",
            "time_increment": 1,
        })


def _collect(http, token, secrets, page_tokens, task, end):
    if page := task.get("page"):
        if page not in page_tokens:
            page_token = _read(http, token, page, {"fields": "access_token"}).get("access_token")
            if not isinstance(page_token, str) or not page_token:
                raise PollError("invalid_response")
            secrets.append(page_token)
            note_secrets(page_token)
            page_tokens[page] = page_token
        token = page_tokens[page]
    edge = task["edge"]
    params = task["params"]
    if edge in PROFILE_FIELDS:
        # Apply the current field selection to discovery tasks resumed from old cursors.
        params = {**params, "fields": PROFILE_FIELDS[edge]}
    payload = _read(http, token, task["path"], params)
    rows = payload.get("data")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PollError("invalid_response")
    following = _next(task, payload)
    records = []
    children = []
    for row in rows:
        if edge == "pages":
            children.extend(_page_jobs(row, end))
            page = row["id"]
            records.append(Record("page_profile", page, row, scope={"account": page}, snapshot=True))
            if linked := row.get("instagram_business_account"):
                account = linked["id"]
                records.append(Record("instagram_profile", account, linked,
                                      scope={"account": account}, snapshot=True))
        elif edge == "ad_accounts":
            children.extend(_ad_jobs(row))
            asset = row["id"]
            records.append(Record("ad_account_profile", asset, row,
                                  scope={"account": asset.removeprefix("act_")}, snapshot=True))
        elif edge == "media":
            media = _id(row.get("id"))
            product = row.get("media_product_type") or "FEED"
            metrics = MEDIA_METRICS.get(product, ("reach", "views"))
            children.append(_job("instagram_media_insight", media, task["account"],
                                     {"metric": ",".join(metrics)}, media_timestamp=row.get("timestamp")))
        elif edge == "ads_insight":
            records.extend(_ads_records(task, row))
        else:
            for dataset in METRIC_DATASETS:
                if edge == dataset:
                    records.extend(_metric_records(dataset, task, row))
    return records, children + following


def _metric_records(dataset, task, row):
    account = task["account"]
    asset = task["asset"]
    metric, period = row.get("name"), row.get("period")
    if not isinstance(metric, str) or not isinstance(period, str):
        raise PollError("invalid_response")
    points = row.get("values", [])
    since = None
    if "total_value" in row:
        total = row["total_value"]
        if not isinstance(total, dict):
            raise PollError("invalid_response")
        end = ""
        if "until" in task["params"]:
            since = datetime.fromtimestamp(task["params"]["since"], timezone.utc).date().isoformat()
            end = datetime.fromtimestamp(task["params"]["until"], timezone.utc).date().isoformat()
        points = [{"value": total.get("value"), "end_time": end}]
    if not isinstance(points, list) or any(not isinstance(point, dict) for point in points):
        raise PollError("invalid_response")
    for point in points:
        end = point.get("end_time", "")
        source = f"{asset}:{metric}:{period}:{end}"
        yield Record(dataset, source, {
            "account_id": account, "asset_id": asset, "metric": metric, "period": period,
            "start_date": since, "end_time": end, "value": point.get("value"),
            **({"media_timestamp": task["media_timestamp"]} if task.get("media_timestamp") else {}),
            "response": {**row, "values": [point]} if "values" in row else row,
        }, scope={"account": account}, snapshot=True)


def _ads_records(task, row):
    account = task["account"]
    level = task["params"]["level"]
    asset = _id(row.get(f"{level}_id"))
    if row.get("account_id") != account or not row.get("date_start"):
        raise PollError("invalid_response")
    source = f"{account}:{level}:{asset}:{row['date_start']}"
    payload = {**row, "level": level}
    yield Record("ads_insight", source, payload, scope={"account": account}, snapshot=True)
    for measure in ("actions", "conversions"):
        items = row.get(measure, [])
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise PollError("invalid_response")
        for item in items:
            action = item.get("action_type")
            if not isinstance(action, str) or not action:
                raise PollError("invalid_response")
            yield Record("ads_conversion", f"{source}:{measure}:{action}", {
                "account_id": account, "level": level, "campaign_id": row.get("campaign_id"),
                "adset_id": row.get("adset_id"), "ad_id": row.get("ad_id"),
                "date_start": row["date_start"], "date_stop": row.get("date_stop"),
                "measure": measure, **item,
            }, scope={"account": account}, snapshot=True)
