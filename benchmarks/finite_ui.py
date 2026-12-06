"""Two deterministic UI fixtures for the offline conformance benchmark."""

import argparse
import json
import sys


LAYOUT_INVARIANT = "queued_layout_renders"


def palette(mode, control):
    band, hue = divmod(mode, 3)
    if control == "next":
        hue = (hue + 1) % 3
    elif control == "previous":
        hue = (hue - 1) % 3
    elif control == "contrast":
        band = 1 - band
    elif control != "redraw":
        raise ValueError("unknown palette control")
    mode = 3 * band + hue
    name = ("rose", "mint", "iris")[hue]
    return mode, (f"bold_{name}" if band else name)


def layout(mode, control):
    if control == "compact":
        mode = 1
    elif control == "roomy":
        mode = 2
    elif control == "clear":
        mode = 0
    elif control == "render":
        if mode in (1, 2):
            mode += 2
    else:
        raise ValueError("unknown layout control")
    return mode, ("chooser", "queued", "queued", "compact", "roomy")[mode]


def step(name, raw, control):
    mode, tick = divmod(raw, 4)
    mode, display = (palette if name == "palette" else layout)(mode, control)
    return 4 * mode + (tick + 1) % 4, display


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", choices=("palette", "layout"))
    parser.add_argument("labels", choices=("raw", "projected"))
    args = parser.parse_args()
    raw, labels, trace, invariants = 0, [], [], []
    for control in json.load(sys.stdin)["actions"]:
        mode = raw // 4
        raw, display = step(args.fixture, raw, control)
        trace.append([raw, display])
        labels.append(str(raw if args.labels == "raw" else raw // 4))
        if args.fixture == "layout":
            verdict = "ineligible"
            if control == "render" and mode in (1, 2):
                verdict = "pass" if display == ("compact", "roomy")[mode - 1] else "fail"
            invariants.append({LAYOUT_INVARIANT: verdict})
    result = {
        "schema": "evofuzz/observation/1",
        "status": "pass",
        "observation": {"trace": trace, "conformance": [display for _, display in trace]},
        "states": labels,
        "coverage": sorted({display for _, display in trace}),
    }
    if args.fixture == "layout":
        result["observation"]["invariants"] = invariants
        if any(step[LAYOUT_INVARIANT] == "fail" for step in invariants):
            result.update(status="fail", failure={"id": LAYOUT_INVARIANT})
    print(json.dumps(result))


if __name__ == "__main__":
    main()
