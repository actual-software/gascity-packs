"""Tests for actual_doctor.py. Run from the pack folder: python3 -m unittest discover -s tests"""

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PACK = Path(__file__).resolve().parents[1]
TOOL = PACK / "assets" / "scripts" / "actual_doctor.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE = FIXTURES / "ascii-art"

spec = importlib.util.spec_from_file_location("actual_doctor", TOOL)
doctor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doctor)

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@test.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@test.invalid",
}

# Stand-ins for the tools the check reads and the fix runs. Each answers only
# the calls actual_doctor.py makes, from one JSON state file the test writes,
# and logs every call so a test can see what ran. The CLI refuses every call
# but `plugin update` with its update check left on, since a doctor run must
# never upgrade the real one.
PRELUDE = r'''
import json, os, sys
from pathlib import Path
STATE = os.environ["FAKE_STATE"]
state = json.load(open(STATE))
args = sys.argv[1:]
def log(tool, **extra):
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps(dict(tool=tool, argv=args, **extra)) + "\n")
def save():
    with open(STATE, "w") as f:
        json.dump(state, f)
def link_cli(folder, version, channel):
    Path(folder).mkdir(parents=True, exist_ok=True)
    target = Path(folder, "actual")
    if target.exists() or target.is_symlink():
        target.unlink()
    target.symlink_to(os.environ["FAKE_ACTUAL"])
    state.update(version=version, channel=channel)
    save()
'''

FAKE_ACTUAL = PRELUDE + r'''
config_dir = os.environ.get("ACTUAL_CONFIG_DIR") or os.path.join(os.environ["HOME"], ".actualai", "actual")
log("actual", no_update=os.environ.get("ACTUAL_NO_UPDATE_CHECK"), config_dir=os.environ.get("ACTUAL_CONFIG_DIR"),
    codex_home=os.environ.get("CODEX_HOME"))
if args[:2] != ["plugin", "update"] and os.environ.get("ACTUAL_NO_UPDATE_CHECK") != "1":
    sys.exit("update check left on")
configs = state.setdefault("configs", {})
if args == ["--version"]:
    print("actual " + state["version"])
elif args == ["version", "--json"]:
    print(json.dumps({"current_version": state["version"], "channel": state.get("channel", "npm"),
                      "upgrade_command": state.get("upgrade", "npm install -g @actualai/actual@latest")}))
elif args == ["config", "show"]:
    lines, nested = ["api_url: https://example.invalid"], {}
    for key, value in sorted(configs.get(config_dir, {}).items()):
        if "." in key:
            parent, child = key.split(".", 1)
            nested.setdefault(parent, []).append("  %s: %s" % (child, value))
        else:
            lines.append("%s: %s" % (key, value))
    for parent, kids in sorted(nested.items()):
        lines += [parent + ":"] + kids
    sys.stdout.write("\n".join(lines))
elif args[:2] == ["config", "set"] and len(args) == 4:
    configs.setdefault(config_dir, {})[args[2]] = args[3]
    Path(config_dir).mkdir(parents=True, exist_ok=True)
    Path(config_dir, "config.yaml").write_text("written by the stand-in\n")
    save()
    print("Set %s = %s" % (args[2], args[3]))
elif args == ["whoami"]:
    sys.exit(0 if config_dir in state.get("signed_in", []) else 2)
elif args[:3] == ["rules", "ls", "--json"]:
    rules = os.path.join(args[3], ".actual", "rules")
    docs = [f for f in sorted(os.listdir(rules)) if f.endswith(".md")] if os.path.isdir(rules) else []
    count = sum(1 for f in docs for line in open(os.path.join(rules, f)) if line.startswith("- **R-"))
    print(json.dumps({"summary": {"documents": len(docs), "rules": count, "warnings": 0,
                                  "errors": state.get("rule_errors", 0)}}))
elif args == ["plugin", "update", "--agent", "codex"]:
    if not state.get("codex_plugin"):
        sys.exit("Neither Claude Code nor Codex has the Actual plugin installed.")
    version = state.get("plugin_version", "3.7.6")
    copy = Path(config_dir, "codex-plugin", version)
    (copy / ".codex-plugin").mkdir(parents=True, exist_ok=True)
    (copy / "hooks" / "lib").mkdir(parents=True, exist_ok=True)
    (copy / ".codex-plugin" / "plugin.json").write_text(json.dumps({"name": "actual", "version": version}))
    (copy / "hooks" / "lib" / "bootstrap.sh").write_text("MIN_CLI_VERSION=%s\n" % state.get("min_cli", "0.20.0"))
    current = Path(config_dir, "codex-plugin", "current")
    if current.exists() or current.is_symlink():
        current.unlink()
    current.symlink_to(version)
    command = 'ACTUAL_HOOK_HOST=codex "%s"/hooks/%%s' % current
    stop = [{"type": "command", "command": command % name}
            for name in ("plan-gate.sh", "impl-gate.sh", "session-summary.sh") if name in state.get("stop_hooks", [
                "plan-gate.sh", "impl-gate.sh", "session-summary.sh"])]
    codex = Path(os.environ.get("CODEX_HOME") or os.path.join(os.environ["HOME"], ".codex"))
    codex.mkdir(parents=True, exist_ok=True)
    (codex / "hooks.json").write_text(json.dumps({"hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": command % "preflight.sh"}]}],
        "Stop": [{"hooks": stop}]}}))
    print("The Actual plugin in Codex is up to date (%s)." % version)
else:
    sys.exit("unexpected call: " + " ".join(args))
'''

FAKE_GC = PRELUDE + r'''
if args[:3] == ["config", "show", "--json"]:
    print(json.dumps({"config": state["gc_config"]}))
else:
    sys.exit("unexpected call: " + " ".join(args))
'''

FAKE_CODEX = PRELUDE + r'''
log("codex", codex_home=os.environ.get("CODEX_HOME"))
if os.environ.get("CODEX_HOME") and not os.path.isdir(os.environ["CODEX_HOME"]):
    sys.exit("CODEX_HOME points to %s, but that path does not exist" % os.environ["CODEX_HOME"])
if args[-1:] == ["--json"] and state.get("codex_lists_fail"):
    sys.exit("error: unexpected argument '--json' found")
if args == ["plugin", "marketplace", "list", "--json"]:
    print(json.dumps({"marketplaces": [{"name": "actual-ai"}] if state.get("marketplace") else []}))
elif args == ["plugin", "list", "--json"]:
    print(json.dumps({"installed": [{"pluginId": "actual@actual-ai", "installed": True, "enabled": True}]
                      if state.get("codex_plugin") else [], "available": []}))
elif args == ["plugin", "marketplace", "add", "actual-software/actual-plugin"]:
    if state.get("marketplace") == "pinned":  # added with --ref, which Codex 0.174.0 won't add over
        sys.exit("Error: marketplace 'actual-ai' is already added from a different source")
    state["marketplace"] = True
    save()
elif args == ["plugin", "add", "actual@actual-ai"]:
    if not state.get("marketplace"):
        sys.exit("marketplace `actual-ai` not found")
    state["codex_plugin"] = True
    save()
else:
    sys.exit("unexpected call: " + " ".join(args))
'''

