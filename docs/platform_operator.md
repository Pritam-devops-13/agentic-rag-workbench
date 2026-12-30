# The platform supervisor

(`docs/` is gitignored; this file is local.) One person, or a few, supervise the whole platform across organizations. They are
**not** an administrator of any organization and can do nothing inside one.

## The model

| | Organization roles (admin, owner, member) | Platform supervisor |
|---|---|---|
| Scope | one organization | the platform |
| Where it comes from | WorkOS role in that organization | `PLATFORM_SUPERVISORS` (WorkOS user ids) |
| Signs in under | a customer organization | the **Platform** organization (`PLATFORM_ORG_ID`) |
| Tenant actions (chat, documents, agents, members...) | per the role table | **none**: the seam refuses every one (`DenyReason.PLATFORM_SESSION`) |
| `/platform/*` routes | 403 | allowed |
| Observability (consoles, platform-wide metrics) | no, on the server (`features.observability` is false whatever WorkOS says) | yes |

Both must hold for a platform permission: the session is under the Platform organization AND the user is listed. A listed
supervisor who signs in under a customer organization has no platform permissions there.

## Set up (Staging; Production needs its own Platform organization)

1. WorkOS Dashboard > Organizations > create **Platform**, no domains, one member (the supervisor).
2. The supervisor's WorkOS role in it: any. Naming a role `supervisor` is only a label; it grants nothing (a role the role
   table does not know is denied everywhere). The default `member` works.
3. Find the supervisor's **user id** (`user_...`) in WorkOS > Users.
4. In `.env`:
   ```
   PLATFORM_ORG_ID=org_...
   PLATFORM_SUPERVISORS=["user_..."]
   ```
   Both are passed to the API by `docker/docker-compose.mlflow.yml`. If `WORKOS_ORGANIZATION_ID` is set (a single-organization
   deployment) the platform organization is still accepted at sign-in.
5. Recreate the API. The supervisor signs in at `<API>/auth/login?org=platform` (WorkOS then forces the Platform organization);
   they land in a console that has Observability only for now.

## What is enforced where

* `authz/seam.py`: any session whose tenant is the platform organization is denied every `Action`, before any backend.
* `authz/platform.py`: `PlatformAction`, the supervisor role, `platform_allows`. Not WorkOS roles, not the database.
* `api/platform_deps.py`: `require_platform(action)`; every decision (allow and deny) is logged as `platform_decision`.
* `api/feature_flags.py`: `observability` is on only for a platform supervisor; a platform session has no tenant feature.
* Tests: `tests/unit/test_platform.py` (both directions, every `Action`, every route declares its policy).

## The Usage screen (read only)

The supervisor's landing page (`/app/usage`; Observability is the second entry). `GET /platform/usage?period=...` lists
every organization that used a model in the period, with tokens, calls and dollars, and the month-end projection of each;
`GET /platform/organizations/{id}/usage` opens one: per day, model, workspace and person (a workspace opens to its people).
Both need `PlatformAction.USAGE_READ` and are audited like every platform decision. Counts and dollars only.

* **Dollars are only here.** An organization's own Analytics page is built from a query that never reads cost.
* **Unknown is not zero.** A call whose model has no price (`LLM_PRICING`) adds no cost and is counted as unpriced; the
  screen says "Incomplete: N calls used a model with no price". List every model you use in `LLM_PRICING`.
* **Projection** (`core/projection.py`): the cost so far this month, plus the average of the last 7 *full* days times the
  days still to come, as a range (the average plus and minus its day-to-day spread). Today is counted as it stands and
  never extrapolated; a new organization is averaged over the days since it started, not diluted with earlier zeros; with
  no full day of history the screen shows the month so far and says so. It is a trend, not a forecast.
