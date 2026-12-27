from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evofuzz import conformance
from evofuzz import protocol
from evofuzz.cli import main


MODEL_PATH = Path(__file__).resolve().parents[1] / "examples" / "queue-conformance-model.json"
READOUTS = {
    "empty": "free",
    "normal": "queued",
    "priority": "queued",
    "served-normal": "served normal",
    "served-priority": "served priority",
}


def queue_case(actions, states, *, outcome="pass", readouts=None):
    readouts = [READOUTS[state] for state in states] if readouts is None else readouts
    value = {
        "schema": "evofuzz/observation/1",
        "status": "pass",
        "states": states,
        "observation": {"conformance": readouts},
    }
    return {
        "actions": actions,
        "case_id": protocol.digest(actions),
        "result": {"outcome": outcome, "target": {"transport": "ok", "value": value}},
    }


def write_queue_archive(directory, cases):
    directory.mkdir(exist_ok=True)
    binding = {"schema": "evofuzz/bindings/1", "fixture": "queue"}
    protocol.write(directory / "bindings.json", binding)
    protocol.write(directory / "summary.json", {
        "schema": "evofuzz/run/1",
        "status": "budget-complete",
        "binding_id": protocol.digest(binding),
        "unique_cases": len(cases),
    })
    (directory / "cases.jsonl").write_text(
        "".join(protocol.canonical(case) + "\n" for case in cases), encoding="utf-8"
    )


class QueueReplayTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.archive = Path(scratch.name) / "archive"
        self.cases = [
            queue_case(["queue", "serve"], ["normal", "served-normal"]),
            queue_case(["prioritize", "serve"], ["priority", "served-priority"]),
        ]

    def invoke(self, fast=False, model_path=MODEL_PATH):
        args = ["conformance", str(model_path), "--run", str(self.archive)]
        if fast:
            args.append("--queue-replay")
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            result = main(args)
        return result, json.loads(output.getvalue() or errors.getvalue())

    def test_concrete_queue_rows_preserve_both_served_outcomes(self):
        write_queue_archive(self.archive, self.cases)
        cold = self.invoke()
        with patch.object(conformance, "_audit", wraps=conformance._audit) as checked:
            self.assertEqual(self.invoke(fast=True), cold)
            self.assertIsNotNone(checked.call_args.args[2])
        code, report = cold
        self.assertEqual((code, report["status"]), (1, "partial"))
        self.assertEqual(report["cases"]["checked"], 2)
        self.assertEqual(report["observable"]["states"], 5)
        self.assertEqual(report["observable"]["checked_rows"], 4)

    def test_unknown_outcome_and_inconsistent_readout_remain_distinct(self):
        for case, status, exit_code in [
            (queue_case(["wait"], ["empty"], outcome="error"), "inconclusive", 2),
            (queue_case(["wait"], ["empty"], readouts=["queued"]), "mismatch", 1),
        ]:
            with self.subTest(status=status):
                write_queue_archive(self.archive, [*self.cases, case])
                cold = self.invoke()
                self.assertEqual(self.invoke(fast=True), cold)
                self.assertEqual((cold[0], cold[1]["status"]), (exit_code, status))
                self.assertEqual(cold[1]["concrete"]["checked_rows"], 4)

    def test_edited_model_falls_back_to_ordinary_audit(self):
        write_queue_archive(self.archive, self.cases)
        edited = protocol.read(MODEL_PATH)
        edited["states"]["normal"]["readout"] = "waiting"
        model_path = self.archive.parent / "edited.json"
        protocol.write(model_path, edited)
        cold = self.invoke(model_path=model_path)
        with patch.object(conformance, "audit", wraps=conformance.audit) as fallback:
            self.assertEqual(self.invoke(fast=True, model_path=model_path), cold)
            fallback.assert_called_once()
        self.assertEqual(cold[1]["status"], "mismatch")
