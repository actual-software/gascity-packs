# actual

The [Actual AI plugin](https://github.com/actual-software/actual-plugin) checks each Codex turn's changes against a rig's architecture decision records (ADRs), using the [Actual CLI](https://docs.actual.ai/install-cli). This pack gets that working for a city's agents: a `gc doctor` check that reads every piece of the setup, a fix that installs what's missing, and a prompt fragment that tells agents a stopped turn means fix the change.

Each piece fails quietly on its own. Without the CLI, the hooks or the agents' settings, Codex starts and the agent works as before, with nothing checked, so the check is the way to know the guardrails are on.

## Contents

| Path | Role |
|---|---|
| `doctor/setup/` | The `actual:setup` check (`run.sh`), its fix (`fix.sh`) and each step by hand for a fix that fails (`help.md`). |
| `assets/scripts/actual_doctor.py` | The check and the fix. Standard library only, so Apple's Python 3.9 runs it. |
| `template-fragments/actual-guardrails.template.md` | The `actual-guardrails` fragment. Agents get it once `city.toml` names it. |
| `tests/` | Unit tests for the check and the fix, plus a sample decision with two fixture diffs: one breaks its width rule and one follows it. |

No agents, formulas, orders or imports, so it installs alone on any city.

## Requirements

- gc 1.5.0 or newer, and Python 3.9 or newer.
- Codex, installed and signed in. The plugin runs inside Codex, and gc's Codex agents share your Codex home.
- macOS, or Linux with glibc 2.39 or newer (Ubuntu 24.04 and later). On Windows, WSL 2.
- Homebrew or npm, for the fix to install the CLI.

## Setup

Import the pack at city scope, pinned to a commit on `main` that has this folder:

```bash
gc import add https://github.com/actual-software/gascity-packs/tree/main/actual --version sha:<commit>
```

Always pin a `sha:`. Tags in this repository cover every pack in it, so a version range can resolve to a commit with no `actual/` folder.

Add the agents' settings to `city.toml`, merging them into tables you already have:

```toml
[workspace.env]
ACTUAL_UNATTENDED = "on"
ACTUAL_CONFIG_DIR = "$HOME/.actualai/agents"

[agent_defaults]
append_fragments = ["actual-guardrails"]
```

Then reload the city, run the fix, and read what the check found:

```bash
gc reload
gc doctor --check actual:setup --fix --check-timeout 10m
gc doctor --check actual:setup --verbose
```

A finished setup reads `✓ actual:setup — ready: CLI, plugin and agent settings in place`, followed by the rigs whose rules are under the checks. Until a rig has `.actual/rules`, nothing is checked; the plugin's `adr-bootstrap` skill finds or drafts a repository's ADRs and writes their rule files.

## Agent settings

- **`ACTUAL_UNATTENDED = "on"`.** Without it, a check that finds a conflict in a Codex agent's turn ends the turn to ask a person who isn't there. With it, the agent is sent back to fix the change.
- **`ACTUAL_CONFIG_DIR`.** Agents get a CLI config folder of their own, so your own `actual login`, if you have one, never reaches their sessions. gc expands `$HOME` against its own environment when it starts a session. The fix writes the folder's settings: runner `codex-cli`, telemetry off and update checks off, plus your own `model` when you've set one. Update checks stay off so an agent session never upgrades the CLI or rewrites the `hooks.json` it shares with you.
- **The `actual-guardrails` fragment.** It tells agents that a task can't waive a decision record, so a stopped turn means build the version that follows the rule and say which rule changed the result.

## The check

`gc doctor` runs it with its other checks, or alone with `--check actual:setup`; `--verbose` adds one line per finding. Outside gc, run `python3 assets/scripts/actual_doctor.py check` in your city (or with `--city <dir>`), with `--json` for one JSON object.

| Finding | Reads | Warning or failure |
|---|---|---|
| The CLI | `actual --version`, and `MIN_CLI_VERSION` in the plugin copy the hooks run | Fails when `actual` isn't on PATH, or is older than the installed plugin needs (0.20.0 for plugin 3.7) |
| The plugin | `~/.codex/hooks.json`, or `$CODEX_HOME/hooks.json` | Fails when no Stop hook runs the plugin's change check, or the plugin copy it runs is gone |
| Codex's trust | The hook's `[hooks.state]` entry in Codex's `config.toml` | A note only: gc accepts Codex's hook review itself in the sessions it starts, so only your own sessions wait for you to trust the hooks |
| Your sign-in | `actual whoami` | Warns when you're signed in to Actual AI: a signed-in CLI adds any checkout holding decisions to your organization by itself and uploads its `docs/adr/` |
| The agents | `[workspace.env]` and `[agent_defaults]` through `gc config show --json`, then `actual config show` and `actual whoami` on the agents' folder | Warns when `ACTUAL_UNATTENDED` isn't `on`, the fragment isn't appended, the agents have no folder of their own, its settings are incomplete, or it's signed in |
| Each rig | `actual rules ls --json <rig>` and git | Warns when a rules file doesn't parse, or `.actual/rules` isn't committed or isn't on `origin/main`. A rig with no rules is a note |

It follows gc doctor's protocol: exit 0 when every finding is `ok` or `note`, 1 on a warning and 2 on a failure, with the summary on the first line. It only reads: it installs nothing, asks no model anything, and runs the CLI with `ACTUAL_NO_UPDATE_CHECK=1`.

## The fix

`gc doctor --fix` runs it when the check isn't `ok`, and it installs only what the check finds missing, in this order:

1. **The CLI.** With Homebrew installed, `brew install actual-software/actual/actual`, or `brew upgrade` for an older Homebrew install. Otherwise npm, into your own folder: `npm install --global --prefix ~/.local @actualai/actual`, which needs `~/.local/bin` on your PATH. A CLI that's too old and was installed some other way is left alone, and the fix prints the CLI's own upgrade command.
2. **The plugin.** `codex plugin marketplace add actual-software/actual-plugin`, `codex plugin add actual@actual-ai`, then `actual plugin update --agent codex`, which writes the plugin's hooks into Codex's `hooks.json`.
3. **The agents' CLI config,** in the folder `ACTUAL_CONFIG_DIR` names. With no `ACTUAL_CONFIG_DIR` in `city.toml`, this step is skipped and the check says what to add.

It never uses sudo, never waits for input and never edits `city.toml`. gc 1.5.0 runs a fix with no terminal and shows its output only when the fix fails, so each install and config command the fix runs goes, with its output and exit status, to `.gc/runtime/packs/actual/setup-fix.log` in the city. A check and its fix share gc doctor's per-check budget, 60 seconds by default, which a Homebrew install can outlast; `--check-timeout 10m` gives it room. When the fix fails, [`doctor/setup/help.md`](doctor/setup/help.md) has each step to run by hand.

## Limits

- A model judges each rule against the diff. It can miss a break or flag one that isn't there.
- After three blocks in one turn, the plugin lets the change stand.
- Each check sends the diff and the rules' text to the model through your own Codex sign-in.
- No native Windows: WSL 2 only. Linux needs glibc 2.39 or newer.

## Tests

From a clone of this repository:

```bash
python3 -m unittest discover -s actual/tests
```

They build a temporary home, city and rig, with stand-ins for `actual`, `gc`, `codex`, `npm`, `brew` and `sudo`, so they install nothing and need no network. The fix's tests check each install and config command it runs, and that it never calls sudo.

## License

Apache-2.0; see [LICENSE](LICENSE).
