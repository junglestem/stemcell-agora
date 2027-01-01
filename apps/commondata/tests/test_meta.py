import json
from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db import connection
from django.test import TestCase

from apps.commondata.collector import vault
from apps.commondata.collector.errors import BudgetExhausted
from apps.commondata.collector.http import Http, Response
from apps.commondata.collector.pollers import REGISTRY, meta
from apps.commondata.collector.stage import stage_records
from apps.commondata.integration_labels import connection_label
from config.testkit import World


class MetaCollectorTests(TestCase):
    def setUp(self):
        self.world = World()
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())

    def test_parked_integration_resolves_only_a_sealed_credential(self):
        self.assertIs(REGISTRY["meta"], meta)
        environ = {vault.KEY_ENV: Fernet.generate_key().decode(), meta.TOKEN: "legacy-env-value"}
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT enabled, credential_env, settings::text, target_scope::text, rbac_domain
                FROM collector_integration WHERE integration_key = 'meta'
            """)
            self.assertEqual(cursor.fetchone(), (False, [meta.TOKEN], '{"META_ENVIRONMENT": null}', "{}", "sales_marketing"))
            self.assertEqual(vault.stored_credentials(cursor, "meta", [meta.TOKEN]), {})
        self.assertEqual(vault.resolve(connection, "meta", [meta.TOKEN], environ), {meta.TOKEN: ""})
        with patch.dict("os.environ", environ):
            call_command("backport_collector_credentials", "meta", database="default")
        with connection.cursor() as cursor:
            self.assertEqual(vault.stored_credentials(cursor, "meta", [meta.TOKEN]), {})
            cursor.execute("""
                INSERT INTO collector_credential (integration_key, name, ciphertext)
                VALUES ('meta', %s, %s)
            """, (meta.TOKEN, vault.cipher(environ).encrypt(b"sealed-test-value")))
        self.assertEqual(vault.resolve(connection, "meta", [meta.TOKEN], environ),
                         {meta.TOKEN: "sealed-test-value"})

    def test_connection_label_uses_the_standard_environment_setting(self):
        self.assertEqual(connection_label("meta", "Meta", {"META_ENVIRONMENT": "production"}), "Meta")
        self.assertEqual(connection_label("meta", "Meta", {"META_ENVIRONMENT": "sandbox"}), "Meta Demo")

    def test_discovery_pagination_resume_and_staging_ignore_read_scope(self):
        now = datetime(2026, 12, 29, tzinfo=UTC)
        requests = []
        system_token = "sample-system-credential"
        page_token = "sample-page-credential"

        page_profile = {
            "id": "111", "name": "Junglestem", "fan_count": 30, "followers_count": 30,
            "category": "Business", "is_published": True, "instagram_business_account": None,
        }
        instagram_profile = {"id": "333", "username": "example", "followers_count": 12, "media_count": 3}
        ad_profile = {
            "id": "act_444", "account_id": "444", "name": "Junglestem", "account_status": 1,
            "currency": "USD", "timezone_name": "America/New_York", "timezone_offset_hours_utc": -5,
        }

        def transport(method, url, *, params, headers, **kwargs):
            self.assertEqual(method, "GET")
            self.assertTrue(url.startswith(meta.GRAPH + "/"))
            self.assertNotIn("access_token", params)
            path = url.removeprefix(meta.GRAPH + "/")
            auth = page_token if path in {"111/insights", "222/insights"} else system_token
            self.assertEqual(headers["Authorization"], f"Bearer {auth}")
            requests.append((path, params))
            if path == "me/accounts":
                self.assertIn("fan_count,followers_count", params["fields"])
                self.assertIn("instagram_business_account{id,username", params["fields"])
                if not params.get("after"):
                    return respond([page_profile], next_cursor="page-two")
                return respond([{"id": "222", "instagram_business_account": instagram_profile}])
            if path in {"111", "222"}:
                return Response(200, json.dumps({"access_token": page_token}))
            if path in {"111/insights", "222/insights"}:
                self.assertIn("page_media_view", params["metric"])
                points = [{"value": 42, "end_time": "2026-12-28T08:00:00+0000"}]
                return respond([{"name": "page_media_view", "period": "day", "values": points}]
                               if params["until"] == int(now.timestamp()) else [])
            if path == "me/adaccounts":
                self.assertIn("account_status,disable_reason,currency,timezone_id,timezone_name", params["fields"])
                return respond([ad_profile])
            if path == "act_444/insights":
                self.assertEqual(params["date_preset"], "maximum")
                self.assertEqual(params["time_increment"], 1)
                level = params["level"]
                return respond([{
                    "account_id": "444", f"{level}_id": "555", "date_start": "2026-12-28",
                    "spend": "12.50", "impressions": "90", "clicks": "9", "ctr": "10",
                    "conversions": [{"action_type": "purchase", "value": "3"}],
                }])
            if path == "333/insights":
                if "follower_count" in params["metric"].split(","):
                    if (params["since"] < int((now - timedelta(days=30)).timestamp())
                            or params["until"] >= int(now.timestamp())):
                        return Response(400, json.dumps({"error": {"code": 100}}))
                    return respond([])
                if params["until"] != int(now.timestamp()) or params["metric_type"] != "total_value":
                    return respond([])
                return respond([{"name": "views", "period": "day", "total_value": {"value": 33}}])
            if path == "333/media":
                if not params.get("after"):
                    return respond([{"id": "666", "timestamp": "2026-12-28T00:00:00Z", "media_product_type": "REELS"}], next_cursor="media-two")
                return respond([{"id": "667", "timestamp": "2026-12-28T00:00:00Z", "media_product_type": "FEED"}])
            if path == "333/stories":
                return respond([{"id": "668", "timestamp": "2026-12-28T00:00:00Z", "media_product_type": "STORY"},
                                {"id": "669", "timestamp": "2026-12-28T00:00:00Z", "media_product_type": "STORY"}])
            if path == "669/insights":
                return Response(400, json.dumps({"error": {
                    "code": 10, "message": "(#10) Not enough viewers for the media to show insights",
                }}))
            self.assertIn(path, {"666/insights", "667/insights", "668/insights"})
            return respond([{"name": "reach", "period": "lifetime", "values": [{"value": 44}]}])

        def respond(data, next_cursor=None):
            body = {"data": data}
            if next_cursor:
                body["paging"] = {
                    "next": f"https://untrusted.example/next?access_token={system_token}&after={next_cursor}",
                    "cursors": {"after": next_cursor},
                }
            return Response(200, json.dumps(body))

        def limited(*args, **kwargs):
            if len(requests) == 12:
                raise BudgetExhausted("meta")
            return transport(*args, **kwargs)

        credentials = {meta.TOKEN: system_token}
        first = meta.poll(credentials, {}, now=now, timeout=30, state_cursor=None, http=Http(transport=limited))
        self.assertTrue(first.partial)
        self.assertTrue(first.budget_limited)
        cursor_json = json.dumps(first.cursor)
        for value in (system_token, page_token, "untrusted.example"):
            self.assertNotIn(value, cursor_json)
        outcome = meta.poll(credentials, {}, now=now, timeout=30, state_cursor=json.loads(cursor_json),
                            http=Http(transport=transport))
        self.assertFalse(outcome.failed)
        records = first.records + outcome.records
        follower_requests = [params for path, params in requests if path == "333/insights"
                             and "follower_count" in params["metric"].split(",")]
        self.assertEqual(follower_requests, [{
            "metric": "follower_count", "period": "day", "metric_type": "time_series",
            "since": int((now - timedelta(days=30)).timestamp()), "until": int(now.timestamp()) - 1,
        }])
        failures = [r for r in records if r.dataset == "insight_failure"]
        self.assertEqual([(r.error_class, r.scope) for r in failures],
                         [("meta_story_viewer_threshold", {"account": "333"})])
        self.assertEqual({r.scope["account"] for r in records if r.dataset == "page_insight"}, {"111", "222"})
        self.assertEqual({r.payload["level"] for r in records if r.dataset == "ads_insight"},
                         {"campaign", "adset", "ad"})
        self.assertEqual({r.payload["asset_id"] for r in records if r.dataset == "instagram_media_insight"},
                         {"666", "667", "668"})
        profiles = [r for r in records if r.dataset.endswith("_profile")]
        self.assertEqual([(r.dataset, r.source_record, r.payload) for r in profiles], [
            ("page_profile", "111", page_profile),
            ("page_profile", "222", {"id": "222", "instagram_business_account": instagram_profile}),
            ("instagram_profile", "333", instagram_profile),
            ("ad_account_profile", "act_444", ad_profile),
        ])
        with connection.cursor() as cursor:
            integration = {"key": "meta", "org_node_id": self.world.acme_root.pk,
                           "rbac_domain": "sales_marketing", "public": False, "target_scope": {"account": ["111"]}}
            cursor.execute("""
                UPDATE collector_integration SET target_scope = '{"account": ["111"]}'
                WHERE integration_key = 'meta'
            """)
            self.assertEqual(stage_records(cursor, integration, records, now), 16)
            cursor.execute("""
                SELECT e.dataset, array_agg(DISTINCT f.payload->>'account_id' ORDER BY f.payload->>'account_id')
                FROM facts_endpoint e JOIN facts_fact f ON f.endpoint_id = e.id
                WHERE e.integration_key = 'meta' GROUP BY e.dataset
            """)
            self.assertEqual(dict(cursor.fetchall()), {
                "page_insight": ["111", "222"], "ads_insight": ["444"], "ads_conversion": ["444"],
                "instagram_account_insight": ["333"], "instagram_media_insight": ["333"],
                "insight_failure": [None], "page_profile": [None], "instagram_profile": [None],
                "ad_account_profile": ["444"],
            })
            stage_records(cursor, integration, profiles, now + timedelta(minutes=5))
            page_profile["followers_count"] = 31
            later = now + timedelta(minutes=10)
            changed = meta.poll(credentials, {}, now=later, timeout=30, state_cursor=None,
                                http=Http(transport=transport))
            self.assertFalse(changed.failed)
            stage_records(cursor, integration, changed.records, later)
            cursor.execute("""
                SELECT f.marker, f.payload->>'followers_count'
                FROM facts_endpoint e JOIN facts_fact f ON f.endpoint_id = e.id
                WHERE e.integration_key = 'meta' AND e.dataset = 'page_profile' AND f.source_record = '111'
                ORDER BY f.observed_at
            """)
            self.assertEqual(cursor.fetchall(), [("", "30"), ("ditto", None), ("", "31")])

    def test_out_of_support_follower_count_in_resumed_sweep_is_recorded(self):
        now = datetime(2026, 12, 29, tzinfo=UTC)
        # A sweep started before the fix can still have an old window in its cursor.
        task = {
            "edge": "instagram_account_insight", "path": "333/insights",
            "asset": "333", "account": "333", "params": {
                "metric": "reach,follower_count", "period": "day", "metric_type": "time_series",
                "since": int((now - timedelta(days=60)).timestamp()),
                "until": int((now - timedelta(days=30)).timestamp()),
            },
        }
        metrics = []

        def transport(method, url, *, params, **kwargs):
            metrics.append(params["metric"])
            if "follower_count" in params["metric"].split(","):
                return Response(400, json.dumps({"error": {"code": 100}}))
            return Response(200, json.dumps({"data": []}))

        outcome = meta.poll({meta.TOKEN: "sample-system-credential"}, {}, now=now, timeout=30,
                            state_cursor={"pending": [task]}, http=Http(transport=transport))
        self.assertFalse(outcome.failed)
        self.assertIsNone(outcome.error_class)
        self.assertEqual(metrics, ["reach,follower_count", "reach", "follower_count"])
        self.assertEqual([(r.dataset, r.error_class, r.scope) for r in outcome.records],
                         [("insight_failure", "meta_invalid_metric", {"account": "333"})])

    def test_bare_batch_500_settles_successful_metrics_and_isolates_failures(self):
        now = datetime(2027, 1, 1, tzinfo=UTC)
        account = "107235338738231"
        batch = ",".join(meta.PAGE_METRICS)
        task = {
            "edge": "page_insight", "path": f"{account}/insights",
            "asset": account, "account": account, "params": {
                "metric": batch, "period": "day", "since": 1735689600, "until": 1736899200,
            },
        }

        for failed_metric in (None, "page_total_actions"):
            with self.subTest(failed_metric=failed_metric):
                requests = []

                def transport(method, url, *, params, **kwargs):
                    self.assertEqual(url, f"{meta.GRAPH}/{task['path']}")
                    metric = params["metric"]
                    self.assertEqual(params, {**task["params"], "metric": metric})
                    requests.append(metric)
                    if metric in (batch, failed_metric):
                        return Response(500)
                    return Response(200, json.dumps({"data": [{
                        "name": metric, "period": "day",
                        "values": [{"value": 42, "end_time": "2025-01-02T08:00:00+0000"}],
                    }]}))

                outcome = meta.poll(
                    {meta.TOKEN: "sample-system-credential"}, {}, now=now, timeout=30,
                    state_cursor={"pending": [task]}, http=Http(transport=transport),
                )
                self.assertEqual(requests, [batch, *meta.PAGE_METRICS])
                self.assertFalse(outcome.failed)
                self.assertIsNone(outcome.error_class)
                self.assertEqual(
                    [r.payload["metric"] for r in outcome.records
                     if r.dataset == "page_insight" and r.state == "settled"],
                    [metric for metric in meta.PAGE_METRICS if metric != failed_metric],
                )
                failures = [r for r in outcome.records if r.state == "failed"]
                self.assertEqual(
                    [(r.dataset, r.source_record, r.error_class, r.scope) for r in failures],
                    [("insight_failure", f"{task['path']}::{failed_metric}:1735689600",
                      "HTTP_500", {"account": account})] if failed_metric else [],
                )

    def test_split_that_recovers_no_metrics_fails_the_dataset(self):
        task = {
            "edge": "page_insight", "path": "111/insights", "asset": "111", "account": "111",
            "params": {"metric": ",".join(meta.PAGE_METRICS), "period": "day"},
        }
        outcome = meta.poll(
            {meta.TOKEN: "sample-system-credential"}, {}, now=datetime(2027, 1, 1, tzinfo=UTC),
            timeout=30, state_cursor={"pending": [task]},
            http=Http(transport=lambda *args, **kwargs: Response(500)),
        )
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.error_class, "HTTP_500")
        self.assertEqual(len(outcome.records), len(meta.PAGE_METRICS))
        self.assertTrue(all(record.dataset == "insight_failure" for record in outcome.records))

    def test_graph_metric_refusal_keeps_the_existing_failure_marker(self):
        now = datetime(2027, 1, 1, tzinfo=UTC)
        task = {
            "edge": "page_insight", "path": "111/insights", "asset": "111", "account": "111",
            "params": {"metric": "page_media_view,page_follows", "period": "day"},
        }
        requests = []

        def transport(method, url, *, params, **kwargs):
            requests.append(params["metric"])
            return Response(403, json.dumps({"error": {"code": 200}}))

        outcome = meta.poll({meta.TOKEN: "sample-system-credential"}, {}, now=now, timeout=30,
                            state_cursor={"pending": [task]}, http=Http(transport=transport))
        self.assertFalse(outcome.failed)
        self.assertEqual(requests, ["page_media_view,page_follows"])
        self.assertEqual(
            [(r.dataset, r.state, r.error_class, r.scope) for r in outcome.records],
            [("insight_failure", "failed", "meta_metric_refused", {"account": "111"})],
        )
