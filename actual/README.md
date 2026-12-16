<p align="center">
  <a href="https://actual.ai/developers">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/actual-software/actual-plugin/03e1b0996dfae64cdacdc25ac33c9bb442a0b8e8/assets/logo-white-text.png">
      <img src="https://raw.githubusercontent.com/actual-software/actual-plugin/03e1b0996dfae64cdacdc25ac33c9bb442a0b8e8/assets/logo-black-text.png" alt="Actual AI" width="240">
    </picture>
  </a>
</p>

<h1 align="center">Architectural guardrails for Gas City agents</h1>

<p align="center"><strong>Align every agent in your city with your architecture decisions</strong></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <a href="https://docs.actual.ai"><img src="https://img.shields.io/badge/docs-docs.actual.ai-black" alt="Docs"></a>
</p>

The [Actual AI plugin](https://github.com/actual-software/actual-plugin) checks each Claude Code or Codex turn against a repository's architecture decision records (ADRs) and sends a change that breaks one back to the agent. This [Gas City](https://github.com/gastownhall/gascity) pack sets it up for your city's agents, in whichever of the two they run:

- **A `gc doctor` check, `actual:setup`,** reads every piece the guardrails need: the [Actual CLI](https://docs.actual.ai/install-cli), the plugin, the agents' settings and each rig's rules. A missing piece fails quietly, leaving an agent to work as before with nothing checked, so the check is how you know the guardrails are on.
- **Its fix** installs what's missing (the CLI, the plugin and the agents' CLI config) without sudo or prompts.
- **A prompt fragment** tells agents how to act on a check.

## Getting started

### 1. Check the requirements

- gc 1.5.0 or newer, and Python 3.9 or newer.
- Claude Code 2.1.76 or newer, or Codex, installed and signed in. The check and its fix cover whichever of the two your agents run, skipping one that isn't installed, since no agent can start in it. gc's agents share your own Claude Code and Codex settings, unless `CLAUDE_CONFIG_DIR` or `CODEX_HOME` under `[workspace.env]` gives them a home of their own, which the check and fix then use.
- macOS, or Linux with glibc 2.39 or newer (Ubuntu 24.04 and later). On Windows, WSL 2.
- Homebrew or npm, for the fix to install the CLI.

### 2. Import the pack

Import it at city scope, pinned to a commit on `main` that has this folder:

```bash
gc import add https://github.com/actual-software/gascity-packs/tree/main/actual --version sha:<commit>
```

Always pin a `sha:`. Tags in this repository cover every pack in it, so a version range can resolve to a commit with no `actual/` folder.

### 3. Turn it on for your agents

Add these lines to `city.toml`, merging them into tables you already have:

```toml
[workspace.env]
ACTUAL_UNATTENDED = "on"
ACTUAL_CONFIG_DIR = "$HOME/.actualai/agents"

[agent_defaults]
append_fragments = ["actual-guardrails"]
```

`ACTUAL_UNATTENDED` sends an agent back to fix a change a check blocks, where the check would otherwise wait for a person who isn't there. It takes `on` in lowercase, the only spelling the plugin reads. `ACTUAL_CONFIG_DIR` gives the agents a CLI config folder of their own, which the fix sets up, so your own `actual login` never reaches their sessions. `append_fragments` adds the guardrails fragment to your agents' prompts.

### 4. Install and check

```bash
gc reload
gc doctor --check actual:setup --fix --check-timeout 10m
gc doctor --check actual:setup --verbose
```

`--check-timeout 10m` gives a Homebrew install time to finish. A finished setup reads `✓ actual:setup — ready: CLI, plugin and agent settings in place`, followed by the rigs whose rules are under the checks. When the fix fails, `.gc/runtime/packs/actual/setup-fix.log` in the city shows the command that stopped, and [`doctor/setup/help.md`](doctor/setup/help.md) has each step to run by hand.

### 5. Set up your decisions

In each rig, run `/actual:adr-bootstrap` in Claude Code, or ask an agent to "set up this repository's ADRs". It converts the ADRs the repository already has, drafts the ones you pick for what they don't cover, and writes their rule files under `.actual/rules/`. Commit and push them. A rig with no rules is never checked.

## Use

Once `actual:setup` reads ready, the checks run on their own in every rig with rules. Each `gc doctor` run includes the check, so a CLI or plugin that goes missing shows up there.

- A model judges each rule against the change. It can miss a break or flag one that isn't there, and after three blocks in one turn the plugin lets the change stand.
- Each check sends the change and the rules' text to the model through the agent's own Claude Code or Codex sign-in, unless you name another runner in the agents' CLI config.

[docs.actual.ai](https://docs.actual.ai) covers the plugin and the CLI, from overrides and settings to troubleshooting and writing decisions.

## License

[MIT](LICENSE)
