from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks import finite_conformance as fixtures
from benchmarks.finite_ui import LAYOUT_INVARIANT
from evofuzz import engine, protocol as p
from evofuzz.cli import main


def recorded(actions, steps, *, status="pass", origin="seed"):
    value = {"schema": "evofuzz/observation/1", "status": status,
             "observation": {"invariants": steps}}
    if status == "fail":
        value["failure"] = {"id": LAYOUT_INVARIANT}
    return {
        "actions": actions, "case_id": p.digest(actions), "origin": origin,
        "result": {"outcome": "failure" if status == "fail" else status,
                   "target": {"transport": "ok", "value": value}},
    }


class InvariantReportTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(prefix="evofuzz-invariant-test-")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.run = self.root / "run"
        self.run.mkdir()
        self.roster = self.root / "roster.json"
        p.write(self.roster, {"schema": "evofuzz/invariant-roster/1", "invariants": [LAYOUT_INVARIANT]})
        self.bindings = {"schema": "evofuzz/bindings/1"}
        p.write(self.run / "bindings.json", self.bindings)

    def log(self, records, name="cases.jsonl"):
        (self.run / name).write_text("".join(p.canonical(row) + "\n" for row in records),
                                     encoding="utf-8")

    def record(self, records):
        p.write(self.run / "summary.json", {
            "schema": "evofuzz/run/1", "status": "budget-complete",
            "binding_id": p.digest(self.bindings), "unique_cases": len(records),
        })
        self.log(records)

    def cli(self, *args, run=None):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main(["invariant-report", str(self.roster), "--run", str(run or self.run), *args])
        return code, json.loads(output.getvalue() or errors.getvalue())

    def test_counts_eligibility_separately_from_unreported_and_inconclusive(self):
        accepted = recorded(["compact", "render", "roomy", "render"], [
            {LAYOUT_INVARIANT: "ineligible"}, {LAYOUT_INVARIANT: "pass"},
            {}, {LAYOUT_INVARIANT: "inconclusive"},
        ])
        failed = recorded(["roomy", "render", "clear"], [
            {LAYOUT_INVARIANT: "ineligible"}, {LAYOUT_INVARIANT: "fail"},
        ], status="fail")
        unavailable = recorded(["clear"], [{LAYOUT_INVARIANT: "pass"}])
        unavailable["result"]["outcome"] = "error"
        all_cases = [accepted, failed, unavailable]
        self.record(all_cases)
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (0, "reported"))
        self.assertEqual(report["overall"], {
            "cases": 3, "requested_steps": 8,
            "invariants": {LAYOUT_INVARIANT: {
                "ineligible": 2, "pass": 1, "fail": 1, "inconclusive": 1, "eligible": 3,
                "checked": 2, "unreported": 3,
            }},
        })
        self.assertEqual(report["case_log_sha256"],
                         sha256((self.run / "cases.jsonl").read_bytes()).hexdigest())

        self.record([accepted])
        left = self.cli()[1]["overall"]["invariants"][LAYOUT_INVARIANT]
        self.record([failed, unavailable])
        right = self.cli()[1]["overall"]["invariants"][LAYOUT_INVARIANT]
        self.assertEqual(report["overall"]["invariants"][LAYOUT_INVARIANT],
                         {name: left[name] + right[name] for name in left})

    def test_historical_case_without_invariant_observations_has_no_evidence(self):
        older = recorded(["compact"], [])
        older["result"]["target"]["value"]["observation"] = ["queued"]
        self.record([older])
        code, report = self.cli()
        self.assertEqual((code, report["status"]), (0, "no-evidence"))
        counts = report["overall"]["invariants"][LAYOUT_INVARIANT]
        self.assertEqual((counts["checked"], counts["ineligible"], counts["unreported"]), (0, 0, 1))

    def test_rejects_inconsistent_check_data(self):
        for steps in (
            [{LAYOUT_INVARIANT: "fail"}],
            [{LAYOUT_INVARIANT: "maybe"}],
            [{"undeclared": "pass"}],
            [{LAYOUT_INVARIANT: "pass"}, {LAYOUT_INVARIANT: "pass"}],
        ):
            with self.subTest(steps=steps):
                self.record([recorded(["render"], steps)])
                code, report = self.cli()
                self.assertEqual((code, report["status"]), (2, "error"))

    def test_refuses_lineage_that_does_not_match_case_log(self):
        case = recorded(["compact"], [{LAYOUT_INVARIANT: "ineligible"}])
        self.record([case])
        for lineage in ([], [{"status": "executed", "case_id": "wrong", "operator": "seed"}]):
            with self.subTest(lineage=lineage):
                self.log(lineage, "lineage.jsonl")
                code, report = self.cli("--by-proposal")
                self.assertEqual((code, report["status"]), (2, "error"))
                self.assertIn("lineage disagrees", report["message"])

    def test_reads_actual_ui_run_and_attributes_direct_proposal(self):
        raw = fixtures.models()["layout"]
        cfg = fixtures.fixture_config(self.root, "layout", raw.controls, "raw")
        request = engine.request(cfg, cfg.fingerprint())
        proposal = {"schema": "evofuzz/proposal/1", "request_id": request["request_id"],
                    "cases": [["compact"], ["compact", "render"]], "hypothesis": "Queued layout renders."}
        run = self.root / "layout-run"
        engine.run(cfg, run, seed=0, budget=2, proposals=proposal)

        code, report = self.cli("--by-proposal", run=run)
        self.assertEqual((code, report["status"]), (0, "reported"))
        self.assertEqual(report["overall"]["cases"], 2)
        self.assertEqual(report["overall"]["invariants"][LAYOUT_INVARIANT]["eligible"], 1)
        self.assertEqual(report["overall"]["invariants"][LAYOUT_INVARIANT]["ineligible"], 2)
        attributed = report["by_proposal"][request["request_id"]]
        self.assertEqual((attributed["cases"], attributed["requested_steps"]), (1, 2))
        self.assertEqual((attributed["duplicates"], attributed["invalid"]), (1, 0))
        self.assertEqual(attributed["invariants"][LAYOUT_INVARIANT]["checked"], 1)
        self.assertEqual(report["lineage_sha256"], sha256((run / "lineage.jsonl").read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