FAKE_CLAUDE = PRELUDE + r'''
log("claude", config_dir=os.environ.get("CLAUDE_CONFIG_DIR"))
home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.environ["HOME"], ".claude"))
at = "@" + os.environ["CLAUDE_CONFIG_DIR"] if os.environ.get("CLAUDE_CONFIG_DIR") else ""  # another home's state
version = state.get("plugin_version", "3.7.6")
root = home / "plugins" / "cache" / "actual-ai" / "actual" / version
plugin = state.get("claude_plugin" + at)
if args == ["plugin", "list", "--json"]:
    if state.get("claude_list_fails"):
        sys.exit("plugin list failed")
    print(json.dumps([dict(id="actual@actual-ai", version=version, scope=plugin["scope"], enabled=plugin["enabled"],
                           installPath=str(root))] if plugin else []))
elif args == ["plugin", "marketplace", "list", "--json"]:
    if state.get("claude_marketplace_list_fails"):
        sys.exit("marketplace list failed")
    print(json.dumps([dict(name="actual-ai", source="github", repo="actual-software/actual-plugin")]
                     if "claude_marketplace" + at in state else []))
elif args == ["plugin", "marketplace", "add", "actual-software/actual-plugin"]:
    state["claude_marketplace" + at] = {}  # like Claude Code 2.1.287, a re-add rewrites the entry without autoUpdate
    save()
elif args == ["plugin", "install", "actual@actual-ai", "--scope", "user"]:
    if "claude_marketplace" + at not in state:
        sys.exit('Plugin "actual" not found in marketplace "actual-ai"')
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / "hooks" / "lib").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "actual", "version": version}))
    (root / "hooks" / "lib" / "bootstrap.sh").write_text("MIN_CLI_VERSION=%s\n" % state.get("min_cli", "0.20.0"))
    state["claude_plugin" + at] = {"scope": "user", "enabled": True}
    save()
elif args == ["plugin", "enable", "actual@actual-ai", "--scope", "user"] and plugin:
    plugin["enabled"] = True
    save()
else:
    sys.exit("unexpected call: " + " ".join(args))
'''

FAKE_NPM = PRELUDE + r'''
log("npm", update_notifier=os.environ.get("npm_config_update_notifier"))
if args[:3] == ["install", "--global", "--prefix"] and args[4].startswith("@actualai/actual"):
    link_cli(os.path.join(args[3], "bin"), state.get("latest", "0.21.0"), "npm")
else:
    sys.exit("unexpected call: " + " ".join(args))
'''

FAKE_BREW = PRELUDE + r'''
log("brew")
if args == ["install", "actual-software/actual/actual"] or args == ["upgrade", "actual-software/actual/actual"]:
    link_cli(os.path.dirname(os.path.abspath(__file__)), state.get("latest", "0.21.0"), "homebrew")
else:
    sys.exit("unexpected call: " + " ".join(args))
'''

FAKE_SUDO = PRELUDE + r'''
log("sudo")
sys.exit("sudo isn't allowed here")
'''


