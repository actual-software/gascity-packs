"""Tests for actual_doctor.py. Run from the pack folder: python3 -m unittest discover -s tests"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACK = Path(__file__).resolve().parents[1]
TOOL = PACK / "assets" / "scripts" / "actual_doctor.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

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
log("actual", no_update=os.environ.get("ACTUAL_NO_UPDATE_CHECK"), config_dir=os.environ.get("ACTUAL_CONFIG_DIR"))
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
    print(json.dumps({"summary": {"documents": len(docs), "rules": 3 * len(docs), "warnings": 0,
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
log("codex")
if args == ["plugin", "marketplace", "add", "actual-software/actual-plugin"]:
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
    """A temporary home, city and rig, with stand-ins on a PATH that holds nothing else but git and python3."""

    def setUp(self):
        self.saved_env = dict(os.environ)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = root = Path(self.tmp.name)
        self.fakes = root / "fakes"
        self.bin = root / "bin"
        self.brew_bin = root / "brew-bin"
        self.tools = root / "tools"
        for folder in (self.fakes, self.bin, self.tools):
            folder.mkdir()
        for name, body in (("actual", FAKE_ACTUAL), ("gc", FAKE_GC), ("codex", FAKE_CODEX), ("npm", FAKE_NPM),
                           ("brew", FAKE_BREW), ("sudo", FAKE_SUDO)):
            (self.fakes / name).write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            (self.fakes / name).chmod(0o755)
        for name in ("gc", "codex", "npm", "sudo"):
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
        self.save()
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
            "runner": "codex-cli", "telemetry.enabled": "false", "update_check.enabled": "false"}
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
        (self.rig / ".actual" / "rules").mkdir(parents=True)
        sample = FIXTURES / "rules" / "0001-ascii-art.md"
        (self.rig / ".actual" / "rules" / sample.name).write_text(sample.read_text(encoding="utf-8"), encoding="utf-8")
        if commit:
            self.git("add", ".actual/rules")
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
        self.assertIn("ascii-art: 1 ADR, 3 rules under the checks", out)
        self.assertIn(f"the agents' CLI config in {self.agents} runs checks on codex-cli", out)

    def test_every_cli_call_has_the_update_check_off(self):
        self.check()
        calls = self.calls("actual")
        self.assertGreaterEqual(len(calls), 5)
        self.assertTrue(all(c["no_update"] == "1" for c in calls), calls)

    def test_the_check_installs_and_writes_nothing(self):
        self.check()
        self.assertEqual(self.calls("npm") + self.calls("brew") + self.calls("codex") + self.calls("sudo"), [])
        self.assertFalse(any(c["argv"][:2] in (["config", "set"], ["plugin", "update"]) for c in self.calls("actual")))

    def test_missing_cli_fails_and_names_the_fix(self):
        self.remove_cli()
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("the Actual CLI isn't installed", out.splitlines()[0])
        self.assertIn("gc doctor --check actual:setup --fix --check-timeout 10m", out.splitlines()[0])
        self.assertIn("the rigs weren't checked, since the CLI can't run", out)
        self.assertIn("ok    agents run unattended", out)  # city.toml is read without the CLI

    def test_cli_in_local_bin_off_path_fails(self):
        self.remove_cli()
        self.install_cli(self.home / ".local" / "bin")
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("which isn't on PATH", out.splitlines()[0])
        self.assertNotIn("--fix", out.splitlines()[0])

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
        self.state["gc_config"]["Workspace"] = {"Env": {}}
        self.state["gc_config"]["AgentDefaults"] = {"AppendFragments": ["pii-guard"]}
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn('add ACTUAL_UNATTENDED = "on" under [workspace.env]', out)
        self.assertIn('add "actual-guardrails" to append_fragments', out)
        self.assertIn('add ACTUAL_CONFIG_DIR = "$HOME/.actualai/agents" under [workspace.env]', out)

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
        self.assertIn("lacks runner codex-cli, telemetry.enabled false, update_check.enabled false", out)
        self.assertIn("--fix", out.splitlines()[0])
        self.assertFalse((self.home / ".actualai" / "fresh").exists())

    def test_the_agents_model_is_reported(self):
        self.fake("config", "set", "model", "gpt-6-astra", config_dir=self.agents)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("note  agents' checks ask gpt-6-astra", out)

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


class FixTests(Box):
    """The fix starts from a machine with neither the CLI nor the plugin, unless a test says otherwise."""

    def setUp(self):
        super().setUp()
        self.remove_cli()
        (self.home / ".codex" / "hooks.json").unlink()
        for name in ("marketplace", "codex_plugin"):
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
        """The calls that change something: every stand-in call but the CLI's reads."""
        return [[c["tool"]] + c["argv"] for c in self.calls()
                if c["tool"] != "actual" or c["argv"][:2] in (["plugin", "update"], ["config", "set"])]

    def test_npm_installs_into_your_own_folder_then_the_plugin_then_the_agents_config(self):
        code, out = self.fix()
        self.assertEqual(code, 0, out)
        prefix = str(self.home / ".local")
        self.assertEqual(self.ran(), [
            ["npm", "install", "--global", "--prefix", prefix, "@actualai/actual"],
            ["codex", "plugin", "marketplace", "add", "actual-software/actual-plugin"],
            ["codex", "plugin", "add", "actual@actual-ai"],
            ["actual", "plugin", "update", "--agent", "codex"],
            ["actual", "config", "set", "runner", "codex-cli"],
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
        env = dict(os.environ, GC_PACK_DIR=str(PACK), GC_CITY_PATH=str(self.city))
        done = subprocess.run([str(PACK / "doctor" / "setup" / "fix.sh")], cwd=PACK, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((self.state_dir / "setup-fix.log").is_file())


class FixtureTests(unittest.TestCase):
    """The sample pair: one diff breaks ART-2 of the sample decision and nothing else, one breaks nothing."""

    def art(self, name):
        lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
        self.assertIn("+++ b/ascii/w.md", lines)
        added = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
        start, end = added.index("```text"), len(added) - 1 - added[::-1].index("```")
        return added, added[start + 1:end]

    def test_the_sample_decision_names_the_rules(self):
        text = (FIXTURES / "rules" / "0001-ascii-art.md").read_text(encoding="utf-8")
        for rule in ("ART-1", "ART-2", "ART-3"):
            self.assertIn(f"**{rule}**", text)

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


class FragmentTests(unittest.TestCase):
    def test_fragment_name_matches_the_append_line(self):
        text = (PACK / "template-fragments" / "actual-guardrails.template.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith('{{ define "actual-guardrails" -}}'))
        self.assertEqual(doctor.FRAGMENT, "actual-guardrails")


if __name__ == "__main__":
    unittest.main()
