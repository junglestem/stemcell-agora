import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from apps.commondata.collector.pollers import REGISTRY, github
from apps.moab import integrations
from apps.moab.read_models import staged
from apps.moab.semantics import ossie, wiki_pack
from apps.moab.semantics.ossie import INTEGRATIONS, OssieError, catalog, coverage_problems, emit, loads

GITHUB = INTEGRATIONS / "github"
ALIGNMENTS = {
    ("repository", None): "https://schema.org/SoftwareSourceCode",
    ("repository", "name"): "https://schema.org/name",
    ("repository", "full_name"): "https://schema.org/identifier",
    ("repository", "description"): "https://schema.org/description",
    ("pull", "title"): "https://schema.org/name",
    ("pull", "created_at"): "https://schema.org/dateCreated",
}


def _skos(node):
    blocks = [block for block in node["nonportable_extensions"] if block["vendor_name"] == "SKOS"]
    return blocks[0]["data"] if len(blocks) == 1 else None


def _alignment_blocks(node):
    return [block for block in node["nonportable_extensions"] if block["vendor_name"] != "SKOS"]


def _alignment(node):
    blocks = _alignment_blocks(node)
    if not blocks:
        return ""
    return blocks[0]["data"]["term"]


def _vendor(node):
    blocks = _alignment_blocks(node)
    if not blocks:
        return ""
    return blocks[0]["vendor_name"]


def _alignment_vendor(alignment):
    if alignment.startswith("https://spec.edmcouncil.org/fibo/"):
        return "FIBO"
    if alignment.startswith("https://purl.org/dc/terms/"):
        return "Dublin Core"
    return "Schema.org"


