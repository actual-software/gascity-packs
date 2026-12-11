# actual

The [Actual AI plugin](https://github.com/actual-software/actual-plugin) checks each Claude Code or Codex turn's changes against a rig's architecture decision records (ADRs), using the [Actual CLI](https://docs.actual.ai/install-cli). This pack gets that working for a city's agents, in whichever of the two they run: a `gc doctor` check that reads every piece of the setup, a fix that installs what's missing, and a prompt fragment that tells agents how to act on a check.

Each piece fails quietly on its own. Without the CLI, the plugin or the agents' settings, the agent starts and works as before, with nothing checked, so the check is the way to know the guardrails are on.

## Contents

| Path | Role |
|---|---|
| `doctor/setup/` | The `actual:setup` check (`run.sh`), its fix (`fix.sh`) and each step by hand for a fix that fails (`help.md`). |
| `assets/scripts/actual_doctor.py` | The check and the fix. Standard library only, so Apple's Python 3.9 runs it. |
| `template-fragments/actual-guardrails.template.md` | The `actual-guardrails` fragment. Agents get it once `city.toml` names it. |
| `tests/` | Unit tests for the check and the fix. `tests/fixtures/ascii-art/` holds a sample rig's decision in the two files `actual adr create` writes, its record under `docs/adr/` and its rule file under `.actual/rules/`, and two fixture diffs go with it: one breaks its width rule and one follows every rule. |

No agents, formulas, orders or imports, so it installs alone on any city.

## Requirements

- gc 1.5.0 or newer, and Python 3.9 or newer.
- Claude Code 2.1.76 or newer, or Codex, installed and signed in, for each of the two the city's agents run. The plugin runs inside them, and gc's agents share your own Claude Code and Codex settings.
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

- **`ACTUAL_UNATTENDED = "on"`.** Without it, a check that finds a conflict in an agent's turn stops to ask a person who isn't there: a dialog in Claude Code, a stopped turn in Codex. With it, the agent is sent back to fix the change, and in Claude Code the plugin also answers the plan approval dialog, approving a plan once its plan check passes it or can't run, so an agent in plan mode never waits on a person.
- **`ACTUAL_CONFIG_DIR`.** Agents get a CLI config folder of their own, so your own `actual login`, if you have one, never reaches their sessions. gc expands `$HOME` against its own environment when it starts a session. The fix writes the folder's settings: telemetry off and update checks off, plus your own `model` when you've set one. It sets no runner, so each agent's checks run on that agent's own CLI first, `claude` in Claude Code and `codex` in Codex, and one folder serves a city that runs both. Update checks stay off so an agent session never upgrades the CLI or rewrites the `hooks.json` it shares with you.
- **The `actual-guardrails` fragment.** It tells agents to change the work until it follows every rule a check names, to raise a task or a rule they can't reconcile with the people and agents they work with, through whatever channel they have, and to leave overrides and rule edits to the decision's owners. It also says where the install steps are when the plugin is missing.

## The check

`gc doctor` runs it with its other checks, or alone with `--check actual:setup`; `--verbose` adds one line per finding. Outside gc, run `python3 assets/scripts/actual_doctor.py check` in your city (or with `--city <dir>`), with `--json` for one JSON object.

It reads the plugin in each of Claude Code and Codex that the city's agents run: gc's provider for each agent (or the workspace's), followed through its `base` to the built-in it wraps, the way gc resolves it. When the city's config can't be read, it reads each of the two that's on PATH.

| Finding | Reads | Warning or failure |
|---|---|---|
| The CLI | `actual --version`, and `MIN_CLI_VERSION` in each plugin copy the agents run | Fails when `actual` isn't on PATH, or is older than an installed plugin needs (0.20.0 for plugin 3.7) |
| The agents' hosts | Each agent's provider, through `gc config show --json` | Warns when no agent runs Claude Code or Codex. Agents on any other provider are a note, since the plugin can't check them |
| The plugin in Claude Code | `claude plugin list --json` | Fails when the plugin isn't installed for your user (a project-scope install reaches one project), is turned off, or its copy is gone |
| The plugin in Codex | `~/.codex/hooks.json`, or `$CODEX_HOME/hooks.json` | Fails when no Stop hook runs the plugin's change check, or the plugin copy it runs is gone |
| Codex's trust | The hook's `[hooks.state]` entry in Codex's `config.toml` | A note only: gc accepts Codex's hook review itself in the sessions it starts, so only your own sessions wait for you to trust the hooks |
| Your sign-in | `actual whoami` | Warns when you're signed in to Actual AI: a signed-in CLI adds any checkout holding decisions to your organization by itself and uploads its `docs/adr/` |
| The agents | `[workspace.env]` and `[agent_defaults]` through `gc config show --json`, then `actual config show` and `actual whoami` on the agents' folder | Warns when `ACTUAL_UNATTENDED` isn't `on`, the fragment isn't appended, the agents have no folder of their own, its telemetry or update checks are on, or it's signed in. A runner pinned there is a note |
| Each rig | `actual rules ls --json <rig>` and git | Warns when a rules file doesn't parse, or `.actual/rules` isn't committed or isn't on `origin/main`. A rig with no rules is a note |

It follows gc doctor's protocol: exit 0 when every finding is `ok` or `note`, 1 on a warning and 2 on a failure, with the summary on the first line. It only reads: it installs nothing, asks no model anything, and runs the CLI with `ACTUAL_NO_UPDATE_CHECK=1`.

## The fix

`gc doctor --fix` runs it when the check isn't `ok`, and it installs only what the check finds missing, in this order:

1. **The CLI.** With Homebrew installed, `brew install actual-software/actual/actual`, or `brew upgrade` for an older Homebrew install. Otherwise npm, into your own folder: `npm install --global --prefix ~/.local @actualai/actual`, which needs `~/.local/bin` on your PATH. A CLI that's too old and was installed some other way is left alone, and the fix prints the CLI's own upgrade command.
2. **The plugin**, in each of Claude Code and Codex that the city's agents run.
   - Claude Code: `claude plugin marketplace add actual-software/actual-plugin`, then `claude plugin install actual@actual-ai --scope user`. The add runs only when `claude plugin marketplace list` lacks `actual-ai`, since re-adding a marketplace Claude Code already has rewrites its entry in your settings and turns its auto-update off. A plugin that's installed but turned off gets `claude plugin enable actual@actual-ai --scope user` instead. Claude Code loads the plugin's hooks itself.
   - Codex: `codex plugin marketplace add actual-software/actual-plugin`, `codex plugin add actual@actual-ai`, then `actual plugin update --agent codex`, which writes the plugin's hooks into Codex's `hooks.json`.
3. **The agents' CLI config,** in the folder `ACTUAL_CONFIG_DIR` names. With no `ACTUAL_CONFIG_DIR` in `city.toml`, this step is skipped and the check says what to add.

It never uses sudo, never waits for input and never edits `city.toml`. gc 1.5.0 runs a fix with no terminal and shows its output only when the fix fails, so each install and config command the fix runs goes, with its output and exit status, to `.gc/runtime/packs/actual/setup-fix.log` in the city. A check and its fix share gc doctor's per-check budget, 60 seconds by default, which a Homebrew install can outlast; `--check-timeout 10m` gives it room. When the fix fails, [`doctor/setup/help.md`](doctor/setup/help.md) has each step to run by hand.

## Limits

- A model judges each rule against the diff. It can miss a break or flag one that isn't there.
- After three blocks in one turn, the plugin lets the change stand.
- Each check sends the diff and the rules' text to the model through the agent's own sign-in, Claude Code's or Codex's, unless the agents' CLI config names another runner.
- No native Windows: WSL 2 only. Linux needs glibc 2.39 or newer.

## Tests

From a clone of this repository:

```bash
python3 -m unittest discover -s actual/tests
```

They build a temporary home, city and rig, with stand-ins for `actual`, `gc`, `claude`, `codex`, `npm`, `brew` and `sudo`, so they install nothing and need no network. The fix's tests check each install and config command it runs, and that it never calls sudo.

## License

Apache-2.0; see [LICENSE](LICENSE).
