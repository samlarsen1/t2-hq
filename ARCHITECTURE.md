# Architecture

How the T2 droids fit together. Everything shown exists; [PLAN.md](PLAN.md) has the next steps.

## System overview

```mermaid
flowchart TB
    op(["Operator"])
    tg["Telegram bot"]

    subgraph hq["t2-hq: orchestrator (read-only)"]
        agent["PydanticAI agent<br/>status, reports, dry runs, advice"]
        llm{{"LLM toggle<br/>Gemini Flash / Ollama"}}
        agent --- llm
    end

    subgraph advisory["Advisory layer: read-only"]
        c3po["t2-3po<br/>thesis, strategy and config review<br/>Gemini Flash / Ollama"]
    end

    subgraph exec["Execution layer: trades by rule, no LLM"]
        d2["t2-d2<br/>buys dips"]
        k2["t2-k2<br/>harvests gains"]
    end

    bb8["t2-bb8<br/>instrument harvester"]
    r2["t2-r2<br/>trade ledger (SQLite)"]

    timers[["systemd timers<br/>(host machine)"]]
    t212[("Trading212 API")]
    yahoo[("Yahoo Finance")]

    op <-->|"questions, answers"| tg
    tg <-->|"long polling"| agent

    agent -->|"runs as subprocess"| c3po
    agent -.->|"dry runs only"| d2
    agent -.->|"dry runs only"| k2
    agent -->|"reads run reports"| exec

    c3po -->|"reads config and run reports"| exec
    c3po -->|"reads instrument list"| bb8
    c3po ==>|"suggestions"| agent

    timers --> d2
    timers --> k2
    timers --> bb8
    timers --> c3po
    timers --> r2

    d2 -->|"buy orders"| t212
    k2 -->|"sell orders"| t212
    bb8 -->|"metadata"| t212
    c3po -->|"GET only"| t212
    r2 -->|"order history, GET only"| t212
    r2 -->|"reads run reports"| exec
    agent -->|"reads the ledger"| r2
    agent -->|"reads open pull requests"| gh[("GitHub")]
    d2 & k2 & c3po --> yahoo

    d2 -.->|"session summaries"| tg
```

Three things to read from this:

- **Orders have one path:** timer → droid → Trading212. The orchestrator and the LLM aren't on it.
- **Advice has one path:** `t2-3po` → `t2-hq` → Telegram → the operator. Nothing changes until
  the operator acts.
- **The timers don't depend on the orchestrator.** If `t2-hq` or the LLM is down, trading continues.

## The advice loop

How a suggestion such as "move RIO from `mild` to `moderate`" or "add a new holding" travels.

```mermaid
sequenceDiagram
    autonumber
    participant T as systemd timer
    participant C as t2-3po
    participant R as droid repos<br/>(config, run reports)
    participant H as t2-hq
    participant S as Operator (Telegram)
    participant G as GitHub

    T->>C: weekly strategy review
    C->>R: read stocks.yaml, strategy.yaml,<br/>run reports, bb8 instruments
    C->>C: council proposes changes,<br/>code validates each one
    C->>H: suggestions (JSON)
    H->>S: digest: suggestion, evidence, risk
    S->>H: "open a PR for 1 and 3", or a question
    H->>G: pull request with the YAML change
    S->>G: review and merge
    Note over R,G: The change takes effect at the next deploy,<br/>which follows the merge.
```

A change of strategy from a **daily review** skips steps 6 and 7: `t2-hq` opens the pull request at once, on the
private `t2-config` only. Merging it is recorded in `t2-3po` as accepted, and closing it as rejected.

## The build loop

```mermaid
flowchart LR
    audit["daily audit of<br/>locked dependencies"] -->|"category 1"| check
    logs["logs, run reports,<br/>notes in the code"] -->|"daily: Finder"| safe["code checks the text<br/>nothing private"]
    safe -->|"at most 3 a day"| issue
    safe -->|"fails"| told["Telegram"]
    issue["t2-hq issue<br/>by the operator or the Finder"] -->|"category 2, or 3 once accepted"| claude
    claude["Claude Code<br/>edits files, no shell"] --> check["checks in a sandbox<br/>no logins, no home"]
    check -->|"fails: up to 3 rounds"| claude
    check --> pr["pull request"]
    advice["t2-3po suggestion<br/>(category 4 or 5)"] -->|"daily review, or<br/>operator presses Open PR"| pr
    pr -->|"1 and 2, if AUTO_MERGE allows"| main["main"]
    pr -->|"everything else: operator merges"| main
    main -->|"merge"| deploy["deploy runner"]
```

The rules are code, in `src/t2hq/policy.py`, and judge what a pull request changes as well as its
label. The reasoning is in [docs/decisions/001](docs/decisions/001-change-categories.md).

## Who may do what

| Component | Trading212 | Writes to | LLM | Schedule |
|---|---|---|---|---|
| `t2-d2` | portfolio, place buys | its own logs and reports | none | one timer per trading session, weekdays |
| `t2-k2` | portfolio, place and cancel its own sells | its own reports | none | weekly |
| `t2-bb8` | instrument metadata, at most one harvest per 20 hours | its data folder (local only, not in git) | none | weekly |
| `t2-3po` | GET only | its reports and suggestions | Gemini Flash (free tier) or Ollama | daily review of 3 stocks; weekly advice; monthly holdings check |
| `t2-r2` | GET only (order history) | its ledger (`var/ledger.db`) | none | daily |
| `t2-hq` | none | pull requests, Telegram, its own state; its deploy runner writes release tags and the deployed apps; its Builder pushes branches and merges only what `policy.py` allows; its Finder files issues | Gemini Flash or Ollama; Claude Code for the Builder | always on |

## Where things live

```mermaid
flowchart LR
    subgraph dev["$T2_SRC (development)"]
        r1["t2-hq"]
        r2["t2-d2"]
        r3["t2-k2"]
        r4["t2-bb8"]
        r5["t2-3po"]
        r6["t2-r2"]
        r7["t2-core<br/>(library)"]
    end
    gh[("GitHub<br/>t2-* repos")]
    subgraph apps["$T2_APPS (deployed, tag-pinned)"]
        a1["t2-hq"]
        a2["t2-d2"]
        a3["t2-k2"]
        a4["t2-bb8"]
        a5["t2-3po"]
        a6["t2-r2"]
    end
    dev -->|"push, tag"| gh
    gh -->|"t2-deploy deploy"| apps
    env["each app's .env<br/>written by the operator"] -.-> apps
```

Deployed apps sit side by side, so `t2-3po` reads the run reports of the droids that are actually running,
not of a development branch.

What is traded, when and why is in one private folder beside the apps, `t2-config`, which each app finds
through `T2_CONFIG_DIR` ([decision 002](docs/decisions/002-private-configuration.md)). It is set once, in
`~/.config/t2/deploy.conf`. `bin/t2-deploy config` checks a merged change, makes it live and writes the
units again; the deploy runner does that after each merge, away from the droids' runs. Without the setting,
each app uses made-up examples and places no real orders.