class Box(unittest.TestCase):
    """A temporary home, city and rig, with stand-ins on a PATH that holds nothing else but git and python3.

    The agents' PATH leaves out gc's platform folders (/opt/homebrew/bin and the like), so no real tool answers.
    """

    def setUp(self):
        self.saved_env = dict(os.environ)
        self.addCleanup(setattr, doctor, "GC_SYSTEM_DIRS", doctor.GC_SYSTEM_DIRS)
        doctor.GC_SYSTEM_DIRS = {}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = root = Path(self.tmp.name)
        self.fakes = root / "fakes"
        self.bin = root / "bin"
        self.brew_bin = root / "brew-bin"
        self.tools = root / "tools"
        for folder in (self.fakes, self.bin, self.tools):
            folder.mkdir()
        for name, body in (("actual", FAKE_ACTUAL), ("gc", FAKE_GC), ("codex", FAKE_CODEX), ("claude", FAKE_CLAUDE),
                           ("npm", FAKE_NPM), ("brew", FAKE_BREW), ("sudo", FAKE_SUDO)):
            (self.fakes / name).write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            (self.fakes / name).chmod(0o755)
        for name in ("gc", "codex", "claude", "npm", "sudo"):
            (self.bin / name).symlink_to(self.fakes / name)
        for name, real in (("git", self.which_real("git")), ("python3", sys.executable)):
            (self.tools / name).symlink_to(real)
        self.home = root / "home"
        (self.home / ".codex").mkdir(parents=True)
        self.own = self.home / ".actualai" / "actual"
        self.agents = self.home / ".actualai" / "agents"
        self.city = root / "my-city"
        self.city.mkdir()
        (self.city / "city.toml").write_text("[workspace]\nname = \"my-city\"\n", encoding="utf-8")
        self.rig = root / "ascii-art"
        self.state_path = root / "state.json"
        self.log = root / "calls.jsonl"
        self.state = {
            "version": "0.21.0",
            "channel": "npm",
            "gc_config": {
                "Rigs": [{"Name": "ascii-art", "Path": str(self.rig)}],
                "Workspace": {"Env": {"ACTUAL_UNATTENDED": "on", "ACTUAL_CONFIG_DIR": "$HOME/.actualai/agents"}},
                "AgentDefaults": {"AppendFragments": ["actual-guardrails"]},
            },
        }
        os.environ.clear()
        os.environ.update(GIT_ENV)
        os.environ.update({"HOME": str(self.home), "FAKE_STATE": str(self.state_path), "FAKE_LOG": str(self.log),
                           "FAKE_ACTUAL": str(self.fakes / "actual"), "PATH": self.path()})
        self.city_runs("codex")
        self.install_cli(self.bin)
        self.install_plugin()
        self.trust()
        self.set_agent_config()
        self.make_rig()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved_env)
        self.tmp.cleanup()

    def which_real(self, name):
        for folder in self.saved_env.get("PATH", "").split(os.pathsep):
            if folder and os.access(os.path.join(folder, name), os.X_OK):
                return os.path.join(folder, name)
        raise unittest.SkipTest(f"no {name} on PATH")

    def path(self, *first):
        return os.pathsep.join([str(p) for p in first] + [str(self.bin), str(self.tools)])

    def save(self):
        self.state_path.write_text(json.dumps(self.state), encoding="utf-8")

    def load(self):
        self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        return self.state

    def calls(self, tool=None):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if tool is None or r["tool"] == tool]

    def install_cli(self, folder):
        target = Path(folder, "actual")
        if target.exists() or target.is_symlink():
            target.unlink()
        Path(folder).mkdir(parents=True, exist_ok=True)
        target.symlink_to(self.fakes / "actual")

    def remove_cli(self):
        (self.bin / "actual").unlink()

    def fake(self, *argv, config_dir=None):
        env = dict(os.environ, ACTUAL_NO_UPDATE_CHECK="1")
        if config_dir:
            env["ACTUAL_CONFIG_DIR"] = str(config_dir)
        subprocess.run([str(self.fakes / "actual"), *argv], env=env, check=True, capture_output=True)
        self.log.unlink()
        self.load()

    def city_runs(self, *families):
        """Give the city one agent per built-in family, each through a custom provider based on it."""
        config = self.state["gc_config"]
        config["Agents"] = [{"Name": f"{f}-agent", "Provider": f"{f}-builder"} for f in families]
        config["Providers"] = {}
        for f in families:
            config["Providers"][f] = {"Base": f"builtin:{f}", "Command": ""}
            config["Providers"][f"{f}-builder"] = {"Base": f, "Command": ""}
        self.save()

    def claude(self, *argv):
        subprocess.run([str(self.fakes / "claude"), *argv], env=dict(os.environ), check=True, capture_output=True)
        self.log.unlink()
        self.load()

    def install_claude_plugin(self):
        self.claude("plugin", "marketplace", "add", "actual-software/actual-plugin")
        self.claude("plugin", "install", "actual@actual-ai", "--scope", "user")

    def install_plugin(self):
        self.state["codex_plugin"] = True
        self.save()
        self.fake("plugin", "update", "--agent", "codex")

    def trust(self, key_suffix=":stop:0:1"):
        hooks_file = self.home / ".codex" / "hooks.json"
        (self.home / ".codex" / "config.toml").write_text(
            f'model = "gpt-6-astra"\n\n[hooks.state]\n\n[hooks.state."{hooks_file}{key_suffix}"]\n'
            'trusted_hash = "sha256:0123"\n', encoding="utf-8")

    def set_agent_config(self):
        self.state.setdefault("configs", {})[str(self.agents)] = {
            "telemetry.enabled": "false", "update_check.enabled": "false"}
        self.agents.mkdir(parents=True, exist_ok=True)
        (self.agents / "config.yaml").write_text("written by the test\n", encoding="utf-8")
        self.save()

    def git(self, *args, cwd=None):
        subprocess.run(["git", *args], cwd=cwd or self.rig, check=True, capture_output=True)

    def make_rig(self, commit=True):
        self.git("init", "-q", "-b", "main", str(self.rig), cwd=self.root)
        (self.rig / "README.md").write_text("ascii art\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "seed")
        for folder in ("docs/adr", ".actual/rules"):
            (self.rig / folder).mkdir(parents=True)
            for sample in (SAMPLE / folder).glob("*.md"):
                (self.rig / folder / sample.name).write_text(sample.read_text(encoding="utf-8"), encoding="utf-8")
        if commit:
            self.git("add", "docs/adr", ".actual/rules")
            self.git("commit", "-q", "-m", "check changes against the decision records")

    def check(self, *extra):
        self.save()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = doctor.main(["check", "--city", str(self.city), *extra])
        return code, out.getvalue()


class CheckTests(Box):
    def test_everything_in_place_passes(self):
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines()[0], "ready: CLI, plugin and agent settings in place; checks on for ascii-art")
        self.assertIn("actual 0.21.0 at", out)
        self.assertIn("plugin 3.7.6 needs 0.20.0 or newer", out)
        self.assertIn("ascii-art: 1 ADR, 13 rules under the checks", out)
        self.assertIn(f"the agents' CLI config in {self.agents} has telemetry and update checks off", out)
        self.assertIn("note  each agent's checks run on its own CLI and default model", out)
        self.assertNotIn("your shell's", out)
        self.assertEqual(self.calls("claude"), [])  # a Codex-only city reads nothing of Claude Code

    def test_every_cli_call_has_the_update_check_off(self):
        self.check()
        calls = self.calls("actual")
        self.assertGreaterEqual(len(calls), 5)
        self.assertTrue(all(c["no_update"] == "1" for c in calls), calls)

    def test_the_check_installs_and_writes_nothing(self):
        self.city_runs("claude", "codex")
        self.install_claude_plugin()
        self.check()
        self.assertEqual(self.calls("npm") + self.calls("brew") + self.calls("codex") + self.calls("sudo"), [])
        self.assertEqual([c["argv"] for c in self.calls("claude")], [["plugin", "list", "--json"]])
        self.assertFalse(any(c["argv"][:2] in (["config", "set"], ["plugin", "update"]) for c in self.calls("actual")))

    def test_missing_cli_fails_and_names_the_fix(self):
        self.remove_cli()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("the Actual CLI isn't installed", out.splitlines()[0])
        self.assertIn("gc doctor --check actual:setup --fix --check-timeout 10m", out.splitlines()[0])
        self.assertIn("the rigs weren't checked, since the CLI can't run", out)
        self.assertIn("ok    agents run unattended", out)  # city.toml is read without the CLI

    def test_a_cli_only_the_agents_path_finds_is_a_note(self):
        self.remove_cli()
        local_bin = self.home / ".local" / "bin"
        self.install_cli(local_bin)  # gc puts ~/.local/bin first on its agents' PATH, while this shell lacks it
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn(f"ok    actual 0.21.0 at {local_bin / 'actual'}", out)
        self.assertIn(f"note  actual is in {local_bin}, which is on the PATH gc gives agents but not on your shell's: "
                      "to run it yourself, open a new login shell or add the folder to PATH in your shell profile", out)

    def test_cli_older_than_the_plugin_needs_fails(self):
        self.state["version"] = "0.19.1"
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("actual 0.19.1 is older than 0.20.0 (plugin 3.7.6 needs 0.20.0 or newer)", out)

    def test_the_floor_comes_from_the_installed_plugin(self):
        self.state.update(min_cli="0.22.0", plugin_version="3.8.0")
        self.save()
        self.fake("plugin", "update", "--agent", "codex")
        self.trust()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("actual 0.21.0 is older than 0.22.0 (plugin 3.8.0 needs 0.22.0 or newer)", out)

    def test_no_hooks_file_fails(self):
        (self.home / ".codex" / "hooks.json").unlink()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("has no Actual change check", out)
        self.assertIn("--fix", out.splitlines()[0])

    def test_hooks_without_the_change_check_fail(self):
        self.state["stop_hooks"] = ["plan-gate.sh", "session-summary.sh"]
        self.save()
        self.fake("plugin", "update", "--agent", "codex")
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("has no Actual change check", out)

    def test_hooks_running_a_missing_plugin_copy_fail(self):
        (self.own / "codex-plugin" / "current").unlink()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("which doesn't exist", out)

    def test_untrusted_change_check_is_only_a_note(self):
        self.trust(key_suffix=":stop:0:0")  # trusts the plan check only
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("note  your own Codex sessions haven't trusted the hooks yet", out)

    def test_codex_home_moves_the_hooks(self):
        moved = self.root / "codex-elsewhere"
        (self.home / ".codex").rename(moved)
        os.environ["CODEX_HOME"] = str(moved)
        text = (moved / "config.toml").read_text(encoding="utf-8")
        (moved / "config.toml").write_text(text.replace(str(self.home / ".codex"), str(moved)), encoding="utf-8")
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn(f"its hooks in {moved / 'hooks.json'}", out)

    def test_a_codex_home_moved_in_city_toml_is_read_there(self):
        agents = self.home / ".codex-agents"
        self.state["gc_config"]["Workspace"]["Env"]["CODEX_HOME"] = "$HOME/.codex-agents"
        code, out = self.check()
        self.assertEqual(code, 2, out)  # your own ~/.codex has the hooks, the agents' home doesn't
        self.assertIn(f"{agents / 'hooks.json'} has no Actual change check", out.splitlines()[0])
        agents.mkdir()
        os.environ["CODEX_HOME"] = str(agents)
        self.fake("plugin", "update", "--agent", "codex")
        del os.environ["CODEX_HOME"]
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn(f"its hooks in {agents / 'hooks.json'}", out)
        self.assertNotIn("trust", out)  # your own sessions don't read the agents' home

    def test_missing_codex_fails(self):
        (self.bin / "codex").unlink()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("Codex isn't on PATH", out)

    def test_your_own_sign_in_warns(self):
        self.state["signed_in"] = [str(self.own)]
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("your own CLI is signed in to Actual AI", out)
        self.assertIn("actual logout", out)

    def test_city_settings_warn_when_missing(self):
        self.state["gc_config"]["Workspace"]["Env"] = {}
        self.state["gc_config"]["AgentDefaults"] = {"AppendFragments": ["pii-guard"]}
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn('add ACTUAL_UNATTENDED = "on" under [workspace.env]', out)
        self.assertIn('add "actual-guardrails" to append_fragments', out)
        self.assertIn('add ACTUAL_CONFIG_DIR = "$HOME/.actualai/agents" under [workspace.env]', out)

    def test_unattended_counts_only_as_on(self):
        for value in ("ON", "On", " on", "true", "off"):
            with self.subTest(value=value):
                self.state["gc_config"]["Workspace"]["Env"]["ACTUAL_UNATTENDED"] = value
                code, out = self.check()
                self.assertEqual(code, 1, out)
                self.assertIn(f'warn  ACTUAL_UNATTENDED = "{value}" under [workspace.env] isn\'t "on", the one value '
                              'the plugin reads as on', out)
        os.environ["MODE"] = "on"
        self.state["gc_config"]["Workspace"]["Env"]["ACTUAL_UNATTENDED"] = "$MODE"  # gc expands it
        self.assertEqual(self.check()[0], 0)

    def test_global_fragments_count_too(self):
        self.state["gc_config"]["AgentDefaults"] = {}
        self.state["gc_config"]["Workspace"]["GlobalFragments"] = ["actual-guardrails"]
        code, out = self.check()
        self.assertEqual(code, 0, out)

    def test_agent_folder_must_be_absolute_and_not_your_own(self):
        self.state["gc_config"]["Workspace"]["Env"]["ACTUAL_CONFIG_DIR"] = "agents"
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("isn't an absolute path", out)
        self.state["gc_config"]["Workspace"]["Env"]["ACTUAL_CONFIG_DIR"] = "$HOME/.actualai/actual"
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("is your own CLI config folder", out)

    def test_incomplete_agent_config_warns_and_reading_it_creates_nothing(self):
        self.state["gc_config"]["Workspace"]["Env"]["ACTUAL_CONFIG_DIR"] = "$HOME/.actualai/fresh"
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("lacks telemetry.enabled false, update_check.enabled false", out)
        self.assertIn("--fix", out.splitlines()[0])
        self.assertFalse((self.home / ".actualai" / "fresh").exists())

    def test_the_agents_model_is_reported(self):
        self.fake("config", "set", "model", "gpt-6-astra", config_dir=self.agents)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("note  agents' checks ask gpt-6-astra", out)

    def test_a_pinned_runner_is_reported_not_required(self):
        self.fake("config", "set", "runner", "codex-cli", config_dir=self.agents)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("note  the agents' CLI config pins runner codex-cli, so every agent's checks run on it", out)

    def test_signed_in_agents_warn(self):
        self.state["signed_in"] = [str(self.agents)]
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn(f'ACTUAL_CONFIG_DIR="{self.agents}" actual logout', out)

    def test_uncommitted_rules_warn(self):
        self.git("rm", "-q", "-r", "--cached", ".actual/rules")
        self.git("commit", "-q", "-m", "untrack")
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("isn't committed", out)

    def test_rules_missing_from_origin_main_warn(self):
        origin = self.root / "origin.git"
        self.git("init", "-q", "--bare", "-b", "main", str(origin), cwd=self.root)
        self.git("remote", "add", "origin", str(origin))
        self.git("push", "-q", "origin", "HEAD~1:refs/heads/main")
        self.git("fetch", "-q", "origin")
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("isn't on origin/main", out)
        self.git("push", "-q", "origin", "main")
        self.git("fetch", "-q", "origin")
        self.assertEqual(self.check()[0], 0)

    def test_no_rig_with_rules_is_a_note(self):
        for f in (self.rig / ".actual" / "rules").iterdir():
            f.unlink()
        (self.rig / ".actual" / "rules").rmdir()
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("ascii-art: no .actual/rules, so nothing there is checked", out)
        self.assertTrue(out.startswith("ready: CLI, plugin and agent settings in place; no rig has rules yet"), out)

    def test_rules_that_do_not_parse_warn(self):
        self.state["rule_errors"] = 1
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("don't parse and aren't enforced", out)

    def test_json_output(self):
        code, out = self.check("--json")
        payload = json.loads(out)
        self.assertEqual(payload["exit"], code)
        self.assertEqual(payload["summary"], "ready: CLI, plugin and agent settings in place; checks on for ascii-art")
        self.assertTrue(all(f["level"] in ("ok", "note") for f in payload["findings"]))

    def test_run_sh_passes_the_exit_through(self):
        self.state["version"] = "0.19.1"
        self.save()
        env = dict(os.environ, GC_PACK_DIR=str(PACK), GC_CITY_PATH=str(self.city))
        done = subprocess.run([str(PACK / "doctor" / "setup" / "run.sh")], cwd=PACK, env=env,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertTrue(done.stdout.startswith("not ready: actual 0.19.1 is older than 0.20.0"), done.stdout)


class ClaudeCheckTests(Box):
    """A city whose agents run Claude Code, with the plugin installed for the user and turned on."""

    def setUp(self):
        super().setUp()
        self.city_runs("claude")
        self.install_claude_plugin()

    def test_a_claude_city_passes_without_codex(self):
        (self.bin / "codex").unlink()
        (self.home / ".codex" / "hooks.json").unlink()
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("ok    plugin 3.7.6 in Claude Code, installed for your user and turned on", out)
        self.assertIn("plugin 3.7.6 needs 0.20.0 or newer", out)
        self.assertNotIn("hooks.json", out)

    def test_no_plugin_fails_and_names_the_fix(self):
        self.state.pop("claude_plugin")
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("the Actual plugin isn't installed in Claude Code, so", out.splitlines()[0])
        self.assertIn("--fix", out.splitlines()[0])

    def test_a_project_only_install_fails(self):
        self.state["claude_plugin"]["scope"] = "project"
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("is installed in Claude Code only at project scope, which reaches one project", out)

    def test_a_turned_off_plugin_fails(self):
        self.state["claude_plugin"]["enabled"] = False
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("the Actual plugin is turned off in Claude Code", out)
        self.assertIn("--fix", out.splitlines()[0])

    def test_a_missing_copy_fails(self):
        self.state["plugin_version"] = "9.9.9"  # Claude Code lists a copy that isn't on disk
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("which doesn't exist: claude plugin uninstall actual@actual-ai", out)

    def test_an_unreadable_plugin_list_fails(self):
        self.state["claude_list_fails"] = True
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("claude plugin list --json failed (plugin list failed)", out)

    def test_missing_claude_fails(self):
        (self.bin / "claude").unlink()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("Claude Code isn't on PATH", out)

    def test_a_claude_home_moved_in_city_toml_is_read_there(self):
        agents = self.home / ".claude-agents"
        self.state["gc_config"]["Workspace"]["Env"]["CLAUDE_CONFIG_DIR"] = "$HOME/.claude-agents"
        code, out = self.check()
        self.assertEqual(code, 2, out)  # installed in your own ~/.claude, not in the agents' home
        self.assertIn(f"the Actual plugin isn't installed in Claude Code at {agents}, so", out.splitlines()[0])
        self.assertEqual({c["config_dir"] for c in self.calls("claude")}, {str(agents)})

    def test_tools_only_the_agents_path_finds_share_a_note(self):
        local_bin = self.home / ".local" / "bin"
        self.remove_cli()
        self.install_cli(local_bin)
        (self.bin / "claude").rename(local_bin / "claude")  # where Claude Code's own installer puts it
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("ok    plugin 3.7.6 in Claude Code, installed for your user and turned on", out)
        self.assertIn(f"note  actual and claude are in {local_bin}, which is on the PATH gc gives agents but not on "
                      "your shell's: to run them yourself", out)

    def test_the_floor_comes_from_the_claude_copy(self):
        self.state.update(min_cli="0.22.0", plugin_version="3.8.0")
        self.save()
        self.install_claude_plugin()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("actual 0.21.0 is older than 0.22.0 (plugin 3.8.0 needs 0.22.0 or newer)", out)

    def test_a_city_running_both_checks_both(self):
        self.city_runs("claude", "codex")
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("plugin 3.7.6 in Claude Code", out)
        self.assertIn("plugin 3.7.6 in Codex, its hooks in", out)

    def test_a_city_running_both_on_a_codex_only_machine_skips_claude_code(self):
        self.city_runs("claude", "codex")
        self.state["gc_config"]["Agents"].append({"Name": "claude-agent", "Provider": "claude", "Dir": "ascii-art"})
        (self.bin / "claude").unlink()
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines()[0], "ready: CLI, plugin and agent settings in place; checks on for ascii-art")
        self.assertIn("note  Claude Code isn't on PATH, so the check skips it, and the 2 agent(s) that run it can't "
                      "start: claude-agent, ascii-art/claude-agent", out)
        self.assertIn("plugin 3.7.6 in Codex, its hooks in", out)

    def test_a_city_running_both_on_a_claude_only_machine_skips_codex(self):
        self.city_runs("claude", "codex")
        (self.bin / "codex").unlink()
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("note  Codex isn't on PATH, so the check skips it, and the 1 agent(s) that run it can't start: "
                      "codex-agent", out)
        self.assertIn("plugin 3.7.6 in Claude Code", out)
        self.assertNotIn("hooks.json", out)  # Codex's hooks aren't read

    def test_a_city_running_both_on_a_machine_with_neither_fails(self):
        self.city_runs("claude", "codex")
        (self.bin / "claude").unlink()
        (self.bin / "codex").unlink()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertEqual(out.splitlines()[0], "not ready: neither Claude Code nor Codex is on PATH, and the plugin "
                                              "runs inside one of them: install one of them first")

    def test_a_city_running_neither_warns(self):
        self.city_runs("gemini")
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("none of the city's agents runs Claude Code or Codex", out)
        self.assertEqual(self.calls("claude") + self.calls("codex"), [])

    def test_agents_on_other_providers_are_a_note(self):
        self.city_runs("claude", "gemini")
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("note  1 agent(s) run neither Claude Code nor Codex, so the plugin can't check their changes: "
                      "gemini-agent", out)

    def test_agents_with_their_own_start_command_are_left_out(self):
        self.state["gc_config"]["Agents"].append({"Name": "control-dispatcher", "Provider": "",
                                                  "StartCommand": "sh -c 'gc convoy control --serve'"})
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertNotIn("control-dispatcher", out)

    def test_the_workspace_provider_covers_agents_without_one(self):
        config = self.state["gc_config"]
        config["Agents"] = [{"Name": "mayor", "Provider": ""}]
        config["Workspace"]["Provider"] = "claude"
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("plugin 3.7.6 in Claude Code", out)

    def test_with_no_city_each_agent_on_path_is_checked(self):
        (self.city / "city.toml").unlink()
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("plugin 3.7.6 in Claude Code", out)
        self.assertIn("plugin 3.7.6 in Codex", out)
        self.assertIn("no city found", out)


