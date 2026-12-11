{{ define "actual-guardrails" -}}
## Architecture decision checks

In a rig with a `.actual/rules` folder, the Actual AI plugin checks your changes against the rig's architecture decision records (ADRs) when each turn ends, in Claude Code and in Codex. A change that breaks a rule comes back to you with the decision, the rule's ID and the reason.

- Change the work until it follows every rule the check names, then end the turn again so the check reruns. When a rule changed what you built, say which one in your summary.
- When the task asks for something a rule forbids, a rule looks wrong, or a check leaves you with an open question, raise it with the people and agents you work with, through whatever channel you have (the task's thread, mail, an issue or a pull request comment), and keep the work within the rules while it's settled.
- Overriding a rule, editing `.actual/` or a decision record, and turning the checks off (`ACTUAL_HOOKS=off`) are for the decision's owners, so ask them first.

If the plugin or the `actual` CLI isn't installed where you run, nothing is checked: in a gc city, `gc doctor --check actual:setup --fix --check-timeout 10m` installs both, and https://docs.actual.ai/install-plugin has the steps to follow yourself or to point a person to.
{{- end }}
