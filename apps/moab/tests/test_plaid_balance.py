from datetime import datetime, timezone
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.moab import integrations
from apps.moab.read_models import staged
from apps.moab.scope import Scope


class PlaidBalanceTests(SimpleTestCase):
    def test_balance_without_a_bank_timestamp(self):
        captured = datetime(2026, 12, 30, tzinfo=timezone.utc)
        # Staged reads return selected payload paths as flat keys.
        payload = {
            "account_id": "checking-1",
            "name": "Checking",
            "type": "depository",
            "subtype": "checking",
            "balances.current": 120.50,
            "balances.available": 100.25,
            "balances.limit": None,
            "balances.iso_currency_code": "USD",
        }
        for key in ("plaid", "plaid_demo"):
            scope = Scope("owner", frozenset({"finance"}), integration_keys=frozenset({key}))
            with (
                self.subTest(integration=key),
                patch.object(staged, "connections", {"moab_ro": object()}),
                patch.object(staged, "integration_names", return_value={key: key}),
                patch.object(staged.shared, "moab_publication", return_value={"cadence_seconds": 300}),
                patch.object(staged, "_stored", return_value=[("checking-1", captured, captured, payload)]) as stored,
            ):
                result = integrations.get(key).read("balance", scope)

                stored.assert_called_once_with(key, "balance", scope, sorted(payload))
                self.assertEqual(result.rows, [{
                    "source_record": "checking-1",
                    "account_id": "checking-1",
                    "name": "Checking",
                    "type": "depository",
                    "subtype": "checking",
                    "current": 120.50,
                    "available": 100.25,
                    "limit": None,
                    "currency": "USD",
                    "signed_balance": 120.50,
                }])
