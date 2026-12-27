# 003: A file says the series, the release tags count the versions

2026-12-27, [#66](https://github.com/samlarsen1/t2-hq/issues/66)

## Context
Every pull request had to pick its own version. Several editors, people and bots, then pick the same one,
and a merge without a new version was silently never deployed. A version says in which order changes were
released, which a pull request can't know. `t2-config` had no versions at all.

## Options
1. **The whole version in each pull request, enforced by a check.** Catches a forgotten one, not two that are
   the same, and bots such as Dependabot can't do it.
2. **A job that commits the new version to `main`.** Needs a bot that may go around the protection of `main`.
3. **A release pull request made by a bot.** Good for changelogs, but every change is merged twice.
4. **Tags only.** No collisions, but how big a change is has to come from a label or a branch name.
5. **The first two numbers in a file, the last counted from the tags.** A person says what only a person
   knows, in the reviewed change, and code does the counting.

## Decision
Option 5, in `versions.py`. The deploy runner is the only one that tags, one release at a time.

- A higher series starts at `.0`. Two pull requests that raise it to the same one get `.0` and `.1`.
- Versions never go down: undoing a change that raised the series continues the latest one.
- Documents, tests and repository settings alone make no version.
- `t2-config` is tagged after it passed its checks and is live, so a refused change uses up no number.

## Consequences
Every merge that changes what gets deployed now goes live. Leaving the version alone no longer holds a
change back; `factory:paused` does. A forgotten series is harmless: the change is released as a patch.
The exact version is only in the tag, so services get it as `T2_VERSION` for their run reports.
`t2-core` is a library that nothing deploys, so it is still tagged by hand.