class OssieEmitterTests(SimpleTestCase):
    def test_prepared_packs_supply_every_registered_field_description(self):
        demos = {"quickbooks": "quickbooks_demo", "plaid": "plaid_demo"}
        prepared = ossie.prepared_packs()
        self.assertIn("meta", prepared)
        self.assertIn("unifi_home", prepared)
        for key in prepared:
            compiled = {
                (entity["name"], field["name"]): field["description"]
                for entity in loads(emit(key))["datasets"]
                for field in entity["fields"]
            }
            for schema_key in (key, demos[key]) if key in demos else (key,):
                with self.subTest(integration=schema_key):
                    described = {
                        (entity["name"], field["name"]): field["description"]
                        for entity in integrations.get(schema_key).schema.describe()["entities"]
                        for field in entity["fields"]
                    }
                    self.assertEqual(described, compiled)
                    for (entity, name), description in described.items():
                        self.assertNotEqual(description, name.replace("_", " ").capitalize(),
                                            f"{schema_key}.{entity}.{name}")

    def test_registration_rejects_a_pack_missing_a_field_definition(self):
        pack = self._pack()
        page = pack / "wiki" / "repository.md"
        page.write_text(page.read_text().split("### private", 1)[0].rstrip() + "\n")
        surface = {"github": staged.CATALOG_SURFACES["github"]}
        with (
            patch.object(wiki_pack, "INTEGRATIONS", pack.parent),
            patch.object(staged, "CATALOG_SURFACES", surface),
            patch.dict(integrations._registered),
        ):
            with self.assertRaisesRegex(OssieError, r"github: repository\.md: field private is missing"):
                staged.register()

    def test_github_export_parses_and_maps_onto_the_read_catalog(self):
        text = emit("github")
        document = loads(text)
        self.assertEqual(document["version"], ossie.OSSIE_VERSION)
        self.assertEqual(document["name"], "github")
        info = catalog("github")
        self.assertEqual([item["name"] for item in document["datasets"]], list(info))
        index = (GITHUB / "wiki" / "index.md").read_text()
        self.assertIn("Bottom-up", index)
        self.assertIn("Top-down", index)
        self.assertIn("Schema.org", index)
        for dataset in document["datasets"]:
            expected = info[dataset["name"]]
            page = (GITHUB / "wiki" / f"{dataset['name']}.md").read_text()
            self.assertEqual(dataset["source"], f"staged.github.{expected['dataset']}")
            self.assertEqual(dataset["primary_key"], ["source_record"])
            self._term_matches(dataset, page, ALIGNMENTS[(dataset["name"], None)] if (dataset["name"], None) in ALIGNMENTS else "")
            got = {field["name"]: field for field in dataset["fields"]}
            self.assertEqual(list(got), list(expected["fields"]))
            for name, (datatype, path) in expected["fields"].items():
                field = got[name]
                self.assertEqual(field["datatype"], datatype)
                self.assertEqual(field["expression"], {"sql": path})
                self._term_matches(field, page, ALIGNMENTS.get((dataset["name"], name), ""))

    def test_command_prints_parseable_yaml(self):
        out = StringIO()
        call_command("emit_ossie", "github", stdout=out)
        self.assertEqual(loads(out.getvalue())["name"], "github")

    def test_command_writes_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github.yaml"
            call_command("emit_ossie", "github", output=str(path))
            self.assertEqual(loads(path.read_text())["name"], "github")

    def test_missing_dataset_page_names_the_page(self):
        pack = self._pack()
        (pack / "wiki" / "repository.md").unlink()
        with self.assertRaises(OssieError) as caught:
            emit("github", pack)
        self.assertIn("repository.md", str(caught.exception))

    def test_command_fails_loudly_when_a_page_is_missing(self):
        pack = self._pack()
        (pack / "wiki" / "repository.md").unlink()
        with patch.object(ossie, "INTEGRATIONS", pack.parent):
            with self.assertRaises(CommandError) as caught:
                call_command("emit_ossie", "github", stdout=StringIO())
        self.assertIn("repository.md", str(caught.exception))

    def test_unknown_field_and_missing_field_and_stray_page_fail(self):
        pack = self._pack()
        page = pack / "wiki" / "repository.md"
        page.write_text(page.read_text() + "\n### made_up\n\nInvented.\n\nPreferred label: made up\nSynonyms: invented field\n")
        with self.assertRaises(OssieError) as caught:
            emit("github", pack)
        self.assertIn("made_up", str(caught.exception))
        self.assertIn("not in the read catalog", str(caught.exception))

        pack = self._pack()
        page = pack / "wiki" / "repository.md"
        page.write_text(page.read_text().split("### private", 1)[0].rstrip() + "\n")
        with self.assertRaises(OssieError) as caught:
            emit("github", pack)
        self.assertIn("field private is missing", str(caught.exception))

        pack = self._pack()
        (pack / "wiki" / "gate.md").write_text("# gate\n\nStaged, and not in the read catalog.\n\nPreferred label: gate\nSynonyms: merge gate\n")
        with self.assertRaises(OssieError) as caught:
            emit("github", pack)
        self.assertIn("gate.md", str(caught.exception))

    def test_a_missing_preferred_label_fails(self):
        pack = self._pack()
        page = pack / "wiki" / "repository.md"
        page.write_text(page.read_text().replace("Preferred label: repository\n", "", 1))
        with self.assertRaises(OssieError) as caught:
            emit("github", pack)
        self.assertIn("repository.md: needs one Preferred label line", str(caught.exception))

    def test_a_blank_alignment_fails(self):
        pack = self._pack()
        page = pack / "wiki" / "repository.md"
        page.write_text(page.read_text().replace("Alignment: https://schema.org/name\n", "Alignment:\n", 1))
        with self.assertRaises(OssieError) as caught:
            emit("github", pack)
        self.assertIn("Alignment must be one https URL", str(caught.exception))

    def test_broader_and_narrower_export_only_when_the_wiki_states_them(self):
        real = loads(emit("github"))
        for dataset in real["datasets"]:
            self.assertNotIn("broader", _skos(dataset))
            self.assertNotIn("narrower", _skos(dataset))
            for field in dataset["fields"]:
                self.assertNotIn("broader", _skos(field))
                self.assertNotIn("narrower", _skos(field))
        pack = self._pack()
        page = pack / "wiki" / "pull.md"
        page.write_text(page.read_text().replace(
            "Synonyms: PR, change request\n",
            "Synonyms: PR, change request\nBroader: change proposal\nNarrower: draft pull request\n",
            1,
        ))
        document = loads(emit("github", pack))
        pull = next(item for item in document["datasets"] if item["name"] == "pull")
        self.assertEqual(_skos(pull)["broader"], ["change proposal"])
        self.assertEqual(_skos(pull)["narrower"], ["draft pull request"])
        repository = next(item for item in document["datasets"] if item["name"] == "repository")
        self.assertNotIn("broader", _skos(repository))

    def test_raw_pin_matches_the_collector_version(self):
        poller = Path(github.__file__).read_text()
        self.assertIn('"X-GitHub-Api-Version": "2022-11-28"', poller)
        pin = (GITHUB / "raw" / "PIN.txt").read_text()
        self.assertIn("API version: 2022-11-28", pin)
        self.assertIn("26817cbfa03e1800bb2f5b225023d5b60201b951", pin)
        names = [line.split("—", 1)[0].strip().lstrip("- ").strip() for line in pin.splitlines() if line.startswith("- ")]
        self.assertGreaterEqual(len(names), 7)
        for name in names:
            body = (GITHUB / "raw" / name).read_text()
            self.assertGreater(len(body), 200, name)

    def test_coverage_names_every_other_staged_integration(self):
        self.assertEqual(coverage_problems(set(REGISTRY)), [])
        problems = coverage_problems(set(REGISTRY) | {"brand_new"})
        self.assertIn("brand_new: no pack and no gap-list row", problems)

    def test_department_packs_map_onto_the_read_catalog(self):
        homes = {
            "godaddy": INTEGRATIONS / "operations" / "godaddy",
            "homeassistant": INTEGRATIONS / "operations" / "homeassistant",
            "porkbun": INTEGRATIONS / "operations" / "porkbun",
            "plaid": INTEGRATIONS / "finance" / "plaid",
            "grafana": INTEGRATIONS / "operations" / "grafana",
            "proxmox": INTEGRATIONS / "operations" / "proxmox",
            "quickbooks": INTEGRATIONS / "finance" / "quickbooks",
            "render": INTEGRATIONS / "operations" / "render",
            "square": INTEGRATIONS / "finance" / "square",
        }
        broader = {
            ("godaddy", "domain"): ["registered domain"],
            ("godaddy", "dns_record"): ["DNS record"],
            ("porkbun", "domain"): ["registered domain"],
            ("porkbun", "dns_record"): ["DNS record"],
            ("quickbooks", "billpayment"): ["business payment"],
            ("quickbooks", "customer"): ["customer profile"],
            ("quickbooks", "payment"): ["business payment"],
            ("square", "customer"): ["customer profile"],
            ("square", "payment"): ["business payment"],
        }
        dataset_alignment = {
            ("plaid", "account"): "https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Account",
            ("plaid", "transaction"): "https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/IndividualTransaction",
            ("homeassistant", "state"): "https://schema.org/PropertyValue",
        }
        plaid_fields = {
            ("plaid", "account", "current"): "https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance",
            ("plaid", "account", "available"): "https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance",
            ("plaid", "account", "currency"): "https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier",
            ("plaid", "transaction", "amount"): "https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount",
            ("plaid", "transaction", "currency"): "https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier",
        }
        prepared = ossie.prepared_packs()
        self.assertEqual(ossie.locate_pack("github"), INTEGRATIONS / "github")
        self.assertEqual(ossie.locate_pack("analytics"), INTEGRATIONS / "analytics")
        self.assertNotIn("operations", prepared)
        self.assertNotIn("finance", prepared)
        self.assertTrue((INTEGRATIONS / "operations" / "terms" / "registered-domain.md").is_file())
        self.assertTrue((INTEGRATIONS / "operations" / "terms" / "dns-record.md").is_file())
        self.assertTrue((INTEGRATIONS / "finance" / "terms" / "customer.md").is_file())
        self.assertTrue((INTEGRATIONS / "finance" / "terms" / "payment.md").is_file())
        for name, home in homes.items():
            self.assertIn(name, prepared)
            self.assertEqual(ossie.locate_pack(name), home)
            pin = (home / "raw" / "PIN.txt").read_text()
            self.assertIn("API version:", pin)
            document = loads(emit(name))
            info = catalog(name)
            self.assertEqual(document["name"], name)
            self.assertEqual([item["name"] for item in document["datasets"]], list(info))
            index = (home / "wiki" / "index.md").read_text()
            self.assertIn("Bottom-up", index)
            self.assertIn("Top-down", index)
            for dataset in document["datasets"]:
                expected = info[dataset["name"]]
                page = (home / "wiki" / f"{dataset['name']}.md").read_text()
                self.assertEqual(dataset["source"], f"staged.{name}.{expected['dataset']}")
                self.assertEqual(dataset["primary_key"], ["source_record"])
                self._term_matches(dataset, page, _alignment(dataset))
                self.assertEqual(_skos(dataset).get("broader"), broader.get((name, dataset["name"])))
                self.assertNotIn("narrower", _skos(dataset))
                pinned = dataset_alignment.get((name, dataset["name"]), "")
                if pinned:
                    self.assertEqual(_alignment(dataset), pinned)
                    self.assertEqual(_vendor(dataset), "FIBO" if name == "plaid" else "Schema.org")
                got = {field["name"]: field for field in dataset["fields"]}
                self.assertEqual(list(got), list(expected["fields"]))
                for field_name, (datatype, path) in expected["fields"].items():
                    field = got[field_name]
                    self.assertEqual(field["datatype"], datatype)
                    self.assertEqual(field["expression"], {"sql": path})
                    self._term_matches(field, page, _alignment(field))
                    self.assertNotIn("broader", _skos(field))
                    self.assertNotIn("narrower", _skos(field))
                    fibo = plaid_fields.get((name, dataset["name"], field_name), "")
                    if fibo:
                        self.assertEqual(_alignment(field), fibo)
                        self.assertEqual(_vendor(field), "FIBO")
                    if name == "quickbooks" and field_name == "updated":
                        self.assertEqual(_alignment(field), "https://purl.org/dc/terms/modified")
                        self.assertEqual(_vendor(field), "Dublin Core")

    def test_a_pack_outside_the_registry_fails_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "integrations"
            shutil.copytree(INTEGRATIONS, root)
            extra = root / "extra" / "wiki"
            extra.mkdir(parents=True)
            (extra / "index.md").write_text("# extra\n")
            with patch.object(ossie, "INTEGRATIONS", root), patch.object(ossie, "COVERAGE", root / "coverage.toml"):
                problems = coverage_problems(set(REGISTRY))
        self.assertIn("extra: pack is not a staged integration", problems)

    def test_parser_rejects_yaml_it_did_not_write(self):
        with self.assertRaises(OssieError):
            loads("version: 1\n")

    def _pack(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "github"
        shutil.copytree(GITHUB, dest)
        return dest

    def _term_matches(self, node, page, alignment):
        data = _skos(node)
        self.assertIsNotNone(data)
        self.assertTrue(data["prefLabel"])
        self.assertEqual(data["altLabel"], node["ai_context"]["synonyms"])
        self.assertGreaterEqual(len(data["altLabel"]), 1)
        self.assertNotIn(data["prefLabel"].casefold(), {item.casefold() for item in data["altLabel"]})
        self.assertIn(f"Preferred label: {data['prefLabel']}", page)
        self.assertEqual(_alignment(node), alignment)
        if alignment:
            self.assertIn(alignment, page)
            self.assertEqual(_vendor(node), _alignment_vendor(alignment))
            self.assertEqual(
                [block["vendor_name"] for block in node["nonportable_extensions"]],
                ["SKOS", _alignment_vendor(alignment)],
            )
        else:
            self.assertEqual([block["vendor_name"] for block in node["nonportable_extensions"]], ["SKOS"])
