"""Audit observed coverage against a deterministic finite model."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from . import protocol as p
from . import run_archive
from .states import StateGraph


def partition(readouts, transitions):
    """Compute the coarsest partition preserving readouts and every successor.

    Each pending block splits its predecessors under each action. When a
    processed block splits, its smaller half suffices to distinguish the two
    predecessor sets. Pending blocks keep both halves.
    """
    by_readout = {}
    for state, readout in readouts.items():
        by_readout.setdefault(readout, set()).add(state)
    blocks = list(by_readout.values())
    block_of = {state: block for block, states in enumerate(blocks) for state in states}
    if len(blocks) in (1, len(readouts)):
        return block_of

    incoming = [{} for _ in next(iter(transitions.values()))]
    for source, row in transitions.items():
        for predecessors, target in zip(incoming, row):
            predecessors.setdefault(target, []).append(source)

    queue = deque(range(len(blocks)))
    pending = set(queue)
    while queue:
        block = queue.popleft()
        pending.remove(block)
        splitter = tuple(blocks[block])
        for predecessors in incoming:
            affected = {}
            for target in splitter:
                for source in predecessors.get(target, ()):
                    affected.setdefault(block_of[source], []).append(source)
            for old, selected in affected.items():
                if len(selected) == len(blocks[old]):
                    continue
                new = len(blocks)
                blocks[old].difference_update(selected)
                blocks.append(set(selected))
                for source in selected:
                    block_of[source] = new
                queued = new if old in pending or len(selected) <= len(blocks[old]) else old
                queue.append(queued)
                pending.add(queued)
    return block_of


@dataclass(frozen=True)
class Model:
    initial: str
    actions: dict[str, int]
    readouts: dict[str, str]
    transitions: dict[str, tuple[str, ...]]
    digest: str


def model(value):
    fields = {"schema", "initial", "actions", "states"}
    p.keys(value, fields, fields)
    p.require(value["schema"] == "evofuzz/conformance-model/1", "wrong conformance model schema")
    actions = value["actions"]
    p.require(type(actions) is list and 0 < len(actions) <= 128, "model action count/type")
    p.require(len(p.canonical(actions)) <= 16_384, "model action byte limit")
    action_ids = {p.canonical(action): index for index, action in enumerate(actions)}
    p.require(len(action_ids) == len(actions), "duplicate model action")

    states = value["states"]
    initial = StateGraph.label(value["initial"])
    p.require(type(states) is dict and initial in states, "model must include the initial state")
    readouts, transitions = {}, {}
    for state, row in states.items():
        StateGraph.label(state)
        p.keys(row, {"readout", "next"}, {"readout", "next"})
        targets = row["next"]
        p.require(type(targets) is list and len(targets) == len(actions), "incomplete model row")
        p.require(all(type(target) is str and target in states for target in targets),
                  "undeclared model successor")
        transitions[state] = tuple(targets)
        readouts[state] = p.canonical(row["readout"])

    reachable, todo = {initial}, [initial]
    while todo:
        for target in transitions[todo.pop()]:
            if target not in reachable:
                reachable.add(target)
                todo.append(target)
    return Model(initial, action_ids, {s: readouts[s] for s in transitions if s in reachable},
                 {s: row for s, row in transitions.items() if s in reachable}, p.digest(value))


def _observe_case(spec, case, queue_rows=None):
    actions, outcome = case["actions"], case["result"]
    if outcome["outcome"] != "pass":
        return "nonpassing", ()
    target = outcome.get("target")
    p.require(type(target) is dict and target.get("transport") == "ok", "missing passing target")
    value = p.observation(target.get("value"))
    p.require(value["status"] == "pass", "inconsistent passing target")
    states = value.get("states", [])
    observation = value["observation"]
    readouts = observation.get("conformance", []) if type(observation) is dict else []
    p.require(type(readouts) is list and len(readouts) <= len(actions) and len(states) <= len(actions),
              "invalid conformance trace length/type")
    if not actions:
        return "empty", ()
    if len(states) < len(actions) or len(readouts) < len(actions):
        return "missing", ()

    source = spec.initial
    observed = []
    for action, target, readout in zip(actions, states, readouts):
        if queue_rows is None:
            index = spec.actions.get(p.canonical(action))
            if (index is None or spec.transitions[source][index] != target
                    or spec.readouts[target] != p.canonical(readout)):
                return "mismatch", ()
        else:
            row = queue_rows[source].get(action) if type(action) is str else None
            if row is None or row[1] != target or type(readout) is not str or row[2] != readout:
                return "mismatch", ()
            index = row[0]
        observed.append((source, index))
        source = target
    return "checked", observed


# Pin the bundled queue example so this path is used only for its validated model.
# Changes to the example must also update this guard and the cold comparison test.
_QUEUE_MODEL_ID = "10be1af74097c2cff059a371d0dbd4ba6156aa5d163808473e453b9e7b92008a"


def audit_queue(value, directory):
    """Replay archives for the bundled queue using its concrete string rows."""
    spec = model(value)
    if spec.digest != _QUEUE_MODEL_ID:
        return audit(spec, directory)
    actions = {index: json.loads(action) for action, index in spec.actions.items()}
    readouts = {state: json.loads(readout) for state, readout in spec.readouts.items()}
    queue_rows = {
        source: {actions[index]: (index, target, readouts[target])
                 for index, target in enumerate(targets)}
        for source, targets in spec.transitions.items()
    }
    return _audit(spec, directory, queue_rows)


def audit(spec, directory):
    return _audit(spec, directory, None)


def _audit(spec, directory, queue_rows):
    directory = Path(directory)
    summary = run_archive.summary(directory)
    counts = dict.fromkeys(("checked", "empty", "missing", "mismatch", "nonpassing"), 0)
    covered, digest = set(), sha256()
    for case in run_archive.case_records(directory, summary["unique_cases"], digest):
        status, rows = _observe_case(spec, case, queue_rows)
        covered.update(rows)
        counts[status] += 1

    block_of = partition(spec.readouts, spec.transitions)
    blocks = len(set(block_of.values()))
    observable = {(block_of[source], action) for source, action in covered}
    total = blocks * len(spec.actions)
    if counts["mismatch"]:
        status = "mismatch"
    elif not covered or counts["missing"] or counts["nonpassing"]:
        status = "inconclusive"
    else:
        status = "complete" if len(observable) == total else "partial"
    return {
        "schema": "evofuzz/conformance-report/1",
        "status": status,
        "binding_id": summary["binding_id"],
        "case_log_sha256": digest.hexdigest(),
        "model_id": spec.digest,
        "cases": counts,
        "concrete": {"states": len(block_of), "checked_rows": len(covered),
                     "total_rows": len(block_of) * len(spec.actions)},
        "observable": {"states": blocks, "checked_rows": len(observable), "total_rows": total},
    }
