# Finite-model conformance

Audit an existing EvoFuzz run against a deterministic finite model. The report
counts reachable concrete state/control pairs and reachable observable
state/control pairs. The observable count merges two states only when they have
the same current readout and every continuation gives the same sequence of
readouts.

```sh
evofuzz conformance panel-model.json --run runs/panel
```

The command reads the run's bindings, summary and case log and prints a JSON
report. The run can come from an earlier EvoFuzz version if it contains the
required observations. Campaign results and target outcomes remain the source
of the recorded verdicts.

## Replay the queue example

Use the compiled rows when checking a completed archive for the bundled
[queue model](../examples/queue-conformance-model.json).

```sh
evofuzz conformance examples/queue-conformance-model.json --run runs/queue --queue-replay
```

Each case starts with an empty queue. The concrete state distinguishes normal
and priority items even though both display `queued`. A later `serve` step
reports which item was served. The shortcut uses concrete state, action and
readout. It applies only to the exact bundled model. Edited models use the
ordinary comparison. This option reads only the completed archive and uses
the standard report format.

## Write a model

```json
{
  "schema": "evofuzz/conformance-model/1",
  "initial": "compact",
  "actions": ["expand", "collapse"],
  "states": {
    "compact": {"readout": "compact panel", "next": ["expanded", "compact"]},
    "expanded": {"readout": "expanded panel", "next": ["expanded", "compact"]}
  }
}
```

Include one successor per action in the declared order. Actions are compared
as canonical JSON values. Each case starts in the declared initial state.
Every executed step must report a state label and its readout. Put any
distinctions that matter to the contract, such as an accepted or ignored
control, into the declared state and readout.

For a case applying `expand` then `collapse`, the target can return this
observation. The `conformance` array lives inside the existing observation
object so it can coexist with other data the target emits.

```json
{
  "schema": "evofuzz/observation/1",
  "status": "pass",
  "states": ["expanded", "compact"],
  "observation": {"conformance": ["expanded panel", "compact panel"]}
}
```

## Read the report

| Status | Exit | Meaning |
|---|---:|---|
| `complete` | 0 | Checked cases covered every reachable observable pair. |
| `partial` | 1 | Checked cases covered some reachable observable pairs. |
| `mismatch` | 1 | A passing case disagreed with the declared action, state or readout. |
| `inconclusive` | 2 | The run had missing or nonpassing evidence, or no checked steps. |
| `error` | 2 | The input model or completed run artifacts were invalid. |

A contradictory or incomplete case contributes zero pairs. The report binds
the model and the stored log bytes with content digests. Its coverage describes
the declared model and recorded passing observations. The target's state and
readout fields need to capture the application's behavior for the comparison
to be meaningful.
