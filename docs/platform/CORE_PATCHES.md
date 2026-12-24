# Core Patch Budget

Every change to an **upstream-owned** file, with the reason and the seam that was missing.

**The target is near zero.** This ledger is reviewed at every upstream merge. Growth is the signal
that a contributor reached for a core edit where an extension point existed
(`ARCHITECTURE_BOUNDARIES.md` §3).

Before adding a row, answer: *which extension point did I fail to find?* If you cannot name one,
the change probably belongs in `nova/`.

| # | File | Change | Why | Seam that was missing | Merge risk |
|---|---|---|---|---|---|
| 1 | `AGENTS.md` | One row added to the routing table, pointing `nova/`, `deploy/` and `docs/platform/` at `nova/AGENTS.md` | Without it the boundary rules are invisible to future contributors and AI assistants, who are instructed to read the routing table before editing an area | None — this *is* the repo's mechanism for area guidance; it simply has to be registered | **Low.** A single row appended to a stable table |
| 2 | `pyproject.toml` | `pyyaml==6.0.3` kept as a direct dependency | Upstream unified YAML on ruamel and dropped PyYAML; `nova/` is stdlib + PyYAML by rule and imports it in 13 modules | None — a dependency, not a seam. Porting `nova/` to ruamel is the alternative | **Low.** One line; re-check at each upstream merge that the pin still matches the lockfile |
| 3 | `hermes_cli/kanban_db.py`, `kanban_db_connect.py`, `kanban_db_graph.py`, `kanban_ops.py`, `kanban.py`, `kanban_tenant.py` | Tenant as a boundary: one binding per process that an explicit `tenant` cannot widen, scoped reads, guarded writes, tenant-scoped idempotency, and TEMP triggers on every connection of a bound process, so a writer that misses its guard cannot reach another tenant's row | Upstream's `tasks.tenant` is a label; NOVA runs several customers' work on one board | A scope the board applies to every connection | **High.** Upstream edits these files constantly, and a missed site leaks rather than fails. `tests/hermes_cli/test_multitenant_execution.py` is the check |
| 4 | `hermes_cli/kanban_db_dispatch.py`, `kanban_db_respawn_guard.py`, `gateway/kanban_watchers_dispatcher.py` | Per-tenant concurrency cap, fair ordering, and backoff after a failed run | One customer's backlog or crash loop must not consume the dispatcher | A pluggable admission policy | **High.** 1.0 moved the respawn guard to its own file, which is where the backoff now lives |
| 5 | `gateway/session_kanban.py` | `bind_worker_context` binds the card's tenant before its first board connection | 1.0 runs cards in a gateway-owned worker that opens the board before exporting `HERMES_TENANT`, so the worker saw every tenant | A hook before the worker's first connect | **High.** This broke with no merge conflict and no failing test |
| 5a | `hermes_cli/kanban_db_context.py` | A worker prompt takes "Recent work by @profile" and parent results from the card's own tenant only | The gateway builds this prompt unbound, so two clients with an agent of the same name read each other's titles and summaries | A scope the prompt builder applies itself | **High.** It leaks silently. `test_prompts_carry_no_other_tenants_work` is the check |
| 6 | `hermes_cli/default_plugins.py`, `default_plugins_ensure.py` | `plugins.install_defaults: false` declines the default plugins for one home | 1.0 downloads its catalogue's default plugins into every profile and enables them; doing so also reloaded plugins under a running card, which then lost `knowledge_search` | A switch narrower than `security.allow_lazy_installs`, which also refuses dependencies an agent needs | **Medium.** One function and six call sites |
| 7 | `.github/workflows/*`, `.github/actions/*` | Upstream's `blacksmith-*` runners mapped to GitHub-hosted ones | This repository has no access to those runners, so every job would queue forever. Slice, worker and timeout counts in `tests.yml`, `tests-os.yml` and `js-tests.yml` are set for the smaller hosted machines | None — CI infrastructure | **Medium.** Mechanical; redo the mapping at each sync |
| 8 | `scripts/ci/scan_supply_chain.py` | Rename detection runs without git's file limit | A sync moves thousands of files; past the limit every moved file reads as newly added code and the scan reports false criticals | None — CI infrastructure | **Low.** One flag |
| 9 | `scripts/ci/state_db_access_allowlist.tsv` | One line for `nova/runtime/hermes/usage.py` | NOVA reads usage totals read-only from an image that does not run the storage layer | A read-only usage query that needs no storage layer | **Low.** One line |
| 10 | `agent/bedrock_adapter.py` | `bedrock.ambient_credentials: true` in a profile lets it use the machine's AWS role | The gateway serves every agent from one process, and there upstream refuses the role unless each profile carries its own keys. Every Bedrock task and schedule failed on EC2 and EKS | A per-profile way to say "use the machine's identity" for AWS, as `AWS_PROFILE` is for a shared config | **Medium.** One early return in `scoped_aws_session_kwargs`; `tests/agent/test_bedrock_machine_role.py` is the check |
| 11 | `agent/ssl_verify.py` | `install_truststore` also replaces botocore's own reference to `SSLContext` | A worker imports botocore first, and its first request then died in a `RecursionError`. An upstream bug, worth reporting there | None, a bug | **Low.** Three lines; drop when upstream fixes it |

## Not counted here

Paths that do not exist upstream and therefore cannot conflict:

- `nova/**`, `deploy/**`, `docs/nova/**`, `customer/**`
- `tests/nova/**`
- `nova/runtime/hermes/mcp_servers.yaml` — the MCP server list upstream shipped as `optional-mcps/` and deleted in 1.0
- `scripts/check_protected_identifiers.py`

Brand-owned files replaced wholesale and resolved by the `merge=brandours` driver
(`README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `locales/*.yaml`, `assets/**`) are tracked by that
driver, not by this ledger — they are replacements, not patches.

## Anticipated future entries

Recorded here so their cost is visible before they are spent. **None of these are approved yet;
each needs a decision at the time.**

| Candidate | Purpose | Phase | Estimated size |
|---|---|---|---|
| `pyproject.toml` `[project.scripts]` | Add the `nova` console script beside `hermes` | 2+ | 1 line |
| `hermes_constants.py` `get_hermes_home()` | `$NOVA_HOME` → `~/.nova` → `$HERMES_HOME` → `~/.hermes` | 2+ | 1 function |
| Environment accessor | `NOVA_*` resolved before `HERMES_*` | 2+ | 1 helper |
| `providers/__init__.py` | Discover `nova.plugins` alongside `hermes_agent.plugins` | 2+ | 1 line |
| `toolsets.py` | `nova-*` aliases to existing definitions | 2+ | alias map |
| `.gitattributes` | `merge=brandours` for brand-owned paths | 2 | ~6 lines |

Six small additive hook points is the whole budgeted cost of an independent product identity.