class FixTests(Box):
    """The fix starts from a machine with neither the CLI nor the plugin, unless a test says otherwise."""

    def setUp(self):
        super().setUp()
        self.remove_cli()
        (self.home / ".codex" / "hooks.json").unlink()
        for name in ("marketplace", "codex_plugin", "claude_marketplace", "claude_plugin"):
            self.state.pop(name, None)
        self.state["configs"].pop(str(self.agents), None)
        (self.agents / "config.yaml").unlink()
        self.state_dir = self.city / ".gc" / "runtime" / "packs" / "actual"
        os.environ["GC_PACK_STATE_DIR"] = str(self.state_dir)
        self.save()

    def fix(self):
        self.save()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = doctor.main(["fix", "--city", str(self.city)])
        self.load()
        return code, out.getvalue()

    def ran(self):
        """The calls that change something: every stand-in call but the reads of the CLI and Claude Code."""
        return [[c["tool"]] + c["argv"] for c in self.calls()
                if (c["tool"] != "actual" or c["argv"][:2] in (["plugin", "update"], ["config", "set"]))
                and c["argv"][:2] != ["plugin", "list"] and c["argv"][:3] != ["plugin", "marketplace", "list"]]

    def test_npm_installs_into_your_own_folder_then_the_plugin_then_the_agents_config(self):
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        prefix = str(self.home / ".local")
        self.assertEqual(self.ran(), [
            ["npm", "install", "--global", "--prefix", prefix, "@actualai/actual"],
            ["codex", "plugin", "marketplace", "add", "actual-software/actual-plugin"],
            ["codex", "plugin", "add", "actual@actual-ai"],
            ["actual", "plugin", "update", "--agent", "codex"],
            ["actual", "config", "set", "telemetry.enabled", "false"],
            ["actual", "config", "set", "update_check.enabled", "false"],
        ])
        self.assertEqual(self.calls("npm")[0]["update_notifier"], "false")
        sets = [c for c in self.calls("actual") if c["argv"][:2] == ["config", "set"]]
        self.assertTrue(all(c["config_dir"] == str(self.agents) for c in sets), sets)
        self.assertEqual(self.calls("sudo"), [])
        os.environ["PATH"] = self.path(self.home / ".local" / "bin")
        code, out = self.check()
        self.assertEqual(code, 0, out)

    def test_a_fresh_login_reads_ready_once_the_fix_installs_the_cli(self):
        code, out = self.fix()  # npm puts the CLI in ~/.local/bin, which this shell's PATH lacks
        self.assertEqual(code, 0, out)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines()[0], "ready: CLI, plugin and agent settings in place; checks on for ascii-art")
        self.assertIn(f"note  actual is in {self.home / '.local' / 'bin'}, which is on the PATH gc gives agents", out)

    def test_every_command_goes_to_the_log_in_the_city(self):
        self.fix()
        log = (self.state_dir / "setup-fix.log").read_text(encoding="utf-8")
        self.assertIn("$ ", log)
        for command in ("install --global --prefix", "plugin marketplace add actual-software/actual-plugin",
                        "plugin add actual@actual-ai", "plugin update --agent codex",
                        f"ACTUAL_CONFIG_DIR={self.agents} ", "config set update_check.enabled false"):
            self.assertIn(command, log)
        self.assertIn("    exit 0", log)

    def test_homebrew_comes_first_where_it_is_installed(self):
        self.brew_bin.mkdir()
        (self.brew_bin / "brew").symlink_to(self.fakes / "brew")
        os.environ["PATH"] = self.path(self.brew_bin)
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual([c["argv"] for c in self.calls("brew")], [["install", "actual-software/actual/actual"]])
        self.assertEqual(self.calls("npm"), [])

    def test_an_old_homebrew_cli_is_upgraded(self):
        self.brew_bin.mkdir()
        (self.brew_bin / "brew").symlink_to(self.fakes / "brew")
        self.install_cli(self.brew_bin)
        self.state.update(version="0.19.1", channel="homebrew")
        os.environ["PATH"] = self.path(self.brew_bin)
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual([c["argv"] for c in self.calls("brew")], [["upgrade", "actual-software/actual/actual"]])

    def test_an_old_cli_in_your_own_folder_is_reinstalled_there(self):
        self.install_cli(self.home / ".local" / "bin")
        self.state["version"] = "0.19.1"
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        prefix = str(self.home / ".local")
        self.assertEqual([c["argv"] for c in self.calls("npm")],
                         [["install", "--global", "--prefix", prefix, "@actualai/actual@latest"]])

    def test_an_old_cli_installed_elsewhere_is_left_alone(self):
        self.install_cli(self.bin)
        self.state.update(version="0.19.1", channel="other", upgrade="actual self-update")
        code, out = self.fix()
        self.assertEqual(code, 1, out)
        self.assertIn("so the fix leaves it: actual self-update", out)
        self.assertEqual(self.calls("npm") + self.calls("brew") + self.calls("codex"), [])

    def test_a_claude_city_installs_through_claude_code(self):
        self.city_runs("claude")
        (self.bin / "codex").unlink()  # a Claude Code city needs no Codex
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        prefix = str(self.home / ".local")
        self.assertEqual(self.ran(), [
            ["npm", "install", "--global", "--prefix", prefix, "@actualai/actual"],
            ["claude", "plugin", "marketplace", "add", "actual-software/actual-plugin"],
            ["claude", "plugin", "install", "actual@actual-ai", "--scope", "user"],
            ["actual", "config", "set", "telemetry.enabled", "false"],
            ["actual", "config", "set", "update_check.enabled", "false"],
        ])
        self.assertIn("fix for Claude Code (log:", out.splitlines()[0])
        os.environ["PATH"] = self.path(self.home / ".local" / "bin")
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("ok    plugin 3.7.6 in Claude Code, installed for your user and turned on", out)

    def test_a_city_running_both_gets_both(self):
        self.city_runs("claude", "codex")
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        plugin_steps = [r[:3] for r in self.ran() if r[0] in ("claude", "codex")]
        self.assertEqual(plugin_steps, [["claude", "plugin", "marketplace"], ["claude", "plugin", "install"],
                                        ["codex", "plugin", "marketplace"], ["codex", "plugin", "add"]])
        os.environ["PATH"] = self.path(self.home / ".local" / "bin")
        self.assertEqual(self.check()[0], 0)

    def test_a_city_running_both_on_a_codex_only_machine_gets_codex(self):
        self.city_runs("claude", "codex")
        (self.bin / "claude").unlink()
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        prefix = str(self.home / ".local")
        self.assertEqual(self.ran(), [
            ["npm", "install", "--global", "--prefix", prefix, "@actualai/actual"],
            ["codex", "plugin", "marketplace", "add", "actual-software/actual-plugin"],
            ["codex", "plugin", "add", "actual@actual-ai"],
            ["actual", "plugin", "update", "--agent", "codex"],
            ["actual", "config", "set", "telemetry.enabled", "false"],
            ["actual", "config", "set", "update_check.enabled", "false"],
        ])
        self.assertIn("fix for Codex (log:", out.splitlines()[0])
        self.assertIn("plugin: Claude Code isn't on PATH, so the fix skips it, and the 1 agent(s) that run it can't "
                      "start: claude-agent", out)
        os.environ["PATH"] = self.path(self.home / ".local" / "bin")
        code, out = self.check()
        self.assertEqual(code, 0, out)

    def test_a_city_running_both_on_a_claude_only_machine_gets_claude_code(self):
        self.city_runs("claude", "codex")
        (self.bin / "codex").unlink()
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        prefix = str(self.home / ".local")
        self.assertEqual(self.ran(), [
            ["npm", "install", "--global", "--prefix", prefix, "@actualai/actual"],
            ["claude", "plugin", "marketplace", "add", "actual-software/actual-plugin"],
            ["claude", "plugin", "install", "actual@actual-ai", "--scope", "user"],
            ["actual", "config", "set", "telemetry.enabled", "false"],
            ["actual", "config", "set", "update_check.enabled", "false"],
        ])
        self.assertIn("fix for Claude Code (log:", out.splitlines()[0])
        self.assertIn("plugin: Codex isn't on PATH, so the fix skips it", out)
        os.environ["PATH"] = self.path(self.home / ".local" / "bin")
        code, out = self.check()
        self.assertEqual(code, 0, out)

    def test_a_city_running_both_on_a_machine_with_neither_stops_after_the_cli(self):
        self.city_runs("claude", "codex")
        (self.bin / "claude").unlink()
        (self.bin / "codex").unlink()
        code, out = self.fix()
        self.assertEqual(code, 1, out)
        self.assertIn("fix for Claude Code and Codex (log:", out.splitlines()[0])
        self.assertIn("plugin: neither Claude Code nor Codex is on PATH; install one of them, then run the fix again",
                      out)
        self.assertEqual(self.ran(), [["npm", "install", "--global", "--prefix", str(self.home / ".local"),
                                       "@actualai/actual"]])

    def test_a_turned_off_claude_plugin_is_only_turned_on(self):
        self.city_runs("claude")
        self.install_cli(self.bin)
        self.install_claude_plugin()
        self.state["claude_plugin"]["enabled"] = False
        self.set_agent_config()
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), [["claude", "plugin", "enable", "actual@actual-ai", "--scope", "user"]])

    def test_a_known_marketplace_is_not_added_again(self):
        self.city_runs("claude")
        self.install_cli(self.bin)
        self.set_agent_config()
        self.state["claude_marketplace"] = {"autoUpdate": True}  # on disk, the plugin uninstalled
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), [["claude", "plugin", "install", "actual@actual-ai", "--scope", "user"]])
        self.assertEqual(self.state["claude_marketplace"], {"autoUpdate": True})

    def test_an_unreadable_marketplace_list_stops_before_any_claude_write(self):
        self.city_runs("claude")
        self.install_cli(self.bin)
        self.state["claude_marketplace_list_fails"] = True
        code, out = self.fix()
        self.assertEqual(code, 1, out)
        self.assertIn("couldn't read Claude Code's marketplaces (marketplace list failed)", out)
        self.assertEqual(self.ran(), [])

    def test_a_codex_marketplace_already_added_is_left_as_it_is(self):
        self.install_cli(self.bin)
        self.set_agent_config()
        self.state["marketplace"] = "pinned"  # added with --ref, so a plain add fails
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), [["codex", "plugin", "add", "actual@actual-ai"],
                                      ["actual", "plugin", "update", "--agent", "codex"]])
        self.assertEqual(self.state["marketplace"], "pinned")
        self.assertEqual(self.check()[0], 0)

    def test_a_codex_plugin_already_added_only_gets_its_hooks(self):
        self.install_cli(self.bin)
        self.set_agent_config()
        self.state.update(marketplace=True, codex_plugin=True)
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), [["actual", "plugin", "update", "--agent", "codex"]])

    def test_unreadable_codex_lists_stop_before_any_codex_write(self):
        self.install_cli(self.bin)
        self.state["codex_lists_fail"] = True
        code, out = self.fix()
        self.assertEqual(code, 1, out)
        self.assertIn("couldn't read what Codex has added (codex plugin marketplace list --json failed: error: "
                      "unexpected argument '--json' found), so the fix leaves it alone", out)
        self.assertEqual(self.ran(), [])

    def test_homes_moved_in_city_toml_are_set_up_there(self):
        self.city_runs("claude", "codex")
        claude_home, codex_home = self.home / ".claude-agents", self.home / ".codex-agents"
        self.state["gc_config"]["Workspace"]["Env"].update(CLAUDE_CONFIG_DIR="$HOME/.claude-agents",
                                                           CODEX_HOME="$HOME/.codex-agents")
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual({c["config_dir"] for c in self.calls("claude")}, {str(claude_home)})
        self.assertEqual({c["codex_home"] for c in self.calls("codex")}, {str(codex_home)})
        updates = [c for c in self.calls("actual") if c["argv"][:2] == ["plugin", "update"]]
        self.assertEqual([c["codex_home"] for c in updates], [str(codex_home)])
        self.assertTrue((codex_home / "hooks.json").is_file())
        self.assertFalse((self.home / ".codex" / "hooks.json").exists())  # your own Codex is as it was
        log = (self.state_dir / "setup-fix.log").read_text(encoding="utf-8")
        self.assertIn(f"$ CODEX_HOME={codex_home} {self.bin / 'codex'} plugin add actual@actual-ai", log)
        self.assertIn(f"$ CLAUDE_CONFIG_DIR={claude_home} {self.bin / 'claude'} plugin install actual@actual-ai", log)
        self.assertEqual(self.check()[0], 0)

    def test_a_city_running_neither_installs_nothing(self):
        self.city_runs("gemini")
        code, out = self.fix()
        self.assertEqual(code, 1, out)
        self.assertIn("none of the city's agents runs Claude Code or Codex", out)
        self.assertEqual(self.ran(), [])

    def test_nothing_missing_means_nothing_installed(self):
        self.install_cli(self.bin)
        self.state.update(codex_plugin=True)
        self.save()
        self.fake("plugin", "update", "--agent", "codex")
        self.set_agent_config()
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), [])

    def test_no_codex_stops_the_fix_after_the_cli(self):
        (self.bin / "codex").unlink()
        code, out = self.fix()
        self.assertEqual(code, 1, out)
        self.assertIn("Codex isn't on PATH", out)
        self.assertIn("help.md", out.splitlines()[-1])
        self.assertEqual(len(self.calls("npm")), 1)

    def test_no_installer_stops_the_fix(self):
        (self.bin / "npm").unlink()
        code, out = self.fix()
        self.assertEqual(code, 1, out)
        self.assertIn("neither Homebrew nor npm is on PATH", out)

    def test_your_own_model_carries_over_to_the_agents(self):
        self.fake("config", "set", "model", "gpt-6-astra", config_dir=self.own)
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.state["configs"][str(self.agents)]["model"], "gpt-6-astra")

    def test_no_agent_folder_in_city_toml_leaves_the_agents_alone(self):
        del self.state["gc_config"]["Workspace"]["Env"]["ACTUAL_CONFIG_DIR"]
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        self.assertIn("names no usable ACTUAL_CONFIG_DIR", out)
        self.assertFalse(any(c["argv"][:2] == ["config", "set"] for c in self.calls("actual")))

    def test_fix_sh_runs_the_fix(self):
        # The CLI in place, since fix.sh's own process keeps gc's platform folders on the agents' PATH, where a real
        # Homebrew could answer.
        self.install_cli(self.bin)
        env = dict(os.environ, GC_PACK_DIR=str(PACK), GC_CITY_PATH=str(self.city))
        done = subprocess.run([str(PACK / "doctor" / "setup" / "fix.sh")], cwd=PACK, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((self.state_dir / "setup-fix.log").is_file())


class FixtureTests(unittest.TestCase):
    """The sample rig's decision, in the two files `actual adr create` writes, and the diffs it judges.

    One diff breaks the decision's width rule and nothing else; the other breaks nothing.
    """

    def art(self, name):
        lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
        self.assertIn("+++ b/ascii/w.md", lines)
        added = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
        start, end = added.index("```text"), len(added) - 1 - added[::-1].index("```")
        return added, added[start + 1:end]

    def parse(self, folder):
        [path] = sorted((SAMPLE / folder).glob("*.md"))
        text = path.read_text(encoding="utf-8")
        head, body = text.split("\n---\n", 1)
        self.assertTrue(head.startswith("---\nversion: 2\n"), path)
        return path, head, body

    def test_the_decision_and_its_rule_file_agree(self):
        doc, doc_head, doc_body = self.parse("docs/adr")
        rules, rules_head, rules_body = self.parse(".actual/rules")
        adr_id = re.search(r"^    adr_id: (\S+)$", doc_head, re.M).group(1)
        self.assertTrue(doc.name.startswith(adr_id + "-"), doc.name)
        self.assertIn(f"    adr_id: {adr_id}\n    status: accepted\n", doc_head)
        self.assertIn(f"    adr_id: {adr_id}\n    status: accepted\n", rules_head)
        self.assertIn(f"      path: docs/adr/{doc.name}\n", rules_head)
        for head in (doc_head, rules_head):
            self.assertIn("  scope:\n    root: .\n    paths:\n      - ascii/**", head)
        decided = re.findall(r"^\d+\. (MUST: .+)$", doc_body.split("## Decision\n", 1)[1].split("\n## ")[0], re.M)
        listed = re.findall(r"^- \*\*(R-[0-9A-F]{8}-\d{3})\*\* (.+)$", rules_body, re.M)
        self.assertEqual(len(decided), 13)
        self.assertEqual([statement for _, statement in listed], decided)
        prefix = "R-" + adr_id.split("-")[0].upper()
        self.assertEqual([rule for rule, _ in listed], [f"{prefix}-{n:03d}" for n in range(1, 14)])

    def test_the_decision_has_every_section(self):
        _, _, body = self.parse("docs/adr")
        self.assertEqual(re.findall(r"^## (.+)$", body, re.M),
                         ["Context", "Decision", "Rationale", "Consequences", "References"])
        self.assertRegex(body, r"\nStatus: accepted\nDate: \d{4}-\d{2}-\d{2}\nDeciders: .+\n")

    def test_the_width_rule_is_the_one_too_wide_breaks(self):
        _, _, body = self.parse(".actual/rules")
        self.assertRegex(body, r"\*\*R-[0-9A-F]{8}-009\*\* MUST: The ASCII art is at most 40 columns wide")

    def test_too_wide_breaks_only_the_width(self):
        added, art = self.art("too-wide.diff")
        self.assertGreater(max(len(a) for a in art), 40)
        self.assertLessEqual(len(art), 40)
        self.assertTrue(all(32 <= ord(c) <= 126 for a in art for c in a))
        self.assertTrue(all(a == a.rstrip() for a in art))
        self.assertEqual(added[0], "# W")

    def test_conforming_fits(self):
        added, art = self.art("conforming.diff")
        self.assertLessEqual(max(len(a) for a in art), 40)
        self.assertLessEqual(len(art), 40)
        self.assertTrue(all(a == a.rstrip() for a in art))
        self.assertEqual(added[-2:], self.art("too-wide.diff")[0][-2:])  # the same two-line rhyme


class ProviderFamilyTests(unittest.TestCase):
    """provider_family follows a custom provider's base the way gc's BuiltinFamily does."""

    PROVIDERS = {
        "claude": {"Base": "builtin:claude"},
        "claude-builder": {"Base": "claude"},
        "fast": {"Base": "provider:claude-builder"},
        "codex": {"Base": None},
        "wrapper": {"Base": None, "Command": "codex"},
        "opted-out": {"Base": ""},
        "loop-a": {"Base": "provider:loop-b"},
        "loop-b": {"Base": "provider:loop-a"},
    }

    def family(self, name):
        return doctor.provider_family(name, self.PROVIDERS)

    def test_bases_lead_to_the_built_in(self):
        self.assertEqual(self.family("claude"), "claude")
        self.assertEqual(self.family("claude-builder"), "claude")
        self.assertEqual(self.family("fast"), "claude")

    def test_no_base_keeps_a_built_in_name_or_command(self):
        self.assertEqual(self.family("codex"), "codex")
        self.assertEqual(self.family("wrapper"), "codex")

    def test_others_are_neither(self):
        for name in ("opted-out", "loop-a", "gemini", ""):
            self.assertNotIn(self.family(name), doctor.HOSTS, name)


class AgentPathTests(unittest.TestCase):
    """agent_path orders the folders the way gascity's searchpath.ExpandPath does."""

    def test_the_order_gc_builds(self):
        self.addCleanup(setattr, doctor, "GC_SYSTEM_DIRS", doctor.GC_SYSTEM_DIRS)
        doctor.GC_SYSTEM_DIRS = {sys.platform: ("/opt/tools/bin",)}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"HOME": tmp}):
            home = Path(tmp)
            node = home / ".nvm" / "versions" / "node"
            for folder in (home / ".cargo" / "bin", node / "v18.20.4" / "bin", node / "v22.11.0" / "bin"):
                folder.mkdir(parents=True)
            got = doctor.agent_path(os.pathsep.join(["/usr/bin", str(home / ".local" / "bin"), " ", "/usr/bin"]))
        self.assertEqual(got.split(os.pathsep), [
            str(home / ".local" / "bin"), str(home / "bin"), "/usr/bin", str(home / ".cargo" / "bin"),
            str(node / "v22.11.0" / "bin"), str(node / "v18.20.4" / "bin"), "/opt/tools/bin"])


class FragmentTests(unittest.TestCase):
    def setUp(self):
        self.text = (PACK / "template-fragments" / "actual-guardrails.template.md").read_text(encoding="utf-8")

    def test_fragment_name_matches_the_append_line(self):
        self.assertTrue(self.text.startswith('{{ define "actual-guardrails" -}}'))
        self.assertEqual(doctor.FRAGMENT, "actual-guardrails")

    def test_fragment_names_the_install_steps(self):
        self.assertIn(doctor.FIX_COMMAND, self.text)
        self.assertIn("https://docs.actual.ai/install-plugin", self.text)


if __name__ == "__main__":
    unittest.main()
