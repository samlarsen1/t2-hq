# Setting up a new computer

How to install all of T2 on a computer, or move it from an old one. It is written so that you can open Claude
Code on the new computer and say: **"Follow docs/new-machine.md in t2-hq."**

> **Only one computer may run the droids.** Two would both buy and sell on the same account, and both would
> answer the Telegram bot. Steps 1 to 4 are safe while the old computer is still working. Step 5 switches over.

| Who | Does what |
|---|---|
| **You** | Write the `.env` files, sign in to GitHub and Claude, and say when to switch over |
| **Claude Code, or you** | Everything else. An agent asks before step 5, and never reads, writes, copies or links a `.env` |

## 1. Install the tools

You need **Linux with systemd** and Python 3. A virtual machine, WSL2 with systemd on, or a Chromebook's Linux
works too. macOS doesn't: it has no systemd. The computer has to be on for a droid to run.

| Tool | Needed for | Check |
|---|---|---|
| `git`, [`uv`](https://docs.astral.sh/uv/) | everything | `uv --version` |
| [`gh`](https://cli.github.com) | pull requests and the Builder | `gh auth status` |
| [Claude Code](https://claude.com/claude-code) | the Builder and the Finder | `claude --version` |
| `bwrap` (package `bubblewrap`) | the Builder's sandbox | the command below prints `ok` |

```bash
sudo apt install git bubblewrap curl
curl -LsSf https://astral.sh/uv/install.sh | sh
gh auth login          # you, in a terminal; also sets up Git's access to private repositories
gh auth setup-git
claude                 # you: sign in once, then leave

bwrap --unshare-all --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib \
  --symlink usr/lib64 /lib64 --proc /proc --dev /dev /usr/bin/echo ok
loginctl enable-linger "$USER"     # timers also run while you are logged out
timedatectl                        # the clock must be synchronised; schedules name their own time zone
```

If `bwrap` says it has no permission to create a namespace, the system restricts them (recent Ubuntu versions do,
through AppArmor). Everything but the Builder works without it.

Set your name and email for Git too: `git config --global user.name` and `user.email`.

## 2. Get the code

Choose two folders: `T2_SRC` for the code and `T2_APPS` for the running copies. Keeping the old computer's paths is
easiest, as Claude Code's notes are filed by path.

```bash
export T2_SRC=~/src/t2 T2_APPS=~/apps/t2
mkdir -p "$T2_SRC" "$T2_APPS" ~/.config/t2 && cd "$T2_SRC"
for repo in t2-hq t2-d2 t2-k2 t2-bb8 t2-3po t2-r2 t2-core t2-config; do gh repo clone "samlarsen1/$repo"; done
(cd t2-hq && uv sync)

cat > ~/.config/t2/deploy.conf <<EOF
T2_APPS="$T2_APPS"
T2_CONFIG_DIR=../t2-config
EOF
```

`t2-config` is private. If it isn't yours, [make your own](../examples/README.md#set-up-your-own). It may also have a
`MACHINE.md` with notes about the operator's own computer: read that next.

To work on a repository, also run `uv sync` and `uv run pre-commit install` in it.

## 3. Build the apps

```bash
cd "$T2_SRC/t2-hq"
bin/t2-deploy config                                        # first: the others need the folder
for app in t2-bb8 t2-r2 t2-3po t2-k2 t2-d2 t2-hq; do bin/t2-deploy deploy "$app"; done
```

Each deploy should stop with **"`.env` is missing … no units installed"**. That is what you want for now: the
code is in place and nothing is scheduled. **If a `.env` is already there, the deploy starts that droid**, so don't
add one before step 5.

## 4. Add the Claude Code skills

```bash
mkdir -p ~/.claude/skills
ln -sfn "$T2_SRC/t2-hq/.claude/skills/t2-status" ~/.claude/skills/t2-status            # health report
ln -sfn "$T2_SRC/t2-hq/.claude/skills/t2-run" ~/.claude/skills/t2-run                  # run one droid now
ln -sfn "$T2_SRC/t2-r2/.claude/skills/t2-performance" ~/.claude/skills/t2-performance  # returns by source
```

## 5. Switch over

Do this with markets closed, such as at a weekend. For a first installation, skip 5.1 and 5.2.

### 5.1 Stop the old computer

On the **old** computer, in its t2-hq checkout. `t2-hq` goes first, because it deploys the others:

```bash
for app in t2-hq t2-d2 t2-k2 t2-bb8 t2-3po t2-r2; do bin/t2-deploy undeploy "$app"; done
systemctl --user list-units --all 't2*'      # nothing may be active; wait for a run to finish
```

This removes the schedules and keeps every file, so the old computer can take over again with step 5.4.

### 5.2 Move the data

GitHub doesn't have the droids' own data. On the **old** computer:

```bash
cd "$T2_APPS"
tar -czf ~/t2-data.tar.gz --exclude='.env*' \
  t2-d2/var/runs t2-k2/var t2-bb8/var t2-3po/var t2-3po/reports t2-3po/proposals t2-r2/var \
  t2-hq/var/t2-hq.db t2-hq/var/autodeploy.json t2-hq/var/deploys t2-hq/var/finder t2-hq/var/builder/state.json
tar -tzf ~/t2-data.tar.gz | grep -c '\.env'  # must print 0
```

Leave out a path that `tar` says doesn't exist. The file holds your trades, so move it privately, such as on a USB
stick. On the **new** computer:

```bash
tar -xzf ~/t2-data.tar.gz -C "$T2_APPS"
```

| Data | Without it |
|---|---|
| `t2-d2/var/runs`, `t2-k2/var/runs` | The ledger can't tell which orders the droids placed |
| `t2-r2/var` | The ledger is read again from Trading212, but past runs are lost |
| `t2-3po/var`, `reports`, `proposals` | Your answers are forgotten, so rejected suggestions come back |
| `t2-hq/var` (the files above) | Old messages may be sent again |
| `t2-bb8/var` | Nothing: it is downloaded again |

The rest of `var/` is caches and clones, which are made again.

### 5.3 Add the settings that aren't in Git

- **`.env` files: you write these**, one in each folder under `$T2_APPS` except `t2-config`, from its `.env.example`.
  If you limited a Trading212 API key to an IP address, allow the new one. Check `DRY_RUN` in `t2-d2`'s.
- **`t2-k2` only sells for real with an extra setting.** Without it, every run is a dry run. Its README, under
  Deployment, has the steps (`systemctl --user edit t2k2.service`). If you are moving, compare with the old
  computer's `~/.config/systemd/user/t2k2.service.d/`.

### 5.4 Start everything

This is the step after which real orders can be placed.

```bash
cd "$T2_SRC/t2-hq"
for app in t2-bb8 t2-r2 t2-3po t2-k2 t2-d2 t2-hq; do bin/t2-deploy deploy "$app"; done
```

### 5.5 Check

- `bin/t2-deploy status` shows every app with a next run, or ask Claude Code for `/t2-status`.
- `bin/t2-deploy pending` shows nothing waiting.
- `/status` in the Telegram bot gets one answer. Two answers, or a polling conflict in
  `journalctl --user -u t2-hq.service`, mean that the old computer is still running.
- `systemctl --user cat t2k2.service` shows `--execute` only if you want real sales.
- After the next session, its run report says what you expect for `dry_run`.

Keep the old computer's files for a few weeks. Before you give it away, revoke its GitHub and Claude logins and
erase it: it holds your API keys.

## What lives where

| Place | What | On GitHub? |
|---|---|---|
| `$T2_SRC/*` | The code, one folder per repository | Yes |
| `$T2_APPS/*` | The running copies. Never edit them: the deploy tool replaces them | The code, yes |
| `$T2_APPS/*/var` | Each droid's data (step 5.2) | **No** |
| `$T2_APPS/*/.env` | API keys and settings, yours alone | **No** |
| `$T2_APPS/t2-hq/var/deploy-src`, `repos`, `builder` | The factory's own clones, made again as needed | Yes |
| `~/.config/t2/deploy.conf` | Where the two folders are (step 2) | **No**, above |
| `~/.config/systemd/user/t2*` | Services and timers, written by the deploy tool | Made from the code |
| `~/.config/systemd/user/t2k2.service.d` | Whether `t2-k2` sells for real | **No**, step 5.3 |
| `~/.claude/projects/*/memory` | Claude Code's notes from earlier sessions | **No** |

Any other folder is a working copy or a leftover. `git worktree list` in a repository shows its extra working
copies; `git worktree remove <folder>` deletes one, and refuses if it has uncommitted changes.
