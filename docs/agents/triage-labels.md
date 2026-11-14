# Triage Labels

Map canonical triage roles to local issue `Status:` values.

| Canonical role | Status value | Meaning |
| --- | --- | --- |
| `needs-triage` | `needs-triage` | Maintainer needs to evaluate this issue |
| `needs-info` | `needs-info` | Waiting on reporter for more information |
| `ready-for-agent` | `ready-for-agent` | Fully specified, ready for an AFK agent |
| `ready-for-human` | `ready-for-human` | Requires human implementation |
| `wontfix` | `wontfix` | Will not be actioned |

When a skill asks to apply a triage label, set the issue's `Status:` line
to the corresponding value. Edit this mapping to change the vocabulary.
