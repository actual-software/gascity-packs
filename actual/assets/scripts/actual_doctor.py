#!/usr/bin/env python3
"""The actual pack's gc doctor check and its fix.

    actual_doctor.py check [--city DIR] [--json]   what doctor/setup/run.sh runs
    actual_doctor.py fix [--city DIR]              what doctor/setup/fix.sh runs

The Actual AI plugin checks a Codex turn's changes against a rig's architecture
decision records with the Actual CLI. Each piece of that setup fails quietly on
its own: Codex starts and the agent works as before, with nothing checked. So
the check reads each piece where it lives:

* the Actual CLI on PATH, at or above the version the installed plugin needs;
* the plugin's hooks in Codex's hooks.json, and the plugin copy they run;
* your own CLI's Actual AI sign-in;
* the city's agent settings: ACTUAL_UNATTENDED, the actual-guardrails
  fragment, and a CLI config folder of the agents' own, with its settings;
* each rig's .actual/rules: parsed, committed and on origin/main.

It speaks gc doctor's protocol: exit 0 when everything is in place, 1 when a
piece is missing or unconfirmed, 2 when no check can run. The first line is the
summary and each later line one finding. It only reads, and it runs the CLI with
its update check off, so a doctor run never upgrades anything.

The fix installs only what the check finds missing, never with sudo and never
waiting on a terminal: the CLI (Homebrew where it's installed, otherwise npm
into ~/.local), then the plugin through Codex's own plugin commands and
`actual plugin update`, then the agents' CLI config. It never edits city.toml.
Each install and config command it runs goes to a log in the city, with its
output.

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
from typing import Dict, List, Optional, Tuple

Version = Tuple[int, int, int]

# The plugin names the oldest CLI its hooks support; this is the floor when no
# installed plugin can be read.
FALLBACK_MIN_CLI: Version = (0, 20, 0)
FRAGMENT = "actual-guardrails"
RUNNER = "codex-cli"
BREW_FORMULA = "actual-software/actual/actual"
NPM_PACKAGE = "@actualai/actual"
MARKETPLACE_SOURCE = "actual-software/actual-plugin"
PLUGIN = "actual@actual-ai"
# What the agents' own CLI config holds. Update checks stay off so an agent
# session never upgrades the CLI or rewrites the hooks.json it shares with you.
AGENT_SETTINGS = (("runner", RUNNER), ("telemetry.enabled", "false"), ("update_check.enabled", "false"))
SUGGESTED_AGENT_DIR = "$HOME/.actualai/agents"
CHECK_TIMEOUT = 30
INSTALL_TIMEOUT = 540
LOG_NAME = "setup-fix.log"
FIX_COMMAND = "gc doctor --check actual:setup --fix --check-timeout 10m"

OK, NOTE, WARN, FAIL = "ok", "note", "warn", "FAIL"
EXIT = {OK: 0, NOTE: 0, WARN: 1, FAIL: 2}


class Finding:
    def __init__(self, level: str, message: str, fixable: bool = False) -> None:
        self.level = level
        self.message = message
        self.fixable = fixable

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
        try:
            data = json.loads((self.current / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        return str(data.get("version")) if isinstance(data, dict) and data.get("version") else None

    def min_cli(self) -> Optional[Version]:
        """The oldest CLI the plugin copy's hooks support, from its MIN_CLI_VERSION line."""
        try:
            text = (self.current / "hooks" / "lib" / "bootstrap.sh").read_text(encoding="utf-8")
        except (OSError, TypeError):
            return None
        m = re.search(r"^MIN_CLI_VERSION=[\"']?(\d+\.\d+\.\d+)", text, re.MULTILINE)
        return parse_version(m.group(1)) if m else None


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


def floor_for(hooks: Hooks) -> Tuple[Version, str]:
    """The CLI version the installed plugin needs, and where that number came from."""
    version = hooks.plugin_version()
    floor = hooks.min_cli()
    if floor and version:
        return floor, f"plugin {version} needs {shown(floor)} or newer"
    if floor:
        return floor, f"the plugin needs {shown(floor)} or newer"
    return FALLBACK_MIN_CLI, f"the plugin's hooks need {shown(FALLBACK_MIN_CLI)} or newer"


# --- the check --------------------------------------------------------------


