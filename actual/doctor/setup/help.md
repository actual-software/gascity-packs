# actual:setup by hand

These are the steps `gc doctor --check actual:setup --fix` runs. Run them yourself when the fix fails. Its log, `.gc/runtime/packs/actual/setup-fix.log` in the city, shows the step that stopped and its output.

## The CLI

With Homebrew:

```bash
brew install actual-software/actual/actual
```

With npm, into your own folder:

```bash
npm install --global --prefix "$HOME/.local" @actualai/actual
export PATH="$HOME/.local/bin:$PATH"
```

gc puts `~/.local/bin` first on the PATH it gives agents, so they find the CLI there. Add the `export` line to your shell profile too, so your own shell does. `actual --version` should print 0.20.0 or newer. [Install the CLI](https://docs.actual.ai/install-cli) covers signed release downloads, and a source build for Linux with a glibc older than 2.39.

## The plugin in Claude Code

For a city whose agents run Claude Code:

```bash
claude plugin marketplace add actual-software/actual-plugin
claude plugin install actual@actual-ai --scope user
```

Skip the first line when `claude plugin marketplace list` already shows `actual-ai`: re-adding it rewrites its entry in your settings and turns its auto-update off. If `claude plugin list` shows the plugin turned off, `claude plugin enable actual@actual-ai --scope user` turns it on. Claude Code loads the plugin's hooks itself, so there's nothing more to run. In a Claude Code session, `/plugin marketplace add actual-software/actual-plugin` and `/plugin install actual@actual-ai` do the same. [Install the plugin](https://docs.actual.ai/install-plugin) covers both agents.

## The plugin in Codex

For a city whose agents run Codex:

```bash
codex plugin marketplace add actual-software/actual-plugin
codex plugin add actual@actual-ai
actual plugin update --agent codex
```

Skip the first line when `codex plugin marketplace list` already shows `actual-ai`, and the second when `codex plugin list` shows `actual@actual-ai`: Codex refuses to add a marketplace again from another source, such as one added with `--ref`. The last command writes the plugin's hooks into `hooks.json` in Codex's home, `~/.codex` unless `CODEX_HOME` moves it. For your own sessions, start `codex` in a rig and choose **Trust all and continue**; gc accepts that review itself in the sessions it starts.

## Agents' homes moved in city.toml

When `city.toml` gives the agents a Claude Code or Codex home of their own with `CLAUDE_CONFIG_DIR` or `CODEX_HOME` under `[workspace.env]`, the plugin belongs in that home. Run each command above with the same value in front, as in `CODEX_HOME="$HOME/.codex-agents" codex plugin add actual@actual-ai`. Create a Codex home first with `mkdir -p`, since Codex won't start on one that doesn't exist.

## The agents' CLI config

Use the folder `city.toml` names in `ACTUAL_CONFIG_DIR` under `[workspace.env]`:

```bash
AGENTS_DIR="$HOME/.actualai/agents"
ACTUAL_CONFIG_DIR="$AGENTS_DIR" actual config set telemetry.enabled false
ACTUAL_CONFIG_DIR="$AGENTS_DIR" actual config set update_check.enabled false
```

Leave the runner unset, so each agent's checks run on that agent's own CLI: `claude` in Claude Code, `codex` in Codex. To have every agent's checks ask one model, `ACTUAL_CONFIG_DIR="$AGENTS_DIR" actual config set model <name>`; without one, each agent's default model judges them.

## city.toml

```toml
[workspace.env]
ACTUAL_UNATTENDED = "on"
ACTUAL_CONFIG_DIR = "$HOME/.actualai/agents"

[agent_defaults]
append_fragments = ["actual-guardrails"]
```

`ACTUAL_UNATTENDED` takes `on` in lowercase: the plugin reads no other spelling as on. Then `gc reload`.

## Checking the result

```bash
gc doctor --check actual:setup --verbose
```
