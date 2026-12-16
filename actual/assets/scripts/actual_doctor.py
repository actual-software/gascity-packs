#!/usr/bin/env python3
"""The actual pack's gc doctor check and its fix.

    actual_doctor.py check [--city DIR] [--json]   what doctor/setup/run.sh runs
    actual_doctor.py fix [--city DIR]              what doctor/setup/fix.sh runs

The Actual AI plugin checks a Claude Code or Codex turn's changes against a
rig's architecture decision records with the Actual CLI. Each piece of that
setup fails quietly on its own: the agent starts and works as before, with
nothing checked. So the check reads each piece where it lives, for each of
Claude Code and Codex that the city's agents run (gc's provider for each agent,
followed to its built-in family):

* the Actual CLI on PATH, at or above the version the installed plugin needs;
* in Claude Code, the plugin installed for your user and turned on;
* in Codex, the plugin's hooks in Codex's hooks.json, and the copy they run;
* the city's agent settings: ACTUAL_UNATTENDED, the actual-guardrails
  fragment, and a CLI config folder of the agents' own, with its settings;
* each rig's .actual/rules: parsed, committed and on origin/main.

When Claude Code or Codex isn't on PATH, no agent can start in it, so the check
and the fix skip it with a note; the check fails only when none of the ones the
city's agents run is on PATH.

It speaks gc doctor's protocol: exit 0 when everything is in place, 1 when a
piece is missing or unconfirmed, 2 when no check can run. The first line is the
summary, which names what the fix sets up and what needs you when pieces are
missing, and each later line one finding. It only reads, and it runs the CLI
with its update check off, so a doctor run never upgrades anything.

The fix installs only what the check finds missing, never with sudo and never
waiting on a terminal: the CLI (Homebrew where it's installed, otherwise npm
into ~/.local), then the plugin through each agent's own plugin commands (and
`actual plugin update` for Codex's hooks), then the agents' CLI config. It never
edits city.toml. Each install and config command it runs goes to a log in the
city, with its output.

Standard library only, so Apple's Python 3.9 runs it.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

Version = Tuple[int, int, int]

# The plugin names the oldest CLI its hooks support; this is the floor when no
# installed plugin can be read.
FALLBACK_MIN_CLI: Version = (0, 20, 0)
FRAGMENT = "actual-guardrails"
BREW_FORMULA = "actual-software/actual/actual"
NPM_PACKAGE = "@actualai/actual"
MARKETPLACE_SOURCE = "actual-software/actual-plugin"
PLUGIN = "actual@actual-ai"
MARKETPLACE = PLUGIN.split("@")[1]
# The agents the plugin runs in, by gc's built-in provider family.
CLAUDE, CODEX = "claude", "codex"
HOSTS = {CLAUDE: "Claude Code", CODEX: "Codex"}
# What the agents' own CLI config holds. Update checks stay off so an agent
# session never upgrades the CLI or rewrites the hooks.json it shares with you.
# No runner: with none set, the CLI judges a check with the agent's own CLI
# first (claude in Claude Code, codex in Codex), so one folder serves both.
AGENT_SETTINGS = (("telemetry.enabled", "false"), ("update_check.enabled", "false"))
SUGGESTED_AGENT_DIR = "$HOME/.actualai/agents"
CHECK_TIMEOUT = 30
INSTALL_TIMEOUT = 540
LOG_NAME = "setup-fix.log"
FIX_COMMAND = "gc doctor --check actual:setup --fix --check-timeout 10m"

OK, NOTE, WARN, FAIL = "ok", "note", "warn", "FAIL"
EXIT = {OK: 0, NOTE: 0, WARN: 1, FAIL: 2}


class Finding:
    """One line of the check. A problem also names its piece, and the place that holds it when the summary should
    name that place once for several pieces (city.toml, a rig)."""

    def __init__(self, level: str, message: str, fixable: bool = False, piece: str = "", place: str = "") -> None:
        self.level = level
        self.message = message
        self.fixable = fixable
        self.piece = piece
        self.place = place

    def line(self) -> str:
        return f"{self.level:<5} {self.message}"


def run(cmd: List[str], env: Optional[Dict[str, str]] = None, cwd: Optional[Path] = None,
        timeout: int = CHECK_TIMEOUT) -> Tuple[int, str, str]:
    """Run a command with no stdin and return (exit, stdout, stderr); 127 when it isn't installed."""
    try:
        done = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, "", f"{cmd[0]} isn't installed or isn't on PATH"
    except subprocess.TimeoutExpired:
        return 124, "", f"{' '.join(cmd[:4])} took longer than {timeout}s"
    except OSError as err:
        return 126, "", f"{cmd[0]}: {err.strerror}"
    return done.returncode, done.stdout, done.stderr


def last_line(err: str, code: int) -> str:
    return (err.strip().splitlines() or [f"exit {code}"])[-1]


