# Prompt registry

What the app reads at run time (prompt lab templates, the prompts the built-in agent is made of, and the agents an
organization can run) lives in the MLflow Prompt Registry, versioned, with a `production` alias saying which version
runs. This page is about getting the defaults into it, and keeping them current as releases change.

## A new environment

Nothing to do: the `app-init` container runs `python -m ai_engineer_lab.services.bootstrap all`, and the last step of it
puts the default prompts into the registry. `api` waits for `app-init` to finish, so the API is not up until they are
there.

```
Prompt registry ready: 15 registered, 0 already there, 0 promoted by this release.
```

If the step fails, `app-init` exits non-zero and the API stays down on purpose: without the defaults the prompt lab
answers 404 and the agents fail. Read the message (it names MLflow and the workspace), fix it, and run `app-init` again.
Every run is safe to repeat.

The defaults go into one workspace, `PROMPT_PLATFORM_WORKSPACE` (`default`). Each organization sees them there, and sees
its own templates and agents first, from its own workspace.

## Where the defaults come from

YAML files under `src/ai_engineer_lab/prompts/seed/`:

| Folder | What it becomes | Who changes it afterwards |
|---|---|---|
| `templates/`, and the flat files beside it | prompt lab templates (`kind=template`) | administrators (Prompts screen) |
| `agents/` | the prompts the built-in agent is made of (`kind=agent`): `agent_router`, `agent_step`, … | releases |
| `agent_definitions/` | the starter agent `general-assistant` | administrators (Agent library) |

Each file is one version, named `<name>_vN.yaml`, with `version: vN`. The registry keeps its own version numbers; the
`vN` label is what is matched, so a version already registered is never registered twice.

## Changing a default

1. Add a new file, `agent_step_v3.yaml`. Do not edit an existing version: it may be live somewhere.
2. Release as usual. On the next start bootstrap registers v3.
3. Whether v3 goes live depends on the prompt:
   - a prompt **listed in `PROMPT_SEED_PROMOTE`** is moved to v3 by that start, once (below);
   - any other prompt stays where it is, and v3 waits. Make it live in the Prompts screen, or by hand:
     `python scripts/seed_prompts.py --promote qa`.

A prompt seen for the first time always gets `production` on its newest version.

## Promoting on a release

`PROMPT_SEED_PROMOTE` is a comma-separated list. Its default is the prompts the agent code supplies variables for, so a
release that changes both moves together:

```
agent_router, agent_answer, agent_answer_plain, agent_answer_tool, agent_step, agent_supervisor_select
```

For each name on the list, bootstrap compares the newest seed version with the one it last promoted, remembered in the
prompt's `seed.promoted` tag (visible in the MLflow UI):

- newer: it moves `production` to it and updates the tag;
- the same: it leaves the alias alone.

So a version is promoted **once**. If an operator rolls `agent_step` back afterwards, the rollback stands through
restarts, and ends only when a release brings a newer version. A prompt nobody has promoted yet (an environment from
before this existed) is promoted the first time it is listed.

Templates and agents are not on the list, and should not be: they are content an administrator manages. Set
`PROMPT_SEED_PROMOTE=` (empty) to turn the whole thing off. In Compose, add it under `app-init`'s `environment`.

## Which prompt versions ran

An agent's behaviour is its own version and the stage prompts under it, and the stage prompts change with releases. So what
ran is written down where it ran (`src/ai_engineer_lab/prompts/provenance.py`), as tags named `prompt.<name>`:

| Where | Tags | Use |
|---|---|---|
| each `/chat/agent` trace | `prompt.agent_step = v2`, `prompt.agent_supervisor_select = v1`, … (next to `agent`, `agent_version`) | filter traces by the stage prompt version to see what a release changed |
| each judge run | the same tags, `v1,v2` when the judged chats span a release; and the mean score and count per agent version and per stage prompt version (`mean_score.agent.<name>.v3`, `mean_score.prompt.agent_step.v2`) | tell a drop caused by an agent version from one caused by a stage prompt |
| an evaluation run, when the caller passes `provenance=evaluation_provenance(...)` | the live stage prompt versions, plus `eval.prompt`, `eval.agent`, `eval.model` | know what a score was measured under |

`stale_prompts(recorded, current)` compares a recorded set with the versions live now and says which have moved, so a score
measured under `agent_step` v1 can be shown as out of date once v2 is live. Traces from before this was added carry no tags
and are simply left out of the per-version scores.

