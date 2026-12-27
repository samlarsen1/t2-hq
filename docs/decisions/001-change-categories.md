# 001: The kind of change decides what the factory may do alone

2026-12-22, [#25](https://github.com/samlarsen1/t2-hq/issues/25)

## Context
Merged version bumps deploy themselves, so the merge is the last gate. Asking the operator to approve
every patch wastes attention; letting everything through would let an agent change how money is spent.

## Options
1. **The operator merges everything.** Safest, but patches wait for a person.
2. **A model judges the risk of each change.** Flexible, but the judge can be wrong or talked round.
3. **Fixed categories, checked by code** against the files a change really touches.

## Decision
Option 3. Patches (1) and small improvements (2) start on their own and may merge themselves. Features
(3) need `accepted` first and a merge by the operator. Stock configuration (4) and strategy or thesis
(5) start from a `t2-3po` suggestion that the operator picks up, and the operator merges them.

- Merging alone is off until the operator sets `AUTO_MERGE`, one category at a time.
- `config/strategy.yaml` is category 5, because its modes apply to every stock that uses them.
  `config/stocks.yaml` and the rest of `config/` are category 4.
- The repositories that place orders are left out of `AUTO_MERGE_REPOS` by default, even for patches: a
  dependency can change how an order is sent, and there is no automatic rollback.

- 2026-12-27: Dependabot's updates of pinned GitHub Actions are category 1 too. Workflows stay guarded for
  every other change: code checks that the update only moves an action already in use to a newer minor or
  patch release, and that the pinned commit is that release.

## Consequences
Some harmless improvements will still wait for the operator, for example any that rewrite a test.
Revisit the limits once there is a record of what was merged and what had to be undone. Suggestions
can't edit theses yet, so a thesis change is still made by hand.