* **The cost chart** answers "is spend under control, and where does the month end?". It is the cumulative cost **this
  month** (always the current UTC month, whatever period the tables show): a solid line for what was spent, a dashed line
  for the projection, and a shaded range. It is drawn from the projection's own figures, so the chart and the month-end
  number cannot disagree: the cone runs from today's spend to the low, expected and high month-end. The range is drawn
  only with **3 or more full days** of history (one day has no spread to show); with fewer, the dashed line is labelled a
  rough guide, and with none only the cost so far is drawn. The text under the chart says which. On an organization's page
  it also draws **its monthly budget** as a line (a hard budget in red, a soft one in grey); the **platform overview has no
  budget line**, because there is no platform-wide budget and a sum of the budgets that happen to be set would be compared
  with spend that includes organizations with none. Every point is also in a table ("Show the numbers"). The API carries
  it as `projection.daily_cost_usd` (the 1st to today, zero-filled) on the platform total and on one organization, never on
  the list of organizations, and `budget` on one organization.
* **The model share** (a donut with the same numbers as a list) is each model's share of the *priced* spend, across all
  organizations on the overview and for one organization on its page (`by_model`; the platform organization is left out).
  Calls with no price are not in the shares and the screen says how many. With no priced model it shows shares of tokens
  and says so. More than five models: the biggest five and one "Other". An organization's own Analytics shows the same
  donut in **tokens**, never in money.
* **Names** are display aids read for the organization being opened: its name from WorkOS (cached ten minutes), its
  workspace names from the workspace table, its people from the WorkOS directory. A name that cannot be read costs only
  the name (the id is shown, with a note), never the numbers. The organization in the path must be one the ledger has
  recorded, so the route cannot be used to look up an arbitrary id. The platform organization is never listed.
* Days are UTC; the month is the UTC month.

## Limits (set here, enforced on the request path)

Open an organization on the Usage page: **Limits** sets its monthly budget (hard or soft), tokens per minute and the models it may
use. The organization's administrator splits the budget among workspaces. See docs/limits.md for what is enforced, where, how
exactly, and what is not covered.

## The Organizations page (`/app/organizations`)

Where the supervisor manages organizations, by **name** (never by WorkOS id). Usage is read only; everything that changes an
organization is here.

* **The list** shows, for every organization: its name and creation date; its **Domain** (with a Verified / Pending / Failed
  badge, "+N more" for further ones, or "No domain": domains are added and verified in the WorkOS portal, not here); **People**
  (how many, and how many are administrators; "Invite people" when there are none; a dash when WorkOS could not be asked, and
  only the first 100 organizations are counted); **Models** (what it actually gets: its own list, else the platform default,
  else every model); and **Budget this month** (spend against the budget the supervisor set, with its state). **Manage** opens
  the organization. The search is always there, with a count. **Default models** opens the platform default list. If the limits
  store is unreachable the names still list and the Models and Budget columns show a dash.
