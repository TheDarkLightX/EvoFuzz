from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from itertools import combinations, product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks import finite_conformance as fixtures
from evofuzz import config, engine, protocol
from evofuzz.cli import main
from evofuzz.conformance import partition


def case(actions, states, readouts):
    return {
        "actions": actions,
        "case_id": protocol.digest(actions),
        "result": {"outcome": "pass", "target": {"transport": "ok", "value": {
            "schema": "evofuzz/observation/1",
            "status": "pass",
            "states": states,
            "observation": {"conformance": readouts},
        }}},
    }


def fixture_spec(raw):
    return {
        "schema": "evofuzz/conformance-model/1",
        "initial": "0",
        "actions": list(raw.controls),
        "states": {str(state): {"readout": display, "next": [str(t) for t in row]}
                   for state, (display, row) in enumerate(zip(raw.display, raw.successors))},
    }


class PartitionTests(unittest.TestCase):
    def test_every_three_state_table_matches_pair_distinguishability(self):
        states = range(3)
        pairs = tuple(combinations(states, 2))
        for targets in product(states, repeat=6):
            rows = {s: targets[2 * s:2 * s + 2] for s in states}
            for readouts in product(range(2), repeat=3):
                unequal = {(a, b) for a, b in pairs if readouts[a] != readouts[b]}
                while True:
                    next_unequal = unequal | {
                        (a, b) for a, b in pairs
                        if any(tuple(sorted((x, y))) in unequal for x, y in zip(rows[a], rows[b]))
                    }
                    if next_unequal == unequal:
                        break
                    unequal = next_unequal
                actual = partition(dict(enumerate(readouts)), rows)
                self.assertEqual({(a, b) for a, b in pairs if actual[a] != actual[b]}, unequal)


class ConformanceTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix="evofuzz-conformance-test-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.directory = self.root / "run"
        self.directory.mkdir()
        self.spec = self.root / "model.json"
        protocol.write(self.spec, {
            "schema": "evofuzz/conformance-model/1",
            "initial": "blue0",
            "actions": ["rotate", "toggle"],
            "states": {
                "blue0": {"readout": "blue", "next": ["blue1", "mint"]},
                "blue1": {"readout": "blue", "next": ["blue0", "mint"]},
                "mint": {"readout": "mint", "next": ["mint", "blue0"]},
                "unused": {"readout": "unused", "next": ["unused", "unused"]},
            },
        })
        self.binding = {"schema": "evofuzz/bindings/1"}
        protocol.write(self.directory / "bindings.json", self.binding)
        self.log = self.directory / "cases.jsonl"

    def record(self, *cases):
        protocol.write(self.directory / "summary.json", {
            "schema": "evofuzz/run/1",
            "status": "budget-complete",
            "binding_id": protocol.digest(self.binding),
            "unique_cases": len(cases),
        })
        self.log.write_text("".join(protocol.canonical(item) + "\n" for item in cases),
                            encoding="utf-8")

    def cli(self, directory=None):
        output, error = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = main(["conformance", str(self.spec), "--run", str(directory or self.directory)])
        return code, json.loads(output.getvalue() or error.getvalue())

    def test_observable_coverage_can_close_before_concrete_coverage(self):
        self.record(case(["rotate", "toggle", "rotate", "toggle"],
                         ["blue1", "mint", "mint", "blue0"], ["blue", "mint", "mint", "blue"]))
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (0, "complete"))
        self.assertEqual(report["concrete"], {"states": 3, "checked_rows": 4, "total_rows": 6})
        self.assertEqual(report["observable"], {"states": 2, "checked_rows": 4, "total_rows": 4})

    def test_combined_target_and_oracle_observations_can_exceed_a_single_json_input(self):
        recorded = case(["rotate", "toggle", "rotate", "toggle"],
                        ["blue1", "mint", "mint", "blue0"], ["blue", "mint", "mint", "blue"])
        result = recorded["result"]
        value = result["target"]["value"]
        value["observation"]["display_history"] = ["é" * 12_000] * 8
        result["oracle"] = result["target"]
        wire_bytes = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        self.assertLessEqual(wire_bytes, config.BOUNDS["output_bytes"][1])
        self.record(recorded)
        self.assertGreater(self.log.stat().st_size, protocol.MAX_JSON)
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (0, "complete"))

    def test_partial_run_earns_only_matching_rows(self):
        self.record(case(["rotate"], ["blue1"], ["blue"]))
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (1, "partial"))
        self.assertEqual(report["observable"]["checked_rows"], 1)

    def test_contradictory_case_earns_no_prefix_coverage(self):
        for state, readout in [("blue0", "mint"), ("mint", "blue")]:
            self.record(case(["rotate", "toggle"], ["blue1", state], ["blue", readout]))
            code, report = self.cli()
            self.assertEqual((code, report["status"]), (1, "mismatch"))
            self.assertEqual(report["observable"]["checked_rows"], 0)

    def test_missing_or_nonpassing_evidence_is_inconclusive(self):
        self.record(case(["rotate"], ["blue1"], []))
        code, report = self.cli()
        self.assertEqual((code, report["status"], report["cases"]["missing"]), (2, "inconclusive", 1))
        nonpassing = case(["rotate"], ["blue1"], ["blue"])
        nonpassing["result"]["outcome"] = "error"
        self.record(nonpassing)
        code, report = self.cli()
        self.assertEqual((code, report["status"], report["cases"]["nonpassing"]), (2, "inconclusive", 1))

    def test_log_and_summary_provenance_refusals(self):
        matching = case(["rotate"], ["blue1"], ["blue"])
        self.record(matching)
        self.log.write_bytes(self.log.read_bytes().rstrip(b"\n"))
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (2, "error"))
        self.assertIn("incomplete", report["message"])
        self.record(matching, matching)
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (2, "error"))
        self.assertIn("repeats a case identity", report["message"])
        self.record(matching)
        summary_path = self.directory / "summary.json"
        summary = protocol.read(summary_path)
        protocol.write(summary_path, summary | {"status": "running"})
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (2, "error"))
        self.assertIn("terminal run status", report["message"])
        self.record(matching)
        protocol.write(self.directory / "bindings.json", self.binding | {"changed": True})
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (2, "error"))
        self.assertIn("binding mismatch", report["message"])

    def test_actual_run_supplies_audit_evidence(self):
        for name, raw in fixtures.models().items():
            with self.subTest(fixture=name):
                cfg = fixtures.fixture_config(self.root, name, raw.controls, "raw")
                _, projected = fixtures.quotient(raw)
                cases = fixtures.suite(projected, cfg.limits["max_actions"], 32)
                protocol.write(cfg.path, cfg.data | {"seeds": cases})
                directory = self.root / name
                engine.run(config.load(cfg.path), directory, budget=len(cases))
                protocol.write(self.spec, fixture_spec(raw))
                code, report = self.cli(directory)
                self.assertEqual((code, report["status"]), (0, "complete"))
                self.assertEqual(report["observable"]["checked_rows"],
                                 len(projected.display) * len(raw.controls))


if __name__ == "__main__":
    unittest.main()
