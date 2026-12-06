# Invariant evidence from completed runs

Run `evofuzz invariant-report panel-invariants.json --run runs/panel` to
summarize how often the target's declared properties were eligible and checked.
The command reads completed run artifacts and prints aggregate JSON.

Declare the set of monitored properties in a roster.

```json
{
  "schema": "evofuzz/invariant-roster/1",
  "invariants": ["queued_layout_renders"]
}
```

Inside the target's existing `observation` object, `invariants` may contain one
object per executed step, in order. Each object maps a roster ID to a verdict.
For example, choosing a layout queues work, and rendering it checks the property.

```json
{
  "invariants": [
    {"queued_layout_renders": "ineligible"},
    {"queued_layout_renders": "pass"}
  ]
}
```

| Verdict | Meaning |
|---|---|
| `ineligible` | The check's precondition was false. |
| `pass` | An eligible check succeeded. |
| `fail` | An eligible check failed. The target records a failing observation. |
| `inconclusive` | The precondition held and the harness could not decide the check. |

Omit a property for a step to leave it unreported. The denominator is requested
action slots, so unreported counts also include interrupted or unobserved
steps. Eligible counts include `pass`, `fail` and `inconclusive`. Checked
counts combine `pass` and `fail`. Invalid executions and execution errors
contribute unreported slots. A valid diagnostic report exits 0. An unreadable
or inconsistent archive exits 2. The original oracle and finding records
establish the run's verdicts.

Add `--by-proposal` to include totals by archived proposal request ID. The
report checks the executed lineage against the case log and attributes cases
directly supplied by a proposal. Each group includes only the properties for
which it recorded evidence, alongside its requested step count. Aggregate
reports include hashes for the roster, case log, and lineage when read.
Proposal groups also tally duplicate and invalid attempts from lineage.
