"""Read bounded, completed EvoFuzz run artifacts."""

from . import protocol as p


# A case can contain two process responses, repeat the target coverage list,
# and escape non-ASCII response bytes. Keep the bound used by conformance.
MAX_CASE_RECORD = 4 * p.MAX_JSON
RUN_STATUSES = ("budget-complete", "attempt-limit", "finding-limit", "stopped-on-execution-error")


def summary(directory):
    value = p.read(directory / "summary.json")
    bindings = p.read(directory / "bindings.json")
    p.require(type(bindings) is dict and bindings.get("schema") == "evofuzz/bindings/1"
              and type(value) is dict and value.get("schema") == "evofuzz/run/1"
              and value.get("binding_id") == p.digest(bindings), "run binding mismatch")
    p.require(value.get("status") in RUN_STATUSES, "expected a terminal run status")
    count = value.get("unique_cases")
    p.require(type(count) is int and count >= 0, "invalid completed run case count")
    return value


def records(path, limit, digest):
    with path.open("rb") as stream:
        while line := stream.readline(limit + 2):
            p.require(line.endswith(b"\n"), "incomplete or oversized log line")
            digest.update(line)
            yield p.loads(line[:-1], limit=limit)


def case_records(directory, expected, digest):
    identities = set()
    for case in records(directory / "cases.jsonl", MAX_CASE_RECORD, digest):
        p.require(len(identities) < expected, "run has more cases than its summary")
        p.require(type(case) is dict, "invalid case record")
        actions, result = case.get("actions"), case.get("result")
        p.require(type(actions) is list and len(actions) <= 128
                  and case.get("case_id") == p.digest(actions), "invalid case identity or actions")
        p.require(type(result) is dict and result.get("outcome") in ("pass", "invalid", "failure", "error"),
                  "invalid case outcome")
        identity = case["case_id"]
        p.require(identity not in identities, "run repeats a case identity")
        identities.add(identity)
        yield case
    p.require(len(identities) == expected, "run case count disagrees with its summary")