## By hand

```bash
python scripts/seed_prompts.py --dry-run               # what would change
python scripts/seed_prompts.py                         # the same as the bootstrap step
python scripts/seed_prompts.py --promote agent_step    # make the newest seed version live now
```

## Without MLflow

`PROMPT_BACKEND=seed` reads the YAML directly. Tests and CI use it so that they never touch a live MLflow; do not use it
for a running stack, which would then ignore every version and alias.

## Related

Managing what is in the registry once it is seeded: the **Prompts** screen (`/app/prompts`, API `/prompts`) for
templates, and the **Agent library** (`/app/agents/library`, API `/agents`) for agents. Both write only to the
organization's own workspace; the platform's defaults change only through this page.

## Live prompt and model drift evaluation

The existing GitHub CI quality gate tests scoring code, guardrails and retrieval on fixed regression cases. The
separate **Live Prompt and Model Evaluation** workflow calls the configured live MLflow gateway and reads the selected
MLflow Evaluation Dataset at the beginning of each run. It evaluates the registered text template, including any
context supplied by the dataset. The agent evaluation feature covers the full supervisor graph.

### Prepare a reviewed dataset

Edit `data/processed/qa_dataset_v3.jsonl` to change the questions and expected answers in the file-managed QA dataset.
Keep each existing case's `id` stable when changing its question, answer or metadata. Give new cases unique IDs.
On a machine that can reach MLflow, with the tracking URI and workspace configured, sync the file:

```bash
MLFLOW_WORKSPACE=default uv run python scripts/sync_eval_dataset.py qa --version v3
```

This creates or updates `qa-v3` in the selected workspace. The sync replaces obsolete file cases, updates changed answers,
and preserves independently added MLflow cases. An empty file performs no record changes. A sync interrupted between
upserting and retiring records can be run again to finish reconciliation.

For automatic sync on deployment, set the following once in the deployment environment (the `PRODUCTION_ENV`
secret when using GitHub Actions). Select the actual workspace and dataset you intend to manage from the file:

```dotenv
QA_DATASET_SYNC_TARGETS='[{"workspace":"default","dataset_version":"v3","dataset_name":"qa-v3"}]'
```

Use the tenant's exact MLflow workspace name for a tenant-specific dataset, and add separate objects for additional
targets. The default is an empty list. The `app-init` job runs the sync after prompt seeding, including when a deployment
is rolled back to an older image with older QA files. Subsequent changes to the committed JSONL take effect on successful
deployment. File-managed cases use the reference in the packaged file, so edit those in Git. Add independent reviewed
production cases in MLflow as user questions evolve.

Each scored
record needs `inputs.question` and `expectations.expected_answer` (or `expected_response`). Additional template inputs
can be supplied directly or inside `inputs.variables`, such as `context` or `audience`. Records explicitly marked
`expectations.needs_review=true` stay out of the scored corpus. Keep the reviewed dataset separate from the
`production-regression-queue`. Review and redact production examples before copying them into it.

### Run the live evaluation

Set `MLFLOW_TRACKING_URI`, `LLM_BASE_URL`, `LLM_MODEL` and `PROMPT_DRIFT_JUDGE_MODEL` in your execution environment.
Use a stable, preferably independent judge endpoint. The production and candidate models can be different endpoints.

```bash
# Observe the currently promoted prompt on the production model.
uv run python scripts/prompt_drift.py --workspace default --prompt qa --dataset qa-v3

# Compare candidate registry version 4 with the current production version.
uv run python scripts/prompt_drift.py --workspace default --prompt qa --dataset qa-v3 --version 4

# Compare a proposed model with the production model on the live prompt.
uv run python scripts/prompt_drift.py --workspace default --prompt qa --dataset qa-v3 --model new-endpoint
```

Use numeric MLflow registry versions, which may differ from template display labels. The evaluator resolves the
production alias and candidate once, uses the same reviewed dataset snapshot for both, and asks a separate LLM judge
to grade each answer from 0 to 5 against the reference. A production observation compares the scores for identical
cases with the previous completed production observation. The report also records added and removed cases and evaluates
all current cases against absolute floors. A first observation establishes a baseline. A changed dataset with too few
overlapping cases or a changed resolved judge model makes the historical comparison inconclusive. Provider failures and
malformed judge responses fail the evaluation instead of producing a misleading score.

