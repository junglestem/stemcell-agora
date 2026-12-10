import unittest

from relay.config import ConfigError, RelayConfig

GOOD = {
    "GRAPH_EMAIL_TENANT_ID": "t",
    "GRAPH_EMAIL_CLIENT_ID": "c",
    "GRAPH_EMAIL_CLIENT_SECRET": "s",
    "GRAPH_EMAIL_USER_ID": "notifications@acme.jstem.io",
    "RELAY_CREDENTIAL_AGORA": "a" * 32,
    "RELAY_CREDENTIAL_CANOPY": "c" * 32,
    "RELAY_CREDENTIAL_GRAFANA": "",
}


class ConfigTests(unittest.TestCase):
    def test_reads_graph_and_one_credential_per_enabled_identity(self):
        config = RelayConfig.from_env(GOOD)
        self.assertEqual(config.graph.user_id, "notifications@acme.jstem.io")
        self.assertEqual(set(config.credentials), {"agora", "canopy"})  # grafana is empty = disabled
        self.assertEqual((config.host, config.port), ("0.0.0.0", 10000))
        self.assertIsNone(config.allowlist)

    def test_a_new_identity_is_just_another_variable(self):
        config = RelayConfig.from_env({**GOOD, "RELAY_CREDENTIAL_MOAB": "m" * 32})
        self.assertIn("moab", config.credentials)

    def test_incomplete_graph_config_refuses_to_start_naming_the_variables(self):
        env = {k: v for k, v in GOOD.items() if k != "GRAPH_EMAIL_CLIENT_SECRET"}
        with self.assertRaisesRegex(ConfigError, "GRAPH_EMAIL_CLIENT_SECRET"):
            RelayConfig.from_env(env)

    def test_no_identity_refuses_to_start(self):
        env = {k: v for k, v in GOOD.items() if not k.startswith("RELAY_CREDENTIAL_")}
        with self.assertRaisesRegex(ConfigError, "No submission identity"):
            RelayConfig.from_env(env)

    def test_short_and_shared_credentials_are_refused_without_echoing_them(self):
        with self.assertRaises(ConfigError) as short:
            RelayConfig.from_env({**GOOD, "RELAY_CREDENTIAL_CANOPY": "hunter2"})
        self.assertNotIn("hunter2", str(short.exception))
        with self.assertRaisesRegex(ConfigError, "share one credential"):
            RelayConfig.from_env({**GOOD, "RELAY_CREDENTIAL_CANOPY": GOOD["RELAY_CREDENTIAL_AGORA"]})

    def test_tls_files_come_as_a_pair_and_allowlist_is_parsed(self):
        with self.assertRaisesRegex(ConfigError, "together"):
            RelayConfig.from_env({**GOOD, "RELAY_TLS_CERT_FILE": "/x.pem"})
        config = RelayConfig.from_env({**GOOD, "RELAY_EMAIL_ALLOWLIST": " A@x.io, b@x.io ", "PORT": "2525"})
        self.assertEqual(config.allowlist, frozenset({"a@x.io", "b@x.io"}))
        self.assertEqual(config.port, 2525)

    def test_secrets_do_not_appear_in_repr(self):
        text = repr(RelayConfig.from_env({**GOOD, "GRAPH_EMAIL_CLIENT_SECRET": "graph-secret-xyz"}))
        for secret in ("a" * 32, "c" * 32, "graph-secret-xyz"):
            self.assertNotIn(secret, text)