def check_cli(cli: Cli, hooks: Hooks) -> List[Finding]:
    floor, why = floor_for(hooks)
    if cli.path is None:
        return [Finding(FAIL, "the Actual CLI isn't installed", fixable=True)]
    if cli.version is None:
        return [Finding(FAIL, f"{cli.path} --version gave no version ({cli.error})")]
    if not cli.on_path:
        return [Finding(FAIL, f"actual {shown(cli.version)} is in {Path(cli.path).parent}, which isn't on PATH, so "
                              "Codex's hooks can't find it: add it to PATH in your shell profile, open a new "
                              "terminal, and restart the city so its sessions get the new PATH")]
    if cli.version < floor:
        fixable = cli.channel == "homebrew" or cli.in_local_prefix()
        return [Finding(FAIL, f"actual {shown(cli.version)} is older than {shown(floor)} ({why})", fixable=fixable)]
    installed = f" by {cli.channel}" if cli.channel else ""
    return [Finding(OK, f"actual {shown(cli.version)} at {cli.path}{installed}; {why}")]


def check_plugin(hooks: Hooks) -> List[Finding]:
    if shutil.which("codex") is None:
        return [Finding(FAIL, "Codex isn't on PATH, and the plugin runs inside Codex: install Codex first")]
    if not hooks.readable:
        return [Finding(FAIL, f"{hooks.file} isn't valid JSON, so Codex runs none of its hooks: fix or move it")]
    if hooks.key is None:
        return [Finding(FAIL, f"{hooks.file} has no Actual change check, so Codex checks nothing", fixable=True)]
    if not hooks.current or not hooks.current.is_dir():
        return [Finding(FAIL, f"the hooks run {hooks.current}, which doesn't exist", fixable=True)]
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


def check_sign_in(cli: Cli) -> List[Finding]:
    code, _, err = run([cli.path or "actual", "whoami"], env=cli_env())
    if code == 2:
        return [Finding(OK, "your own CLI is signed out of Actual AI, so checks and decisions stay local")]
    if code == 0:
        return [Finding(WARN, "your own CLI is signed in to Actual AI, so any checkout holding decisions that you "
                              "open in Codex is added to your Actual AI organization by itself: actual logout "
                              "keeps everything local")]
    return [Finding(NOTE, f"couldn't tell whether your own CLI is signed in ({last_line(err, code)})")]