The full report lives in MLflow under the workspace's `experiment-prompt-drift`, including the prompt versions and
text hashes, dataset ID and case digest, model endpoints, provider-reported model names and fingerprints, judge,
Git revision, scores, usage where available, and per-case answers. The GitHub artifact and console contain only the
aggregate summary and provenance. The CLI returns 0 for a passing comparison or initial baseline, 1 for regression or
inconclusive comparison, and 2 for an incomplete evaluation.

### Configure GitHub Actions

The workflow runs on the existing self-hosted production runner, whose host can reach the loopback-only MLflow server.
Set these repository variables in **Settings → Secrets and variables → Actions → Variables**.

| Variable | Example / purpose |
|---|---|
| `PROMPT_DRIFT_TRACKING_URI` | `http://127.0.0.1:5000` |
| `PROMPT_DRIFT_LLM_BASE_URL` | `http://127.0.0.1:5000/gateway/mlflow/v1` |
| `PROMPT_DRIFT_PRODUCTION_MODEL` | The exact deployed `LLM_MODEL` gateway endpoint |
| `PROMPT_DRIFT_JUDGE_MODEL` | The judge's gateway endpoint |
| `PROMPT_DRIFT_WORKSPACE` | `default` (default value) |
| `PROMPT_DRIFT_GATEWAY_WORKSPACE` | `default` (default value) |
| `PROMPT_DRIFT_PROMPT` | `qa` (default value) |
| `PROMPT_DRIFT_DATASET` | `qa-v3` (default value) |
| `PROMPT_DRIFT_ENABLED` | `true` enables the daily schedule at 03:30 UTC |

If authentication is needed, configure the Actions secrets `MLFLOW_TRACKING_TOKEN` or
`MLFLOW_TRACKING_USERNAME`/`MLFLOW_TRACKING_PASSWORD`, and `PROMPT_DRIFT_LLM_API_KEY`.
Run the workflow manually from main before enabling the schedule. The manual inputs allow selecting a workspace,
prompt, dataset, candidate version and candidate model. For multiple scheduled prompts, set `PROMPT_DRIFT_TARGETS`
to a JSON array, for example:

```json
[
  {"workspace":"default","prompt":"qa","dataset":"qa-v3"},
  {"workspace":"org-example","prompt":"summary","dataset":"summary-reviewed","trace_experiment":"experiment-chat"}
]
```

The optional `trace_experiment` refreshes that workspace's production failure review queue with up to 20 recent traces
after a scheduled evaluation. The review queue provides candidates for addressing shifts in user questions. Approve
reference answers and add the reviewed cases to the scored dataset in MLflow. The workflow is independent of deployment.
A production observation uses up to two model calls per reviewed case, a paired candidate evaluation up to four, plus
any optional trace review calls. The maximum reviewed dataset size defaults to 100 distinct cases.

### Require evaluation before prompt promotion

After validating a candidate run, set the following in the application environment (including the deployment's
`PRODUCTION_ENV` when deployed by GitHub Actions) and recreate the API containers:

```dotenv
PROMPT_PROMOTION_DATASETS='{"qa":"qa-v3"}'
PROMPT_DRIFT_JUDGE_MODEL=your-judge-endpoint
PROMPT_DRIFT_MIN_SCORE=0.6
PROMPT_DRIFT_MAX_DROP=0.05
PROMPT_DRIFT_MIN_CASES=5
PROMPT_DRIFT_MAX_CASES=100
```

Use the same model, judge, and threshold values in the live job. The map enables the gate by prompt name, with the
dataset looked up in that prompt's own MLflow workspace. Every mapped template's subsequent promotion (including
manual rollback) needs a completed passing candidate evaluation against its current production version using the
current reviewed dataset, default model and judge. New templates retain their first-version creation behavior.
Unmapped templates keep their existing promotion behavior. Candidate mean score and pass rate must both meet the
floor, with neither dropping by more than the configured tolerance on the paired cases. Both versions must be evaluated
on all reviewed cases. A changed prompt, alias, dataset digest, model endpoint, judge endpoint or threshold policy
requires a new evaluation. A first baseline observation cannot authorize a candidate promotion.

The API's promotion endpoint and seed-template promotion command check this policy. Direct registry alias writes by
MLflow operators require the same operational controls as other privileged registry changes. A gateway endpoint's
underlying provider can also change while keeping its endpoint name. Scheduled comparisons record the actual returned
model and detect performance changes over time. Use versioned endpoint names for candidate promotion decisions that
must distinguish provider revisions.
