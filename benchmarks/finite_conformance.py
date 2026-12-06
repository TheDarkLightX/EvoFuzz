"""Compare EvoFuzz with offline coverage of two bundled finite UI specifications."""

from argparse import ArgumentParser
from collections import deque
from dataclasses import dataclass
from itertools import combinations
import json
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory
from time import perf_counter

from evofuzz import config, engine, protocol
from evofuzz.conformance import partition

from . import finite_ui


@dataclass(frozen=True)
class Model:
    controls: tuple[str, ...]
    display: tuple[str, ...]
    successors: tuple[tuple[int, ...], ...]


def models():
    """Golden tables authored independently of the fixture's control handlers."""
    tables = {
        "palette": Model(
            ("next", "previous", "contrast", "redraw"),
            ("rose", "mint", "iris", "bold_rose", "bold_mint", "bold_iris"),
            ((1, 2, 3, 0), (2, 0, 4, 1), (0, 1, 5, 2),
             (4, 5, 0, 3), (5, 3, 1, 4), (3, 4, 2, 5)),
        ),
        "layout": Model(
            ("compact", "roomy", "render", "clear"),
            ("chooser", "queued", "queued", "compact", "roomy"),
            ((1, 2, 0, 0), (1, 2, 3, 0), (1, 2, 4, 0),
             (1, 2, 3, 0), (1, 2, 4, 0)),
        ),
    }
    return {
        name: Model(
            model.controls,
            tuple(display for display in model.display for _ in range(4)),
            tuple(tuple(4 * target + (tick + 1) % 4 for target in row)
                  for row in model.successors for tick in range(4)),
        )
        for name, model in tables.items()
    }


def classes(signatures):
    ids = {}
    return tuple(ids.setdefault(signature, len(ids)) for signature in signatures)


def quotient(raw):
    """Compile the benchmark through the same partitioner as the CLI."""
    block_of = partition(dict(enumerate(raw.display)), dict(enumerate(raw.successors)))
    mapping = classes(block_of[state] for state in range(len(raw.display)))
    representative = {}
    for state, block in enumerate(mapping):
        representative.setdefault(block, state)
    return mapping, Model(
        raw.controls,
        tuple(raw.display[state] for state in representative.values()),
        tuple(tuple(mapping[target] for target in raw.successors[state])
              for state in representative.values()),
    )


def check_projection(name, raw, mapping, projected):
    """Check the implementation, every abstract row, and pair distinguishability."""
    reached = {0}
    pending = [0]
    while pending:
        source = pending.pop()
        for target in raw.successors[source]:
            if target not in reached:
                reached.add(target)
                pending.append(target)
    if len(reached) != len(raw.display):
        raise ValueError("fixture has unreachable declared states")
    if (len(mapping) != len(raw.display) or mapping[0] != 0
            or set(mapping) != set(range(len(projected.display)))
            or raw.controls != projected.controls):
        raise ValueError("projection must be total and onto")
    for source, row in enumerate(raw.successors):
        block = mapping[source]
        if (raw.display[source] != projected.display[block]
                or tuple(mapping[target] for target in row) != projected.successors[block]):
            raise ValueError("projection changes the display or a successor")
        for control, target in zip(raw.controls, row):
            if finite_ui.step(name, source, control) != (target, raw.display[target]):
                raise ValueError("fixture disagrees with the golden table")

    pairs = tuple(combinations(range(len(raw.display)), 2))
    distinguished = {(a, b) for a, b in pairs if raw.display[a] != raw.display[b]}
    while True:
        before = len(distinguished)
        for a, b in pairs:
            for left, right in zip(raw.successors[a], raw.successors[b]):
                if (min(left, right), max(left, right)) in distinguished:
                    distinguished.add((a, b))
                    break
        if len(distinguished) == before:
            break
    if any(((a, b) in distinguished) != (mapping[a] != mapping[b]) for a, b in pairs):
        raise ValueError("projection disagrees with independent pair distinguishability")
    return len(pairs)


def walk_to_uncovered(model, start, unseen, remaining):
    """Shortest legal walk ending with an uncovered row within this case."""
    queue, seen = deque([(start, ())]), {start}
    while queue:
        source, path = queue.popleft()
        if len(path) == remaining:
            break
        for action, target in enumerate(model.successors[source]):
            if (source, action) in unseen:
                return path + (action,)
            if target not in seen:
                seen.add(target)
                queue.append((target, path + (action,)))
    return ()


def suite(model, max_actions, budget):
    """Plan from the fixed specification before executing either UI fixture."""
    unseen = {(source, action) for source, row in enumerate(model.successors)
              for action in range(len(row))}
    cases = []
    for _ in range(budget):
        state, case = 0, []
        while unseen and len(case) < max_actions:
            path = walk_to_uncovered(model, state, unseen, max_actions - len(case))
            if not path:
                break
            for action in path:
                unseen.discard((state, action))
                case.append(model.controls[action])
                state = model.successors[state][action]
        if not case:
            break
        cases.append(case)
    return cases


