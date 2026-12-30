# The usage ledger

(`docs/` is gitignored; this file is local.) The platform's own record of what each organization, workspace and person
spent on models. It is the base of the supervisor's usage screens, the budgets and the month-end projection that come
next (docs/platform_operator.md, "Not done yet").

## What is stored

One row per `(organization, day, workspace, user, model, source)` in the PostgreSQL table `usage_daily`, added to as
requests finish (`persistence/usage_ledger.py`). Counts and prices only: never a prompt, an answer or a document.

| Column | Meaning |
|---|---|
| `tenant_id` | the organization (WorkOS organization id) |
| `day` | the UTC day. A month in a report is a UTC month |
| `project_id` | the workspace (the UI says workspace, the code says project). `''` means not in a workspace |
| `user_id` | the WorkOS user id |
| `model` | the gateway endpoint that answered (routing and answering models are separate rows) |
| `source` | `chat`, `agent`, `rag` (a document question) or `prompt_lab` |
| `calls` | model calls (an agent run makes several) |
| `input_tokens`, `output_tokens`, `total_tokens` | what the provider reported |
| `estimated_tokens` | the part of the total with no provider split (a rough estimate, or a total only) |
| `cost_usd` | the cost of the **priced** calls, fixed when they were made, from `LLM_PRICING` at that time |
| `unpriced_calls` | calls whose model has no price. Unknown is not zero: a report must say "cost incomplete" when this is above 0 |

## Where the workspace comes from

| Spend | Workspace |
|---|---|
| A question in a channel (`/projects/{id}/channels/.../ask`) | the channel's workspace |
| An agent run naming a library agent | the workspace that agent belongs to |
| Built-in agent, "auto" supervisor, plain chat, a question to the whole organization's documents, prompt lab | none (`''`) |

So a workspace budget only limits spend that happens inside a workspace. **Decided (2026-11-04): personal chat and
organization-wide document questions do not belong to a workspace, and will not.** The administrator's split of the
organization's budget therefore has one more share besides the workspaces: "everything else" (the `''` bucket). Every
token then falls under some limit. A workspace budget never covers someone's personal chat. If "No workspace" turns out
to be most of an organization's use (the Analytics screen shows it), revisit this.

## What is not in it (yet)

* Title writing (`CHAT_TITLE_MODEL`), the judge and evaluation jobs, ingestion. They do not go through
  `record_tokens`, the one place the four spending routes report to. They are small or administrator-run; add them
  when a report needs them.
* Answers served from the response cache: no model was called, so nothing was spent.
* A request made with authentication off (local development) has no organization, so it is not recorded.
* Rows from before this change: there are none. The ledger starts empty.

## Behaviour to rely on

* Written after the answer exists, best effort. A database that cannot be written costs one warning in the log
  (`could not record usage for request ...`, the exception's type only) and never a failed answer.
* Adding is a sum in SQL (`ON CONFLICT ... DO UPDATE SET x = x + new`), so replicas never overwrite each other.
* The Redis counters (`quota:*`) still do the limiting. The ledger reports. They count the same tokens twice, so they
  can differ by what Redis lost.
* **Its own small pool**, `POOL_MAX` (4) connections per API process, opened on a process's first write (never before the
  web server forks) and closed at shutdown. A request waits at most `POOL_WAIT_SECONDS` (1 s) for one, then goes without
  its row. The rest of the API still opens a connection per use; this does not change that.
* **Cool-off.** When the database cannot be reached the ledger is skipped for `COOL_OFF_SECONDS` (30 s), so an outage
  costs requests nothing instead of a timeout each. Skipped requests are logged by id (`usage ledger unavailable:
  request ... was not recorded`) and their usage is not added later. A row the table refuses is logged for that request
  only, with no cool-off. A connection the server dropped is replaced by the pool, not handed out.
* The table is created on first use under advisory lock 714028699.

## Tests

* `tests/unit/test_usage_ledger.py`: events, pricing, never raising, the agent's workspace.
* `tests/unit/conftest.py` (`usage_events`): no unit test writes to the real table; the events are collected instead.
* `tests/integration/test_usage_ledger_postgres.py`: SQL on a real PostgreSQL, including four writers at once.
  Needs the disposable stack: `docker compose -p ai-lab-it -f tests/integration/jobs_stack/docker-compose.yml up -d --wait`.

## The Analytics screen (administrators)

`GET /org/usage?period=today|7d|30d|month` (`api/usage_routes.py`, `Action.ORG_USAGE_READ`, administrators only) returns
the caller's own organization's use: totals, per day (quiet days as zeros), per model, per workspace, per person, and per
person within each workspace. The organization is the verified session's, never a parameter. The menu entry
(`/app/analytics`) is shown by `features.usage_admin`, which follows the same role table. Names come from `/org/members`
and `/projects`; an id with no name is shown as "Former member" or "Deleted workspace". Tokens and calls only: no
dollars (the supervisor's usage screens and the budgets will show money), and nothing that was asked or answered.
Days are UTC, so "this month" starts at 00:00 UTC on the 1st. A platform session never gets this page.

## Look at it

```sql
SELECT day, model, source, sum(total_tokens) AS tokens, sum(cost_usd) AS cost, sum(unpriced_calls) AS unpriced
FROM usage_daily WHERE tenant_id = 'org_...' AND day >= date_trunc('month', now())::date
GROUP BY day, model, source ORDER BY day;
```