def check_agents(city: City, cli: Optional[Cli]) -> List[Finding]:
    """The city's agent settings. Without a working CLI, only the parts in city.toml."""
    env = city.env()
    found: List[Finding] = []
    if env.get("ACTUAL_UNATTENDED", "").strip().lower() == "on":
        found.append(Finding(OK, "agents run unattended, so a conflict sends the agent back to fix it"))
    else:
        found.append(Finding(WARN, "ACTUAL_UNATTENDED isn't on for the city's sessions, so a conflict ends an agent's "
                                   "turn to ask a person who isn't there: add ACTUAL_UNATTENDED = \"on\" under "
                                   "[workspace.env] in city.toml"))
    if FRAGMENT in city.fragments():
        found.append(Finding(OK, f"agents get the {FRAGMENT} fragment"))
    else:
        found.append(Finding(WARN, f"agents don't get the {FRAGMENT} fragment: add \"{FRAGMENT}\" to append_fragments "
                                   "under [agent_defaults] in city.toml"))
    folder, why = city.agent_dir()
    if folder is None:
        if why == "unset":
            why = ("agents share your own CLI config and sign-in: add ACTUAL_CONFIG_DIR = "
                   f"\"{SUGGESTED_AGENT_DIR}\" under [workspace.env] in city.toml")
        found.append(Finding(WARN, why))
        return found
    if cli is None or cli.version is None:
        found.append(Finding(NOTE, f"the agents' CLI config in {folder} wasn't read, since the CLI can't run"))
        return found
    values = agent_values(cli, folder)
    missing = [f"{key} {value}" for key, value in AGENT_SETTINGS if values.get(key) != value]
    if missing:
        found.append(Finding(WARN, f"the agents' CLI config in {folder} lacks {', '.join(missing)}", fixable=True))
    else:
        found.append(Finding(OK, f"the agents' CLI config in {folder} runs checks on {RUNNER}, with telemetry "
                                 "and update checks off"))
        if values.get("model"):
            found.append(Finding(NOTE, f"agents' checks ask {values['model']}"))
        else:
            found.append(Finding(NOTE, "agents' checks use Codex's default model; "
                                       f"ACTUAL_CONFIG_DIR=\"{folder}\" actual config set model <name> picks one"))
    if Path(folder, "config.yaml").is_file():
        code, _, _ = run([cli.path or "actual", "whoami"], env=cli_env(folder))
        if code == 0:
            found.append(Finding(WARN, f"the agents' CLI config in {folder} is signed in to Actual AI, so agents "
                                       "add the checkouts they work in to your organization: "
                                       f"ACTUAL_CONFIG_DIR=\"{folder}\" actual logout"))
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
        return [Finding(WARN, f"{name}: actual rules ls couldn't read .actual/rules ({last_line(err, code)})")], False
    summary = listed.get("summary") or {}
    docs, rules, errors = summary.get("documents", 0), summary.get("rules", 0), summary.get("errors", 0)
    if not docs:
        return [Finding(WARN, f"{name}: .actual/rules holds no document with a rules section, so nothing is "
                              "checked")], False
    found = [Finding(OK, f"{name}: {docs} ADR{'s' if docs != 1 else ''}, {rules} rules under the checks")]
    if errors:
        found.append(Finding(WARN, f"{name}: {errors} file(s) in .actual/rules don't parse and aren't enforced; "
                                   f"actual rules ls {rig} names them"))
    code, tracked = git(rig, "ls-files", "--", ".actual/rules")
    if code != 0 or not tracked:
        found.append(Finding(WARN, f"{name}: .actual/rules isn't committed, so worktrees your agents work in won't "
                                   "have it: git add .actual/rules and commit"))
    elif git(rig, "rev-parse", "--verify", "-q", "refs/remotes/origin/main")[0] == 0:
        if not git(rig, "ls-tree", "refs/remotes/origin/main", "--", ".actual/rules")[1]:
            found.append(Finding(WARN, f"{name}: .actual/rules isn't on origin/main, so worktrees started from it "
                                       "won't have it: git push origin main"))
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


def survey(city_given: Optional[str]) -> Tuple[List[Finding], Cli, Hooks, City]:
    hooks = Hooks()
    cli = Cli()
    city = City(city_given)
    findings = check_cli(cli, hooks) + check_plugin(hooks)
    works = cli.version is not None
    if works:
        findings += check_sign_in(cli)
    if city.config is None:
        findings.append(Finding(WARN, f"{city.error}, so the agents' settings and the rigs weren't checked"))
    else:
        findings += check_agents(city, cli if works else None)
        if works:
            findings += check_rigs(city, cli)
        else:
            findings.append(Finding(NOTE, "the rigs weren't checked, since the CLI can't run"))
    return findings, cli, hooks, city


def summarize(findings: List[Finding]) -> Tuple[int, str]:
    code = max(EXIT[f.level] for f in findings)
    problems = [f for f in findings if f.level in (WARN, FAIL)]
    hint = f" ({FIX_COMMAND} sets it up)" if any(f.fixable for f in problems) else ""
    if code == 2:
        return code, f"not ready: {problems[0].message}{hint}"
    if code == 1:
        return code, f"{len(problems)} piece(s) missing or unconfirmed, first: {problems[0].message}{hint}"
    rigs = [f.message.split(":")[0] for f in findings if f.level == OK and "under the checks" in f.message]
    where = f"checks on for {', '.join(rigs)}" if rigs else "no rig has rules yet"
    return code, f"ready: CLI, plugin and agent settings in place; {where}"


def check(city_given: Optional[str], as_json: bool) -> int:
    findings, _, _, _ = survey(city_given)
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


def fix_cli(log: FixLog, env: Dict[str, str], hooks: Hooks) -> Optional[Cli]:
    floor, why = floor_for(hooks)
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


def fix_plugin(log: FixLog, env: Dict[str, str], cli: Cli) -> bool:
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
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    log.write(f"{stamp} actual:setup fix{' (log: ' + str(log.path) + ')' if log.path else ''}")
    cli = fix_cli(log, env, Hooks())
    ok = cli is not None and fix_plugin(log, env, cli)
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
