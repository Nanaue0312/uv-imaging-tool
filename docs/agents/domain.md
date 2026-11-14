# Domain Docs

This repo uses a single-context layout:
- `GLOSSARY.md` at the repo root.
- ADRs under `docs/adr/`.

## Before exploring

Read the root `GLOSSARY.md` and ADRs relevant to the area being explored.

If `GLOSSARY-MAP.md` exists instead, follow its pointers to relevant
context glossaries and check context-scoped ADRs as well.

If these documents do not exist, proceed silently. The `/domain-modeling`
skill creates them lazily when terms or decisions get resolved.

## Use the glossary's vocabulary

Use defined domain terms in issue titles, refactor proposals, hypotheses,
and test names. Follow the glossary's preferred terms rather than synonyms
it explicitly avoids.

If a needed concept is missing, reconsider whether it belongs to the
project's language or note the gap for `/domain-modeling`.

## Flag ADR conflicts

Explicitly surface proposals that contradict an existing ADR, identifying
the ADR and why the decision may be worth reopening.
