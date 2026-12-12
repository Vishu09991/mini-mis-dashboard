"""Bonus tests use invented labels, a synthetic ledger and an in-memory API response."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mis_dashboard.cli import main
from mis_dashboard.rules.compiler import load_rules
from mis_dashboard.rules.executor import HEADER, index_references, mentioned
from mis_dashboard.rules.schema import validate
import test_ingestion


def example():
    return {
        "sources": {
            "sap": {"date": "posting_date", "amount": "net_paise", "direction": {"sale":"in","purchase":"out"}},
            "tally": {"date": "voucher_date", "amount": "movement_paise", "direction": {"debit":"in","credit":"out"}},
            "bank": {"date": "txn_date", "amount": "movement_paise", "direction": {"credit":"in","debit":"out"}}},
        "blank_party_when": ["eq", "kind", "journal"],
        "categories": [{"when": ["eq","kind","sale"], "value":"Income"}], "fallback": "Other",
        "references": {"mode":"abbreviated","customer":"C/{number}","vendor":"{prefix}:{number}","separator":"|"},
        "flags": [{"when":["gte","amount_paise",10001], "value":"limit"}]}


class RuleTests(unittest.TestCase):
    def test_schema_rejects_invalid_and_conflicting_plans(self):
        for condition in (["eval", "kind", "value"], ["eq","amount_paise",1.0], ["gt","text",0],
                          ["eq","category","recursive"], ["all",["lt","amount_paise",5],["gte","amount_paise",5]],
                          ["all",["eq","source","sap"],["eq","source","bank"]]):
            plan = example()
            plan["categories"][0]["when"] = condition
            with self.subTest(condition=condition), self.assertRaises(ValueError):
                validate(plan)
        plan = example()
        plan["categories"].append(dict(plan["categories"][0], value="Conflicting"))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            validate(plan)
        plan = example()
        plan["references"]["vendor"] = "{number.__class__}"
        with self.assertRaisesRegex(ValueError, "template"):
            validate(plan)

    def test_compiler_request_cache_and_content_invalidation(self):
        plan = example()
        def response(request, timeout):
            messages = json.loads(request.data)["messages"]
            self.assertEqual(messages[-1], {"role":"user", "content":rules.read_text()})
            self.assertEqual(len(messages), 2)
            body = {"choices":[{"finish_reason":"stop","message":{"content":json.dumps(plan)}}]}
            return BytesIO(json.dumps(body).encode())
        with TemporaryDirectory() as tmp, patch.dict(os.environ, OPENAI_API_KEY="mock"), (
                patch("mis_dashboard.rules.compiler.urlopen", side_effect=response)) as network:
            folder = Path(tmp)
            rules = folder/"policy.md"
            rules.write_text("first rules")
            first = load_rules(rules, folder)
            self.assertEqual(first["plan"], plan)
            self.assertEqual(first, load_rules(rules, folder))
            rules.write_text("second rules")
            second = load_rules(rules, folder)
            self.assertNotEqual(first["rules_sha256"], second["rules_sha256"])
            self.assertEqual(network.call_count, 2)
            self.assertEqual(len(list((folder/".rule-cache").glob("*.json"))), 2)

    def test_invalid_api_plan_and_missing_credentials_fail_closed(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            folder = Path(tmp)
            rules = folder/"policy.md"
            rules.write_text("policy")
            with self.assertRaisesRegex(ValueError, "OPENAI_API_KEY"):
                load_rules(rules, folder)
            body = b'{"choices":[{"finish_reason":"stop","message":{"content":"{}"}}]}'
            with patch.dict(os.environ, OPENAI_API_KEY="mock"), (
                    patch("mis_dashboard.rules.compiler.urlopen", return_value=BytesIO(body))), self.assertRaises(ValueError):
                load_rules(rules, folder)
            self.assertEqual(list((folder/".rule-cache").glob("*.json")), [])

    def test_malformed_api_choice_reports_a_compilation_error(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, OPENAI_API_KEY="mock"):
            folder = Path(tmp)
            rules = folder/"new.md"
            rules.write_text("A new rule set")
            with patch("mis_dashboard.rules.compiler.urlopen", return_value=BytesIO(b'{"choices":[null]}')):
                with self.assertRaisesRegex(ValueError, "Invalid JSON response"):
                    load_rules(rules, folder)
            self.assertEqual(list((folder/".rule-cache").glob("*.json")), [])

    def test_only_mentioned_same_party_references_and_changed_format(self):
        settings = example()["references"]
        index = index_references({"AC/134/25-26","AC/135/25-26","XY/135/25-26"})
        def extract(text):
            return mentioned(text, index, settings, "vendor", bank_memo=text)[0]
        self.assertEqual(extract("Wire AC-135 and bill 134"), "AC:134|AC:135")
        self.assertEqual(extract("Wire 135"), "")
        self.assertEqual(extract("Wire OTHER/134/25-26"), "")
        self.assertEqual(extract("CHQ 134"), "")
        self.assertEqual(extract("Wire 134"), "AC:134")
        settings["mode"] = "full"
        self.assertEqual(extract("AC-135 and AC/134/25-26"), "AC:134")
        settings["mode"] = "none"
        self.assertEqual(extract("AC/134/25-26"), "")

    def test_changed_rules_reprocess_once_and_preserve_core(self):
        fixture = test_ingestion.IngestionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        output = fixture.root/"output"
        rules = fixture.root/"policy.md"
        rules.write_text("first")
        args = ["--input",str(fixture.input),"--output",str(output)]
        names = ("matches.csv", "exceptions.csv", "mis_summary.json")
        plan = example()
        def output_rows():
            with (output/"standard_records.csv").open(encoding="utf-8", newline="") as stream:
                reader = csv.DictReader(stream)
                self.assertEqual(reader.fieldnames, HEADER)
                rows = list(reader)
            keyed = {(r["source"],r["source_id"]):r for r in rows}
            self.assertEqual(len(rows), len(keyed))
            self.assertEqual(len(rows), 7)
            return keyed
        with redirect_stdout(StringIO()), patch("mis_dashboard.rules.compiler.compile_remote", return_value=plan) as api:
            self.assertEqual(main(args), 0)
            api.assert_not_called()
            self.assertFalse((output/"standard_records.csv").exists())
            core = [(output/name).read_bytes() for name in names]
            args.extend(["--rules",str(rules)])
            self.assertEqual(main(args), 0)
            first = output_rows()["sap","0001"]
            self.assertEqual((first["category"],first["amount"],first["flags"],first["reference"]),
                             ("Income","100.01","limit","C/001"))
            saved = (output/"standard_records.csv").read_bytes()
            self.assertEqual(main(args), 0)
            self.assertEqual((output/"standard_records.csv").read_bytes(), saved)
            self.assertEqual(api.call_count, 1)
            rules.write_text("revised")
            plan["categories"][0]["value"] = "Billing"
            plan["flags"][0]["when"][2] = 10002
            plan["flags"].append({"value":"new_label","when":["eq","category","Billing"]})
            self.assertEqual(main(args), 0)
            changed = output_rows()["sap","0001"]
            self.assertEqual((changed["category"], changed["flags"]), ("Billing","new_label"))
            self.assertEqual(core, [(output/name).read_bytes() for name in names])