def score(records, model, mapping, budget):
    covered, by_case, by_step = set(), [0], [0]
    count = len(set(mapping)) * len(model.controls)
    first_complete = None
    for actions, result in records:
        if result["outcome"] != "pass":
            raise ValueError("the UI fixture did not complete")
        trace = result["target"]["value"]["observation"]["trace"]
        if len(trace) != len(actions):
            raise ValueError("missing fixture observations")
        state = 0
        for control, observed in zip(actions, trace):
            action = model.controls.index(control)
            target = model.successors[state][action]
            if observed != [target, model.display[target]]:
                raise ValueError("UI observation disagrees with the golden table")
            covered.add((mapping[state], action))
            by_step.append(len(covered))
            state = target
        by_case.append(len(covered))
        if len(covered) == count and first_complete is None:
            first_complete = {"evaluations": len(by_case) - 1, "actions": len(by_step) - 1}
    return {
        "rows": len(covered),
        "evaluations": len(by_case) - 1,
        "actions": len(by_step) - 1,
        "first_complete": first_complete,
        "by_evaluation": {n: by_case[min(n, len(by_case) - 1)]
                          for n in (1, 2, 4, 8, 16, 32) if n <= budget},
        "by_action": {n: by_step[n] if n < len(by_step)
                      else (len(covered) if first_complete else None)
                      for n in (8, 16, 32, 64, 128)},
    }


def fixture_config(work, name, controls, labels):
    target = Path(finite_ui.__file__).resolve()
    path = work / f"{name}-{labels}.json"
    protocol.write(path, {
        "schema": "evofuzz/target/1",
        "objective": "Exercise the declared UI controls.",
        "command": ["{python}", str(target), name, labels],
        "bindings": [str(target)],
        "vocabulary": list(controls),
        "seeds": [[controls[0]]],
        "archive": {"state_frontier": True},
    })
    return config.load(path)


def compare(work, name, raw, seeds, budget):
    mapping, projected = quotient(raw)
    pairs = check_projection(name, raw, mapping, projected)
    if mapping != tuple(state // 4 for state in range(len(mapping))):
        raise ValueError("fixture's projected labels differ from the checked partition")
    total = len(projected.display) * len(projected.controls)
    results = {}
    for labels, spec in (("raw", raw), ("projected", projected)):
        cfg = fixture_config(work, name, raw.controls, labels)
        rows = []
        for seed in range(seeds):
            out = work / f"{name}-{labels}-{seed}"
            started = perf_counter()
            report = engine.run(cfg, out, seed=seed, budget=budget)
            elapsed = perf_counter() - started
            entries = [json.loads(line) for line in (out / "cases.jsonl").read_text().splitlines()]
            records = ((entry["actions"], entry["result"]) for entry in entries)
            rows.append(score(records, raw, mapping, budget) |
                        {"seed": seed, "seconds": elapsed, "status": report["status"]})
        results[f"frontier_{labels}"] = rows

        started = perf_counter()
        cases = suite(spec, cfg.limits["max_actions"], budget)
        executor = engine.Evaluator(cfg, cfg.fingerprint(), budget)
        records = [(actions, executor.evaluate(actions)) for actions in cases]
        verdict = score(records, raw, mapping, budget)
        results[f"suite_{labels}"] = [verdict | {"seconds": perf_counter() - started}]
    return {"raw_states": len(mapping), "classes": len(projected.display),
            "checked_pairs": pairs, "total_rows": total, "runs": results}


def summary(result):
    groups = {}
    for name, runs in result["runs"].items():
        complete = [row["first_complete"] for row in runs if row["first_complete"]]
        groups[name] = {
            "completed": len(complete),
            "runs": len(runs),
            "median_rows_at_4": statistics.median(row["by_evaluation"][4] for row in runs),
            "median_evaluations_to_full": (
                statistics.median(row["evaluations"] for row in complete) if complete else None
            ),
            "median_actions_to_full": (
                statistics.median(row["actions"] for row in complete) if complete else None
            ),
            "median_run_seconds": statistics.median(row["seconds"] for row in runs),
        }
    return groups


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=10)
    parser.add_argument("--budget", type=int, default=32)
    args = parser.parse_args()
    if args.seeds < 1 or args.budget < 4:
        parser.error("supply at least one seed and four evaluations for the comparison")
    with TemporaryDirectory(prefix="evofuzz-ui-") as directory:
        results = {name: compare(Path(directory), name, model, args.seeds, args.budget)
                   for name, model in models().items()}
    for result in results.values():
        result["summary"] = summary(result)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
