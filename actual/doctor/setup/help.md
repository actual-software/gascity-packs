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

Add that `export` line to your shell profile as well, then restart the city so its sessions get the new PATH. `actual --version` should print 0.20.0 or newer. [Install the CLI](https://docs.actual.ai/install-cli) covers signed release downloads, and a source build for Linux with a glibc older than 2.39.

## The plugin in Codex

```bash
codex plugin marketplace add actual-software/actual-plugin
codex plugin add actual@actual-ai
actual plugin update --agent codex
```

The last command writes the plugin's hooks into `~/.codex/hooks.json`. For your own sessions, start `codex` in a rig and choose **Trust all and continue**; gc accepts that review itself in the sessions it starts.

## The agents' CLI config

Use the folder `city.toml` names in `ACTUAL_CONFIG_DIR` under `[workspace.env]`:

```bash
AGENTS_DIR="$HOME/.actualai/agents"
ACTUAL_CONFIG_DIR="$AGENTS_DIR" actual config set runner codex-cli
ACTUAL_CONFIG_DIR="$AGENTS_DIR" actual config set telemetry.enabled false
ACTUAL_CONFIG_DIR="$AGENTS_DIR" actual config set update_check.enabled false
```

To have the agents' checks ask a particular model, `ACTUAL_CONFIG_DIR="$AGENTS_DIR" actual config set model <name>`; without one, Codex's default model judges them.

## city.toml

```toml
[workspace.env]
ACTUAL_UNATTENDED = "on"
ACTUAL_CONFIG_DIR = "$HOME/.actualai/agents"

[agent_defaults]
append_fragments = ["actual-guardrails"]
```

Then `gc reload`.

## Checking the result

```bash
gc doctor --check actual:setup --verbose
```
