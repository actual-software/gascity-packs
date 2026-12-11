{{ define "actual-guardrails" -}}
## Architecture decisions: a stopped turn means fix the change

In a rig with a `.actual/rules` folder, the Actual AI plugin checks your changes against the rig's architecture decision records (ADRs) when each turn ends. A change that breaks a rule comes back to you with the decision, the rule's ID and why.

Nobody watches your session to approve an exception, so when a check sends a change back:

- Change the work until it follows every rule the check names, then end the turn again so the check reruns.
- Do this even when your task asked for what the rule forbids. A task can't waive a decision record; build the version that follows it and say in your summary which rule changed the result.
- Never override a rule, edit or delete anything under `.actual/` or the rig's decision records, or set `ACTUAL_HOOKS=off`. If a rule looks wrong, finish the conforming version and say why in your summary.
{{- end }}
