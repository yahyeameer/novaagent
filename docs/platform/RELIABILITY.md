# Keeping work going

Three runtime features that NOVA declares, compiles and shows in the Control Centre.

| | Declared in | Runtime key | Default |
|---|---|---|---|
| Backup models | `deployment.yaml` `provider.backups`, or an agent's `model.backups` | `fallback_providers` | none |
| Auto-resume of subagents | an agent's `limits.delegation.auto_resume` | `delegation.auto_resume` | off |
| Missed schedules | an automation's `if_missed: run_once \| skip` | the job's `catch_up` | the runtime's own rule |

## Backup models

- A backup with no `provider` uses the main provider, endpoint and key.
- A backup on another provider inherits nothing. Its key goes in the agent's `.env`. A missing
  one is a warning, not a "not ready", because the agent still runs on its main model.
- An agent that names a different provider for itself does **not** inherit the deployment's
  backups. Pinning an agent to one provider is usually a data residency decision, and an
  outage must not undo it. Give that agent its own `backups` if it should have some.
- `backups: []` on an agent means none, on purpose.
- The runtime applies the main model's `context_window` to backups as well. Choose backups
  whose window is at least as large.

## Auto-resume

Continues a subagent stopped by a gateway restart, a crash or a usage limit, at most twice, and
until `auto_resume_deadline_minutes` (runtime default 360). Only a running gateway does this,
for the agents it serves. Board tasks do not need it: the dispatcher already restarts them.
It is off by default because it spends tokens with nobody watching.

The agent must be allowed to start subagents at all. Under a tenant policy with an allow-list
that means `delegate_task` in its `tools.allow` or in a permission it holds. `nova apply` and
the Control Centre say so when it is missing.

It is a switch, not a limit, and `nova/runtime/hermes/limits.py` classifies it that way. The
deadline is a limit.

## Missed schedules

Never a replay of every missed run. `run_once` gives one late run, `skip` waits for the next
time. Left out, repeating work runs once, late. A skipped run is shown as `missed`.

`nova apply` validates `automations/*.yaml` in a bundle but does not schedule them. Declare a
schedule from the Automations screen or `POST /platform/v1/automations`.

## Applying a deployment change

`nova apply` compares what it would write with what it last wrote, not only the agent's own
declaration. Changing the provider, the backups, the branding or NOVA itself therefore
rewrites every agent it affects. Earlier versions reported those agents as unchanged. The
first apply after upgrading rewrites each agent once.
