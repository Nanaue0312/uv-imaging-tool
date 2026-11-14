# Issue tracker: Local Markdown

Issues and specs for this repo live as Markdown files in `.scratch/`.

## Conventions

- One feature per directory: `.scratch/<feature-slug>/`.
- The spec is `.scratch/<feature-slug>/spec.md`.
- Implementation issues are individual files at
  `.scratch/<feature-slug>/issues/<NN>-<slug>.md`, numbered from `01`.
- Triage state is a `Status:` line near the top of each issue file.
  See `triage-labels.md` for the role strings.
- Append comments and conversation history under `## Comments`.

## When a skill says "publish to the issue tracker"

Create the appropriate spec or individual issue file using the conventions above,
creating directories as needed.

## When a skill says "fetch the relevant ticket"

Read the referenced issue file. The user will normally provide its path or number.
Resolve numbers within the relevant feature directory; ask if ambiguous.

## Wayfinding operations

Used by `/wayfinder`. The map has one child file per ticket.

- Map: `.scratch/<effort>/map.md`, containing Notes, Decisions-so-far, and Fog.
- Child ticket: `.scratch/<effort>/issues/NN-<slug>.md`, numbered from `01`,
  with the question in the body.
- A `Type:` line records `research`, `prototype`, `grilling`, or `task`.
- Wayfinding lifecycle uses `Status: claimed` or `Status: resolved`;
  an open ticket has neither value. These are lifecycle states, distinct
  from the triage roles above.
- Blocking: `Blocked by: NN, NN` near the top. A ticket is unblocked when
  every listed ticket is resolved.
- Frontier: scan for open, unblocked, unclaimed tickets; lowest number wins.
- Claim: set `Status: claimed` and save before work.
- Resolve: append the answer under `## Answer`, set `Status: resolved`,
  then append a gist and link to the map's Decisions-so-far.