def cli_env(config_dir: Optional[str] = None, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """An environment for the CLI with its update check off, optionally on another config folder."""
    env = dict(os.environ if base is None else base)
    env["ACTUAL_NO_UPDATE_CHECK"] = "1"
    if config_dir is not None:
        env["ACTUAL_CONFIG_DIR"] = config_dir
        env.pop("ACTUAL_CONFIG", None)  # it wins over ACTUAL_CONFIG_DIR
    return env


def gc_env() -> Dict[str, str]:
    """The caller's environment without gc's per-session identity variables, which gc doctor sets."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GC_") or k == "GC_HOME"}


def parse_version(text: str) -> Optional[Version]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def shown(version: Version) -> str:
    return ".".join(str(n) for n in version)


def local_prefix() -> Path:
    return Path.home() / ".local"


def expand(value: str) -> str:
    """Expand $VAR and ${VAR} the way gc does for [workspace.env]: an unset variable reads as empty."""
    return re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: os.environ.get(m.group(1) or m.group(2), ""), value)


def own_config_dir() -> Path:
    """Your own CLI config folder: ACTUAL_CONFIG's folder, else ACTUAL_CONFIG_DIR, else the default."""
    if os.environ.get("ACTUAL_CONFIG"):
        return Path(os.environ["ACTUAL_CONFIG"]).parent
    if os.environ.get("ACTUAL_CONFIG_DIR"):
        return Path(os.environ["ACTUAL_CONFIG_DIR"])
    return Path.home() / ".actualai" / "actual"


def config_values(text: str) -> Dict[str, str]:
    """The `key: value` lines of `actual config show`, with nested keys joined by dots."""
    values: Dict[str, str] = {}
    parent = ""
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = re.match(r"^(\s*)([A-Za-z_][\w.]*):\s*(.*?)\s*$", raw)
        if not m:
            continue
        indent, key, value = m.groups()
        if not indent:
            parent = key if value == "" else ""
            if value:
                values[key] = value.strip("'\"")
        elif parent:
            values[f"{parent}.{key}"] = value.strip("'\"")
    return values


# --- what's installed -------------------------------------------------------


class Cli:
    """The Actual CLI as PATH finds it, or as the fix's npm route left it in ~/.local/bin."""

    def __init__(self, path_env: Optional[str] = None) -> None:
        self.path: Optional[str] = shutil.which("actual", path=path_env)
        self.on_path = self.path is not None
        if self.path is None:
            candidate = local_prefix() / "bin" / "actual"
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                self.path = str(candidate)
        self.version: Optional[Version] = None
        self.error = ""
        self.channel = ""
        self.upgrade = ""
        if self.path is None:
            return
        env = cli_env(base=dict(os.environ, PATH=path_env) if path_env else None)
        code, out, err = run([self.path, "--version"], env=env)
        self.version = parse_version(out) if code == 0 else None
        if self.version is None:
            self.error = last_line(err, code)
            return
        code, out, _ = run([self.path, "version", "--json"], env=env)
        try:
            about = json.loads(out) if code == 0 else {}
        except ValueError:
            about = {}
        if isinstance(about, dict):
            self.channel = str(about.get("channel") or "")
            self.upgrade = str(about.get("upgrade_command") or "")

    def in_local_prefix(self) -> bool:
        """Whether PATH finds it in ~/.local, where the fix's npm route installs."""
        if self.path is None:
            return False
        try:
            Path(self.path).parent.resolve().relative_to(local_prefix().resolve())
        except ValueError:
            return False
        return True


def copy_version(root: Optional[Path], manifest: str) -> Optional[str]:
    """The version in a plugin copy's manifest (.claude-plugin or .codex-plugin)."""
    try:
        data = json.loads((root / manifest / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return str(data.get("version")) if isinstance(data, dict) and data.get("version") else None


def copy_min_cli(root: Optional[Path]) -> Optional[Version]:
    """The oldest CLI a plugin copy's hooks support, from its MIN_CLI_VERSION line."""
    try:
        text = (root / "hooks" / "lib" / "bootstrap.sh").read_text(encoding="utf-8")
    except (OSError, TypeError):
        return None
    m = re.search(r"^MIN_CLI_VERSION=[\"']?(\d+\.\d+\.\d+)", text, re.MULTILINE)
    return parse_version(m.group(1)) if m else None


class ClaudePlugin:
    """The plugin as `claude plugin list` reports it: installed for your user, turned on, its copy on disk."""

    def __init__(self, path_env: Optional[str] = None) -> None:
        self.claude = shutil.which("claude", path=path_env)
        self.entry: Optional[dict] = None
        self.other_scopes: List[str] = []
        self.error = ""
        if self.claude is None:
            return
        env = dict(os.environ, PATH=path_env) if path_env else None
        code, out, err = run([self.claude, "plugin", "list", "--json"], env=env)
        try:
            listed = json.loads(out) if code == 0 else None
        except ValueError:
            listed = None
        if not isinstance(listed, list):
            self.error = last_line(err, code) if code else "it printed no list"
            return
        for item in listed:
            if isinstance(item, dict) and item.get("id") == PLUGIN:
                if item.get("scope") == "user":
                    self.entry = item
                else:
                    self.other_scopes.append(str(item.get("scope")))

    @property
    def root(self) -> Optional[Path]:
        path = (self.entry or {}).get("installPath")
        return Path(str(path)) if path else None

    def ready(self) -> bool:
        return bool(self.entry and self.entry.get("enabled") and self.root and self.root.is_dir())

    def plugin_version(self) -> Optional[str]:
        listed = (self.entry or {}).get("version")
        return copy_version(self.root, ".claude-plugin") or (str(listed) if listed else None)

    def min_cli(self) -> Optional[Version]:
        return copy_min_cli(self.root)


def codex_home() -> Path:
    given = os.environ.get("CODEX_HOME")
    return Path(given).expanduser() if given else Path.home() / ".codex"


CHANGE_CHECK = re.compile(r'(?:"([^"]*codex-plugin/current)"|(\S*codex-plugin/current))/hooks/impl-gate\.sh')


class Hooks:
    """The plugin's change check in Codex's hooks.json, and the plugin copy it runs."""

    def __init__(self) -> None:
        self.file = codex_home() / "hooks.json"
        self.key: Optional[str] = None
        self.current: Optional[Path] = None
        self.readable = True
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            self.readable = False
            return
        groups = ((data.get("hooks") or {}).get("Stop") or []) if isinstance(data, dict) else []
        for g, group in enumerate(groups):
            for i, hook in enumerate((group or {}).get("hooks") or []):
                m = CHANGE_CHECK.search(str((hook or {}).get("command", "")))
                if m:
                    # Codex keys its trust in a hook by <hooks.json>:<event>:<group>:<index>.
                    self.key = f"{self.file}:stop:{g}:{i}"
                    self.current = Path(expand(m.group(1) or m.group(2)))
                    return

    def plugin_version(self) -> Optional[str]:
        return copy_version(self.current, ".codex-plugin")

    def min_cli(self) -> Optional[Version]:
        return copy_min_cli(self.current)


def trusted(config_text: str, key: str) -> bool:
    """Whether config.toml holds a trusted_hash in the [hooks.state."<key>"] table."""
    header = f'[hooks.state."{key}"]'
    lines = config_text.splitlines()
    for n, line in enumerate(lines):
        if line.strip() == header:
            for body in lines[n + 1:]:
                if body.strip().startswith("["):
                    break
                if re.match(r'\s*trusted_hash\s*=\s*"[^"]+"', body):
                    return True
    return False


def find_city(given: Optional[str]) -> Optional[Path]:
    for candidate in (given, os.environ.get("GC_CITY_PATH")):
        if candidate:
            city = Path(candidate).expanduser().resolve()
            return city if (city / "city.toml").is_file() else None
    here = Path.cwd().resolve()
    for city in (here, *here.parents):
        if (city / "city.toml").is_file():
            return city
    return None


def provider_family(name: str, providers: Dict[str, dict], seen: Tuple[str, ...] = ()) -> str:
    """A provider's built-in family, walked the way gc's BuiltinFamily walks a custom provider's base.

    "builtin:X" names built-in X, "provider:X" the city's provider X, and a bare X the city's provider X
    (itself excluded) before built-in X. Only the claude and codex families matter here, so any other
    name comes back as itself and reads as neither.
    """
    spec = providers.get(name) if name not in seen else None
    if not isinstance(spec, dict):
        return name
    base = spec.get("Base")
    if base is None:
        command = str(spec.get("Command") or "")
        return name if name in HOSTS or command not in HOSTS else command
    base = str(base).strip()
    if base.startswith("builtin:"):
        return base[len("builtin:"):]
    if base.startswith("provider:"):
        return provider_family(base[len("provider:"):], providers, seen + (name,))
    return provider_family(base, providers, seen + (name,)) if base else ""


def city_config(city: Path) -> Tuple[Optional[dict], str]:
    code, out, err = run(["gc", "config", "show", "--json", "--city", str(city)], cwd=city, env=gc_env())
    if code != 0:
        return None, last_line(err, code)
    start = out.find("{")  # a config warning can print ahead of the payload
    try:
        payload = json.loads(out[start:]) if start >= 0 else None
    except ValueError:
        payload = None
    config = payload.get("config") if isinstance(payload, dict) else None
    return (config, "") if isinstance(config, dict) else (None, "gc config show printed no config")


class City:
    """The city's agent settings, as gc resolves them."""

    def __init__(self, given: Optional[str]) -> None:
        self.path = find_city(given)
        self.config: Optional[dict] = None
        self.error = ""
        if self.path is None:
            self.error = "no city found: run it inside your city, or pass --city"
            return
        self.config, reason = city_config(self.path)
        if self.config is None:
            self.error = f"couldn't read {self.path.name}'s config ({reason})"

    def env(self) -> Dict[str, str]:
        env = ((self.config or {}).get("Workspace") or {}).get("Env") or {}
        return {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}

    def fragments(self) -> List[str]:
        config = self.config or {}
        names: List[str] = []
        for key in ("AgentDefaults", "AgentsDefaults"):
            names += (config.get(key) or {}).get("AppendFragments") or []
        names += (config.get("Workspace") or {}).get("GlobalFragments") or []
        return [str(n) for n in names]

    def rigs(self) -> List[Tuple[str, Path]]:
        found = []
        for rig in (self.config or {}).get("Rigs") or []:
            if isinstance(rig, dict) and rig.get("Name") and rig.get("Path"):
                found.append((str(rig["Name"]), Path(str(rig["Path"]))))
        return found

    def hosts(self) -> Tuple[Dict[str, List[str]], List[str]]:
        """The plugin's agents (CLAUDE, CODEX) that the city's agents run, each with the names of the agents
        that run it, and the agents running neither.

        An agent with a start command of its own, such as gc's control dispatcher, runs no coding agent
        through a provider, so it counts as neither and isn't listed.
        """
        config = self.config or {}
        workspace = config.get("Workspace") or {}
        providers = config.get("Providers") or {}
        agents = [a for a in config.get("Agents") or [] if isinstance(a, dict)] or [{"Name": "workspace"}]
        found: Dict[str, List[str]] = {}
        others: List[str] = []
        for agent in agents:
            name = str(agent.get("Provider") or workspace.get("Provider") or "")
            if agent.get("StartCommand") or (not name and workspace.get("StartCommand")):
                continue
            family = provider_family(name, providers if isinstance(providers, dict) else {})
            label = str(agent.get("Name") or "?")
            if agent.get("Dir"):  # a rig's agent, which gc names <rig>/<agent>
                label = f"{agent['Dir']}/{label}"
            if family in HOSTS:
                found.setdefault(family, []).append(label)
            else:
                others.append(label)
        return {h: found[h] for h in HOSTS if h in found}, others

    def agent_dir(self) -> Tuple[Optional[str], str]:
        """The agents' CLI config folder from [workspace.env], expanded, or why it's unusable."""
        raw = self.env().get("ACTUAL_CONFIG_DIR", "").strip()
        if not raw:
            return None, "unset"
        value = expand(raw)
        if not os.path.isabs(value) or ".." in Path(value).parts:
            return None, f"ACTUAL_CONFIG_DIR = \"{raw}\" isn't an absolute path without '..', which the CLI needs"
        if Path(value).resolve() == own_config_dir().resolve():
            return None, f"ACTUAL_CONFIG_DIR = \"{raw}\" is your own CLI config folder, so agents share your sign-in"
        return value, ""


def floor_for(copies: List[Union[ClaudePlugin, Hooks]]) -> Tuple[Version, str]:
    """The CLI version the installed plugin copies need (the highest), and where that number came from."""
    floors = [(copy.min_cli(), copy.plugin_version()) for copy in copies]
    known = [(floor, version) for floor, version in floors if floor]
    if not known:
        return FALLBACK_MIN_CLI, f"the plugin's hooks need {shown(FALLBACK_MIN_CLI)} or newer"
    floor, version = max(known, key=lambda pair: pair[0])
    if version:
        return floor, f"plugin {version} needs {shown(floor)} or newer"
    return floor, f"the plugin needs {shown(floor)} or newer"


# --- the check --------------------------------------------------------------


def check_cli(cli: Cli, copies: List[Union[ClaudePlugin, Hooks]]) -> List[Finding]:
    floor, why = floor_for(copies)
    if cli.path is None:
        return [Finding(FAIL, "the Actual CLI isn't installed", fixable=True, piece="the CLI")]
    if cli.version is None:
        return [Finding(FAIL, f"{cli.path} --version gave no version ({cli.error})", piece="the CLI")]
    if not cli.on_path:
        return [Finding(FAIL, f"actual {shown(cli.version)} is in {Path(cli.path).parent}, which isn't on PATH, so "
                              "the plugin's hooks can't find it: add it to PATH in your shell profile, open a new "
                              "terminal, and restart the city so its sessions get the new PATH",
                        piece="the CLI's folder on PATH")]
    if cli.version < floor:
        fixable = cli.channel == "homebrew" or cli.in_local_prefix()
        return [Finding(FAIL, f"actual {shown(cli.version)} is older than {shown(floor)} ({why})", fixable=fixable,
                        piece="the CLI")]
    installed = f" by {cli.channel}" if cli.channel else ""
    return [Finding(OK, f"actual {shown(cli.version)} at {cli.path}{installed}; {why}")]


def check_claude(plugin: ClaudePlugin) -> List[Finding]:
    piece = "the plugin in Claude Code"
    if plugin.claude is None:
        return [Finding(FAIL, "Claude Code isn't on PATH, and the plugin runs inside Claude Code: install it first",
                        piece="Claude Code")]
    if plugin.error:
        return [Finding(FAIL, f"couldn't read Claude Code's plugins: claude plugin list --json failed "
                              f"({plugin.error})", piece=piece)]
    if plugin.entry is None:
        if plugin.other_scopes:
            scopes = ", ".join(plugin.other_scopes)
            why = f"is installed in Claude Code only at {scopes} scope, which reaches one project"
        else:
            why = "isn't installed in Claude Code"
        return [Finding(FAIL, f"the Actual plugin {why}, so Claude Code agents' changes aren't checked", fixable=True,
                        piece=piece)]
    if not plugin.entry.get("enabled"):
        return [Finding(FAIL, "the Actual plugin is turned off in Claude Code, so it checks nothing", fixable=True,
                        piece=piece)]
    if not plugin.root or not plugin.root.is_dir():
        return [Finding(FAIL, f"Claude Code lists the plugin at {plugin.root}, which doesn't exist: "
                              f"claude plugin uninstall {PLUGIN}, then run the fix", piece=piece)]
    return [Finding(OK, f"plugin {plugin.plugin_version() or '(version unknown)'} in Claude Code, installed for "
                        "your user and turned on")]


def check_codex(hooks: Hooks) -> List[Finding]:
    piece = "the plugin in Codex"
    if shutil.which("codex") is None:
        return [Finding(FAIL, "Codex isn't on PATH, and the plugin runs inside Codex: install Codex first",
                        piece="Codex")]
    if not hooks.readable:
        return [Finding(FAIL, f"{hooks.file} isn't valid JSON, so Codex runs none of its hooks: fix or move it",
                        piece="Codex's hooks.json")]
    if hooks.key is None:
        return [Finding(FAIL, f"{hooks.file} has no Actual change check, so Codex checks nothing", fixable=True,
                        piece=piece)]
    if not hooks.current or not hooks.current.is_dir():
        return [Finding(FAIL, f"the hooks run {hooks.current}, which doesn't exist", fixable=True, piece=piece)]
    found = [Finding(OK, f"plugin {hooks.plugin_version() or '(version unknown)'} in Codex, its hooks in "
                         f"{hooks.file}")]
    try:
        config_text = (codex_home() / "config.toml").read_text(encoding="utf-8")
    except OSError:
        config_text = ""
    resolved = f"{hooks.file.resolve()}{hooks.key[len(str(hooks.file)):]}"
    if trusted(config_text, hooks.key) or trusted(config_text, resolved):
        found.append(Finding(OK, "Codex trusts the change check in your own sessions"))
    else:
        found.append(Finding(NOTE, "your own Codex sessions haven't trusted the hooks yet (gc trusts them in the "
                                   "sessions it starts): start codex in a rig and choose Trust all and continue"))
    return found


def check_agents(city: City, cli: Optional[Cli]) -> List[Finding]:
    """The city's agent settings. Without a working CLI, only the parts in city.toml."""
    env = city.env()
    found: List[Finding] = []
    if env.get("ACTUAL_UNATTENDED", "").strip().lower() == "on":
        found.append(Finding(OK, "agents run unattended, so a conflict sends the agent back to fix it"))
    else:
        found.append(Finding(WARN, "ACTUAL_UNATTENDED isn't on for the city's sessions, so a conflict ends an agent's "
                                   "turn to ask a person who isn't there: add ACTUAL_UNATTENDED = \"on\" under "
                                   "[workspace.env] in city.toml", piece="ACTUAL_UNATTENDED", place="city.toml"))
    if FRAGMENT in city.fragments():
        found.append(Finding(OK, f"agents get the {FRAGMENT} fragment"))
    else:
        found.append(Finding(WARN, f"agents don't get the {FRAGMENT} fragment: add \"{FRAGMENT}\" to append_fragments "
                                   "under [agent_defaults] in city.toml", piece=f"the {FRAGMENT} fragment",
                             place="city.toml"))
    folder, why = city.agent_dir()
    if folder is None:
        if why == "unset":
            why = ("agents share your own CLI config and sign-in: add ACTUAL_CONFIG_DIR = "
                   f"\"{SUGGESTED_AGENT_DIR}\" under [workspace.env] in city.toml")
        found.append(Finding(WARN, why, piece="ACTUAL_CONFIG_DIR", place="city.toml"))
        return found
    if cli is None or cli.version is None:
        found.append(Finding(NOTE, f"the agents' CLI config in {folder} wasn't read, since the CLI can't run"))
        return found
    values = agent_values(cli, folder)
    missing = [f"{key} {value}" for key, value in AGENT_SETTINGS if values.get(key) != value]
    if missing:
        found.append(Finding(WARN, f"the agents' CLI config in {folder} lacks {', '.join(missing)}", fixable=True,
                             piece="the agents' CLI config"))
    else:
        found.append(Finding(OK, f"the agents' CLI config in {folder} has telemetry and update checks off"))
        runner, model = values.get("runner"), values.get("model")
        if runner:
            found.append(Finding(NOTE, f"the agents' CLI config pins runner {runner}, so every agent's checks run "
                                       f"on it{', asking ' + model if model else ''}"))
        elif model:
            found.append(Finding(NOTE, f"agents' checks ask {model}"))
        else:
            found.append(Finding(NOTE, "each agent's checks run on its own CLI and default model (claude in Claude "
                                       f"Code, codex in Codex); ACTUAL_CONFIG_DIR=\"{folder}\" actual config set "
                                       "model <name> picks one model for all"))
    if Path(folder, "config.yaml").is_file():
        code, _, _ = run([cli.path or "actual", "whoami"], env=cli_env(folder))
        if code == 0:
            found.append(Finding(WARN, f"the agents' CLI config in {folder} is signed in to Actual AI, so agents "
                                       "add the checkouts they work in to your organization: "
                                       f"ACTUAL_CONFIG_DIR=\"{folder}\" actual logout",
                                 piece="the agents' Actual AI sign-in"))
    return found


def agent_values(cli: Cli, folder: str) -> Dict[str, str]:
    """The agents' CLI settings. A folder with no config.yaml holds none, and isn't created by reading it."""
    if not Path(folder, "config.yaml").is_file():
        return {}
    code, out, _ = run([cli.path or "actual", "config", "show"], env=cli_env(folder))
    return config_values(out) if code == 0 else {}


def git(rig: Path, *args: str) -> Tuple[int, str]:
    code, out, _ = run(["git", "-C", str(rig), *args])
    return code, out.strip()


def check_rig(name: str, rig: Path, cli: Cli) -> Tuple[List[Finding], bool]:
    """Findings for one rig, and whether its decision records are under the checks."""
    if not (rig / ".actual" / "rules").exists():
        return [Finding(NOTE, f"{name}: no .actual/rules, so nothing there is checked")], False
    code, out, err = run([cli.path or "actual", "rules", "ls", "--json", str(rig)], env=cli_env())
    try:
        listed = json.loads(out) if code == 0 else None
    except ValueError:
        listed = None
    if not isinstance(listed, dict):
        return [Finding(WARN, f"{name}: actual rules ls couldn't read .actual/rules ({last_line(err, code)})",
                        piece=".actual/rules", place=name)], False
    summary = listed.get("summary") or {}
    docs, rules, errors = summary.get("documents", 0), summary.get("rules", 0), summary.get("errors", 0)
    if not docs:
        return [Finding(WARN, f"{name}: .actual/rules holds no document with a rules section, so nothing is "
                              "checked", piece=".actual/rules", place=name)], False
    found = [Finding(OK, f"{name}: {docs} ADR{'s' if docs != 1 else ''}, {rules} rules under the checks")]
    if errors:
        found.append(Finding(WARN, f"{name}: {errors} file(s) in .actual/rules don't parse and aren't enforced; "
                                   f"actual rules ls {rig} names them", piece=".actual/rules", place=name))
    code, tracked = git(rig, "ls-files", "--", ".actual/rules")
    if code != 0 or not tracked:
        found.append(Finding(WARN, f"{name}: .actual/rules isn't committed, so worktrees your agents work in won't "
                                   "have it: git add .actual/rules and commit", piece=".actual/rules", place=name))
    elif git(rig, "rev-parse", "--verify", "-q", "refs/remotes/origin/main")[0] == 0:
        if not git(rig, "ls-tree", "refs/remotes/origin/main", "--", ".actual/rules")[1]:
            found.append(Finding(WARN, f"{name}: .actual/rules isn't on origin/main, so worktrees started from it "
                                       "won't have it: git push origin main", piece=".actual/rules", place=name))
    return found, True


def check_rigs(city: City, cli: Cli) -> List[Finding]:
    found: List[Finding] = []
    governed = 0
    for name, path in city.rigs():
        rig_found, ok = check_rig(name, path, cli)
        found.extend(rig_found)
        governed += ok
    if not governed:
        found.append(Finding(NOTE, "no rig has .actual/rules yet, so no change is checked until one does; the "
                                   "plugin's adr-bootstrap skill writes them"))
    return found


def plugin_hosts(city: City, path_env: Optional[str] = None) -> Tuple[List[str], Dict[str, List[str]], List[str]]:
    """Where to set the plugin up: the agents the city runs that are on PATH; those that aren't, each with the
    city's agents that run it; and the city's agents running neither. With no readable city, those on PATH."""
    if city.config is None:
        return [h for h in HOSTS if shutil.which(h, path=path_env)], {}, []
    runs, others = city.hosts()
    absent = {h: agents for h, agents in runs.items() if shutil.which(h, path=path_env) is None}
    return [h for h in runs if h not in absent], absent, others


def few(names: List[str]) -> str:
    return ", ".join(names[:3]) + (", …" if len(names) > 3 else "")


def skipped(host: str, agents: List[str], by: str) -> str:
    return (f"{HOSTS[host]} isn't on PATH, so the {by} skips it, and the {len(agents)} agent(s) that run it can't "
            f"start: {few(agents)}")


def check_hosts(city: City, hosts: List[str], absent: Dict[str, List[str]], others: List[str]) -> List[Finding]:
    if not hosts and absent:
        if len(absent) == 1:
            host = HOSTS[next(iter(absent))]
            return [Finding(FAIL, f"{host} isn't on PATH, and the plugin runs inside {host}: install it first",
                            piece=host)]
        return [Finding(FAIL, "neither Claude Code nor Codex is on PATH, and the plugin runs inside one of them: "
                              "install one of them first", piece="Claude Code or Codex")]
    if not hosts:
        if city.config is None:
            return [Finding(FAIL, "neither Claude Code nor Codex is on PATH, and the plugin runs inside one of them",
                            piece="Claude Code or Codex")]
        return [Finding(WARN, "none of the city's agents runs Claude Code or Codex, the two agents the plugin works "
                              "in, so no change is checked", piece="the city's agents")]
    found = [Finding(NOTE, skipped(host, agents, "check")) for host, agents in absent.items()]
    if others:
        found.append(Finding(NOTE, f"{len(others)} agent(s) run neither Claude Code nor Codex, so the plugin can't "
                                   f"check their changes: {few(others)}"))
    return found


def survey(city_given: Optional[str]) -> List[Finding]:
    city = City(city_given)
    hosts, absent, others = plugin_hosts(city)
    claude = ClaudePlugin() if CLAUDE in hosts else None
    codex = Hooks() if CODEX in hosts else None
    cli = Cli()
    findings = check_cli(cli, [copy for copy in (claude, codex) if copy is not None])
    if claude is not None:
        findings += check_claude(claude)
    if codex is not None:
        findings += check_codex(codex)
    findings += check_hosts(city, hosts, absent, others)
    works = cli.version is not None
    if city.config is None:
        findings.append(Finding(WARN, f"{city.error}, so the agents' settings and the rigs weren't checked",
                                piece="city.toml"))
    else:
        findings += check_agents(city, cli if works else None)
        if works:
            findings += check_rigs(city, cli)
        else:
            findings.append(Finding(NOTE, "the rigs weren't checked, since the CLI can't run"))
    if not hosts and not absent:  # the fix stops at once, with no agent to set up
        for f in findings:
            f.fixable = False
    return findings


def joined(names: List[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def named(problems: List[Finding]) -> Tuple[str, int]:
    """The problems' pieces as one phrase, each named once and those in one place together, and how many."""
    places: Dict[str, List[str]] = {}
    for f in problems:
        pieces = places.setdefault(f.place, [])
        name = f.piece or f.message
        if name not in pieces:
            pieces.append(name)
    phrase = joined([joined(pieces) + (f" in {place}" if place else "") for place, pieces in places.items()])
    return phrase, sum(len(pieces) for pieces in places.values())


def summarize(findings: List[Finding]) -> Tuple[int, str]:
    code = max(EXIT[f.level] for f in findings)
    problems = [f for f in findings if f.level in (WARN, FAIL)]
    if len(problems) == 1:
        hint = f" ({FIX_COMMAND} sets it up)" if problems[0].fixable else ""
        return code, f"not ready: {problems[0].message}{hint}"
    if problems:
        parts: List[str] = []
        fixes = [f for f in problems if f.fixable]
        if fixes:
            parts.append(f"the fix sets up {named(fixes)[0]} ({FIX_COMMAND})")
        yours = [f for f in problems if not f.fixable]
        if yours:
            phrase, count = named(yours)
            parts.append(f"{phrase} {'needs' if count == 1 else 'need'} you (--verbose says how)")
        return code, "not ready: " + "; ".join(parts)
    rigs = [f.message.split(":")[0] for f in findings if f.level == OK and "under the checks" in f.message]
    where = f"checks on for {', '.join(rigs)}" if rigs else "no rig has rules yet"
    return code, f"ready: CLI, plugin and agent settings in place; {where}"


def check(city_given: Optional[str], as_json: bool) -> int:
    findings = survey(city_given)
    code, summary = summarize(findings)
    if as_json:
        print(json.dumps({"exit": code, "summary": summary,
                          "findings": [{"level": f.level, "message": f.message, "fixable": f.fixable}
                                       for f in findings]}, indent=2))
    else:
        print(summary)
        for f in findings:
            print(f.line())
    return code


# --- the fix ----------------------------------------------------------------


class FixLog:
    """Prints each step and keeps a copy in the pack's state folder in the city."""

    def __init__(self, city: City) -> None:
        state = os.environ.get("GC_PACK_STATE_DIR")
        if not state and city.path is not None:
            state = str(city.path / ".gc" / "runtime" / "packs" / "actual")
        self.path: Optional[Path] = Path(state) / LOG_NAME if state else None
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                self.path = None

    def write(self, text: str) -> None:
        print(text, flush=True)
        if self.path is not None:
            try:
                with self.path.open("a", encoding="utf-8") as log:
                    log.write(text + "\n")
            except OSError:
                pass

    def command(self, cmd: List[str], env: Dict[str, str], timeout: int = INSTALL_TIMEOUT,
                env_note: str = "") -> bool:
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.write(f"{stamp} $ {env_note}{shlex.join(cmd)}")
        code, out, err = run(cmd, env=env, timeout=timeout)
        for line in (out + err).strip().splitlines()[-40:]:
            self.write(f"    {line}")
        self.write(f"    exit {code}")
        return code == 0


def install_env() -> Dict[str, str]:
    """The fix's environment: no prompts from Homebrew, npm or the CLI's update notice."""
    env = dict(os.environ)
    env.update({"HOMEBREW_NO_ENV_HINTS": "1", "NONINTERACTIVE": "1", "npm_config_update_notifier": "false",
                "npm_config_fund": "false", "npm_config_audit": "false"})
    local_bin = str(local_prefix() / "bin")
    if local_bin not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = local_bin + os.pathsep + env.get("PATH", "")
    return env


def fix_cli(log: FixLog, env: Dict[str, str], copies: List[Union[ClaudePlugin, Hooks]]) -> Optional[Cli]:
    floor, why = floor_for(copies)
    cli = Cli(env["PATH"])
    if cli.version is not None and cli.version >= floor:
        log.write(f"CLI: actual {shown(cli.version)} is in place ({why})")
        return cli
    brew, npm = shutil.which("brew", path=env["PATH"]), shutil.which("npm", path=env["PATH"])
    prefix = str(local_prefix())
    if cli.path is None:
        if brew:
            cmd = [brew, "install", BREW_FORMULA]
        elif npm:
            cmd = [npm, "install", "--global", "--prefix", prefix, NPM_PACKAGE]
        else:
            log.write("CLI: neither Homebrew nor npm is on PATH, so the CLI can't be installed here: "
                      "doctor/setup/help.md has the other ways")
            return None
    elif cli.version is None:
        log.write(f"CLI: {cli.path} --version gave no version ({cli.error}), so it's left alone")
        return None
    elif cli.channel == "homebrew" and brew:
        cmd = [brew, "upgrade", BREW_FORMULA]
    elif cli.in_local_prefix() and npm:
        cmd = [npm, "install", "--global", "--prefix", prefix, f"{NPM_PACKAGE}@latest"]
    else:
        log.write(f"CLI: actual {shown(cli.version)} is older than {shown(floor)}, and it wasn't installed by "
                  f"Homebrew or into {prefix}, so the fix leaves it: {cli.upgrade or 'see doctor/setup/help.md'}")
        return None
    if not log.command(cmd, env):
        return None
    cli = Cli(env["PATH"])
    if cli.version is None or cli.version < floor:
        log.write(f"CLI: still no actual {shown(floor)} or newer after the install")
        return None
    log.write(f"CLI: actual {shown(cli.version)} at {cli.path}")
    return cli


def claude_marketplaces(claude: str, env: Dict[str, str]) -> Tuple[Optional[List[str]], str]:
    """The marketplace names Claude Code knows, or None and why when the list can't be read."""
    code, out, err = run([claude, "plugin", "marketplace", "list", "--json"], env=env)
    try:
        listed = json.loads(out) if code == 0 else None
    except ValueError:
        listed = None
    if not isinstance(listed, list):
        return None, last_line(err, code) if code else "it printed no list"
    return [str(m.get("name")) for m in listed if isinstance(m, dict) and m.get("name")], ""


def fix_claude(log: FixLog, env: Dict[str, str]) -> bool:
    plugin = ClaudePlugin(env["PATH"])
    if plugin.ready():
        log.write(f"plugin: {plugin.plugin_version() or 'it is'} in Claude Code already")
        return True
    if plugin.claude is None:
        log.write("plugin: Claude Code isn't on PATH; install Claude Code, then run the fix again")
        return False
    if plugin.error:
        log.write(f"plugin: couldn't read Claude Code's plugins ({plugin.error})")
        return False
    if plugin.entry is None:
        # Re-adding a marketplace Claude Code already has rewrites its entry in the user's settings and
        # drops autoUpdate, so the add runs only when the marketplace is missing.
        known, why = claude_marketplaces(plugin.claude, env)
        if known is None:
            log.write(f"plugin: couldn't read Claude Code's marketplaces ({why}), so the fix leaves them alone")
            return False
        steps = [] if MARKETPLACE in known else [[plugin.claude, "plugin", "marketplace", "add", MARKETPLACE_SOURCE]]
        steps.append([plugin.claude, "plugin", "install", PLUGIN, "--scope", "user"])
    elif not plugin.entry.get("enabled"):
        steps = [[plugin.claude, "plugin", "enable", PLUGIN, "--scope", "user"]]
    else:
        log.write(f"plugin: Claude Code lists it at {plugin.root}, which doesn't exist, so it's left alone: "
                  f"claude plugin uninstall {PLUGIN}, then run the fix again")
        return False
    for cmd in steps:
        if not log.command(cmd, env):
            return False
    plugin = ClaudePlugin(env["PATH"])
    if not plugin.ready():
        log.write("plugin: Claude Code still doesn't list it installed for your user and turned on")
        return False
    log.write(f"plugin: {plugin.plugin_version() or 'installed'} in Claude Code, for your user")
    return True


def fix_codex(log: FixLog, env: Dict[str, str], cli: Cli) -> bool:
    hooks = Hooks()
    if hooks.key is not None and hooks.current is not None and hooks.current.is_dir():
        log.write(f"plugin: {hooks.plugin_version() or 'its hooks are'} in Codex already")
        return True
    if not hooks.readable:
        log.write(f"plugin: {hooks.file} isn't valid JSON, so it's left alone")
        return False
    codex = shutil.which("codex", path=env["PATH"])
    if codex is None:
        log.write("plugin: Codex isn't on PATH; install Codex, then run the fix again")
        return False
    steps = [[codex, "plugin", "marketplace", "add", MARKETPLACE_SOURCE],
             [codex, "plugin", "add", PLUGIN],
             [cli.path or "actual", "plugin", "update", "--agent", "codex"]]
    for cmd in steps:
        if not log.command(cmd, env):
            return False
    hooks = Hooks()
    if hooks.key is None:
        log.write(f"plugin: {hooks.file} still has no Actual change check")
        return False
    log.write(f"plugin: {hooks.plugin_version() or 'installed'}, its hooks in {hooks.file}")
    return True


def fix_agents(log: FixLog, env: Dict[str, str], cli: Cli, city: City) -> bool:
    if city.config is None:
        log.write(f"agents: {city.error}, so their CLI config wasn't written")
        return False
    folder, why = city.agent_dir()
    if folder is None:
        log.write("agents: city.toml names no usable ACTUAL_CONFIG_DIR under [workspace.env], so their CLI config "
                  f"wasn't written{'' if why == 'unset' else ' (' + why + ')'}")
        return True  # city.toml is yours to edit; the check says what to add
    values = agent_values(cli, folder)
    wanted = list(AGENT_SETTINGS)
    if not values.get("model"):
        code, out, _ = run([cli.path or "actual", "config", "show"], env=cli_env(base=env))
        own_model = config_values(out).get("model", "") if code == 0 else ""
        if own_model:
            wanted.append(("model", own_model))
    todo = [(key, value) for key, value in wanted if values.get(key) != value]
    if not todo:
        log.write(f"agents: their CLI config in {folder} is in place")
        return True
    try:
        Path(folder).mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as err:
        log.write(f"agents: couldn't create {folder} ({err.strerror})")
        return False
    note = f"ACTUAL_CONFIG_DIR={shlex.quote(folder)} "
    for key, value in todo:
        if not log.command([cli.path or "actual", "config", "set", key, value], cli_env(folder, env),
                           timeout=CHECK_TIMEOUT, env_note=note):
            return False
    return True


def fix(city_given: Optional[str]) -> int:
    city = City(city_given)
    log = FixLog(city)
    env = install_env()
    hosts, absent, _ = plugin_hosts(city, env["PATH"])
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    names = " and ".join(HOSTS[h] for h in hosts or absent) or "no agent"
    log.write(f"{stamp} actual:setup fix for {names}{' (log: ' + str(log.path) + ')' if log.path else ''}")
    if not hosts and not absent:
        log.write("none of the city's agents runs Claude Code or Codex, so there's nothing to set up"
                  if city.config is not None else "neither Claude Code nor Codex is on PATH, so there's nothing "
                  "to set up")
        return 1
    if hosts:
        for host, agents in absent.items():
            log.write(f"plugin: {skipped(host, agents, 'fix')}")
    cli = fix_cli(log, env, [ClaudePlugin(env["PATH"]) if h == CLAUDE else Hooks() for h in hosts])
    ok = cli is not None
    if ok and not hosts:
        if len(absent) == 1:
            host = HOSTS[next(iter(absent))]
            log.write(f"plugin: {host} isn't on PATH; install {host}, then run the fix again")
        else:
            log.write("plugin: neither Claude Code nor Codex is on PATH; install one of them, then run the fix again")
        ok = False
    for host in hosts:
        ok = ok and (fix_claude(log, env) if host == CLAUDE else fix_codex(log, env, cli))
    ok = ok and fix_agents(log, env, cli, city)
    if not ok:
        log.write("the fix stopped there; doctor/setup/help.md in the pack has each step to run by hand")
    return 0 if ok else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("check", "read every piece of the setup"), ("fix", "install what the check finds missing")):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("--city", help="the city (default: $GC_CITY_PATH, else the city around you)")
        if name == "check":
            cmd.add_argument("--json", action="store_true", help="print one JSON object")
    args = parser.parse_args(argv)
    if shutil.which("git") is None:
        print("not ready: git isn't on PATH")
        return 2
    if args.command == "fix":
        return fix(args.city)
    return check(args.city, args.json)


if __name__ == "__main__":
    sys.exit(main())