* **Create** an organization on its own page, **New organization** (`/app/organizations/new`): a **name** (2 to 100 characters,
  unique ignoring case), optional **domains** (up to 10 of the organization's own e-mail domains, for example `acme.com`: no
  scheme, no `@`, no path, not a public mail provider such as gmail.com) and optional **people**, each with a role, in two
  ways: **Invite by email** (they may have no account; they accept by e-mail) or **Add existing account** (the address is looked
  up when you add it, so a typo or a person with no account is found before anything is created; they join as soon as the
  organization exists, with nothing to accept). A summary beside the form shows what will be created. Models are "Platform defaults" and limits "None": they are not chosen
  here but on the organization's page once it exists, where every change is recorded.
  * Domains are added to WorkOS as **pending**: they grant nothing (nobody is matched to the organization by one) until verified
    in the WorkOS portal, where existing accounts can also be added to the organization. WorkOS refusing a domain (for example
    it already belongs to another organization) is a 422 with that explanation, not an outage.
  * Creating is two steps: the organization first, then the existing accounts are added and the invitations sent to it (WorkOS
    needs the organization to exist). If some fail the organization is **kept**: the page says it was created, shows each
    address's result, and the rest can be invited from the organization's page. It never creates a second one.
  * Adding an existing account puts that person into the organization **without their acceptance**: the next time they sign in
    they can choose it. That is a deliberate difference from an invitation, so it is the supervisor's action only, logged
    (`platform_member_added`: who, which organization, role, the address's domain, never the address), and a lookup says only
    whether an address has an account and its name.
  * With no one invited, nobody can sign in to the organization until the supervisor invites its first administrator; the page
    says so, and warns when people are invited but none as an administrator.
* **One organization** opens on its own page: a header (name, its domains with their state, when it was created), four figures
  that stay in view (monthly budget with what is used, limit type, allowed models and where they come from, people), and four
  tabs:
  * **Members (n)**: name, e-mail address and role. **Remove** a person (asks first; their membership ends and the WorkOS
    account stays). An organization keeps at least one administrator: its last one cannot be removed. Beside it, **Add
    people**: *Invite by email* (below) or *Add existing account* (the account joins at once, nothing to accept; one result
    per address).
  * **Invitations (n)**: invitations not yet accepted (pending or expired), with the role they were sent with and when they
    expire. Never the link. The supervisor cannot resend or revoke: the organization's administrators can.
  * **Limits & Models**: two cards under one Save. *Monthly budget & limits* (a budget in dollars or "No budget
    (unlimited)", hard or soft, tokens per minute or "No limit") and *Model access* (follow the platform default, or select
    specific models). Each model shows its **provider** (from `LLM_GATEWAY_ENDPOINTS`; blank for a model made by hand in
    MLflow) and its **price per million tokens** (from `LLM_PRICING`; "No price set" when it has none, which is not free).
    A search box appears above six models. While following the default the models are shown read only, so you can see what
    the organization gets. Below: the administrator's workspace shares (read only) and the five newest changes.
  * **Changes**: every recorded change to the budget, limits, models and shares, with who made it, newest first, older ones on
    request (`GET .../limits/audit?before=`). **Only limits are recorded here**: people added, invited or removed exist as log
    lines (`platform_member_added`, `platform_member_removed`, `platform_invitation_sent`), not in a table.
* **Default models**: what organizations without a list of their own may use (docs/limits.md).

`GET|POST /platform/organizations`, `GET|POST /platform/organizations/{id}/members` (POST adds existing accounts, one result per
address), `POST /platform/accounts/lookup` (the address in the body, never the URL), `DELETE .../members/{user_id}`,
`GET .../invitations`; `PlatformAction.ORGS_READ` / `ORGS_WRITE`. Every create and removal is logged
(`platform_organization_created` with how many domains were given, `platform_member_removed`: who, which organization, never an address). For a person the
supervisor sees a name, an address and a role; chats, documents and agents stay unreadable to them.

## Inviting people

* An organization's **administrator** can invite only a person who **already has a WorkOS account** (in any organization). An
  address WorkOS does not know is refused with "No account yet. Ask the platform supervisor to invite them", and nothing is
  sent. The same rule applies when an administrator approves an owner's "add this person" request. If WorkOS cannot say
  whether an account exists, nothing is sent (fail closed).
* The **supervisor** invites anyone, to **an organization they choose**, with a role (including the organization's first
  administrator): Usage page > **Invite people** (pick an organization from the list, or enter a new customer's WorkOS
  organization id), or from an organization's own page. `POST /platform/organizations/{id}/invitations`,
  `PlatformAction.INVITES_WRITE`. It only sends: the supervisor still reads no member list, chat or document, and cannot resend or
  revoke (the organization's administrators see every pending invitation, including these, and can).
* Logged as `platform_invitation_sent` (who, which organization, role, the address's domain, never the address) and, for every
  request, `platform_decision`.
* Known trade-off: an administrator can tell whether an address already has an account, because those are invited and the rest are
  refused. That is a small cross-organization disclosure the rule itself creates.

## Not done yet (next steps)

* Done: the `usage_daily` ledger (docs/usage_ledger.md) and the Usage screen (above). Next: `tenant_limits` (hierarchy, audit log) and
  enforcement of limits and per-model allow-lists, tokens per minute, cost projection.
* The console links (MLflow, Grafana, RabbitMQ, SeaweedFS) are plain links to services bound to `127.0.0.1`. They have their
  own sign-in or none, so a customer who can reach them can see everything: keep them off the customers' network, or put them
  behind the platform role before exposing them.
* MFA and a shorter session for supervisors are WorkOS settings, not code.
