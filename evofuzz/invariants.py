"""Summarize per-step invariant evidence from completed runs."""

from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
import re

from . import protocol as p
from . import run_archive


VERDICTS = ("ineligible", "pass", "fail", "inconclusive")
REQUEST_ID = re.compile(r"[0-9a-f]{64}")


def roster(value):
    p.keys(value, {"schema", "invariants"}, {"schema", "invariants"})
    p.require(value["schema"] == "evofuzz/invariant-roster/1", "wrong invariant roster schema")
    names = value["invariants"]
    p.require(type(names) is list and names and
              all(type(name) is str and 0 < len(name) <= 128 for name in names),
              "invalid invariant IDs")
    p.require(len(set(names)) == len(names), "duplicate invariant ID")
    return set(names)


def evidence(case, names):
    result = case["result"]
    counts = Counter()
    if result["outcome"] in ("invalid", "error"):
        return counts
    target = result.get("target")
    available = type(target) is dict and target.get("transport") == "ok"
    p.require(result["outcome"] != "pass" or available, "missing passing target")
    if not available:
        return counts
    value = p.observation(target.get("value"))
    p.require(result["outcome"] != "pass" or value["status"] == "pass", "inconsistent passing target")
    if value["status"] == "invalid":
        return counts
    observation = value["observation"]
    steps = observation.get("invariants", []) if type(observation) is dict else []
    actions = len(case["actions"])
    p.require(type(steps) is list and len(steps) <= actions
              and ("states" not in value or len(steps) <= len(value["states"]) <= actions),
              "invalid invariant step count/type")
    for step in steps:
        p.require(type(step) is dict and step.keys() <= names, "unknown invariant ID or invalid step")
        for name, verdict in step.items():
            p.require(verdict in VERDICTS, "invalid invariant verdict")
            p.require(verdict != "fail" or value["status"] == "fail", "inconsistent invariant failure")
            counts[name, verdict] += 1
    return counts


@dataclass
class Counts:
    cases: int = 0
    requested_steps: int = 0
    verdicts: Counter = field(default_factory=Counter)

    def add(self, steps, counts):
        self.cases += 1
        self.requested_steps += steps
        self.verdicts.update(counts)

    def report(self, names):
        invariants = {}
        for name in names:
            verdicts = {verdict: self.verdicts[name, verdict] for verdict in VERDICTS}
            invariants[name] = verdicts | {
                "eligible": verdicts["pass"] + verdicts["fail"] + verdicts["inconclusive"],
                "checked": verdicts["pass"] + verdicts["fail"],
                "unreported": self.requested_steps - sum(verdicts.values()),
            }
        return {"cases": self.cases, "requested_steps": self.requested_steps, "invariants": invariants}


def proposal_id(event):
    request_id = event.get("proposal_request_id")
    p.require(type(request_id) is str and REQUEST_ID.fullmatch(request_id), "invalid proposal request ID")
    return request_id


def executed_events(directory, digest, skipped):
    for event in run_archive.records(directory / "lineage.jsonl", p.MAX_JSON, digest):
        p.require(type(event) is dict and event.get("status") in
                  ("executed", "duplicate", "invalid", "replayed-reduction"), "invalid lineage event")
        if event["status"] == "executed":
            yield event
        elif event["status"] in ("duplicate", "invalid") and event.get("operator") == "proposal":
            request_id = proposal_id(event)
            skipped.setdefault(request_id, Counter())[event["status"]] += 1


def direct_proposal(case, event):
    p.require(case is not None and event is not None and case["case_id"] == event.get("case_id")
              and type(case.get("origin")) is str and case["origin"] == event.get("operator"),
              "lineage disagrees with case log")
    if case.get("origin") == "proposal":
        return proposal_id(event)
    p.require(event.get("proposal_request_id") is None, "unexpected proposal request ID")
    return None


def summarize(value, directory, by_proposal=False):
    names = roster(value)
    directory = Path(directory)
    summary = run_archive.summary(directory)
    case_digest, lineage_digest = sha256(), sha256()
    cases = run_archive.case_records(directory, summary["unique_cases"], case_digest)
    skipped = {}
    pairs = (zip_longest(cases, executed_events(directory, lineage_digest, skipped)) if by_proposal
             else ((case, None) for case in cases))
    total, groups = Counts(), {}
    for case, event in pairs:
        request_id = direct_proposal(case, event) if by_proposal else None
        verdicts = evidence(case, names)
        steps = len(case["actions"])
        total.add(steps, verdicts)
        if request_id is not None:
            if request_id not in groups:
                groups[request_id] = Counts()
            groups[request_id].add(steps, verdicts)

    report = {
        "schema": "evofuzz/invariant-report/1",
        "status": "reported" if total.verdicts else "no-evidence",
        "binding_id": summary["binding_id"],
        "roster_id": p.digest(value),
        "case_log_sha256": case_digest.hexdigest(),
        "overall": total.report(sorted(names)),
    }
    if by_proposal:
        report["lineage_sha256"] = lineage_digest.hexdigest()
        report["by_proposal"] = proposals(groups, skipped)
    return report


def proposals(groups, skipped):
    report = {}
    for request_id in sorted(groups.keys() | skipped.keys()):
        counts = groups.get(request_id, Counts())
        names = sorted({name for name, _ in counts.verdicts})
        unused = skipped.get(request_id, {})
        report[request_id] = counts.report(names) | {
            "duplicates": unused.get("duplicate", 0), "invalid": unused.get("invalid", 0),
        }
    return report
