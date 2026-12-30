"""Phase-0 probe: does this MLflow behave the way the registry-backed agent design assumes?

Run against the DEV MLflow only (it creates throwaway prompts named ``probe-<id>``, two workspaces' worth of
test data, one experiment and a few LoggedModels; it deletes the prompts at the end, not the experiment):

    python scripts/probe_mlflow_registry.py

Each check prints PASS, FAIL or INFO. Paste the whole output back; the design depends on checks 1, 2, 5 and 6.
"""

from __future__ import annotations

import contextlib
import math
import threading
import uuid

import mlflow
from mlflow.entities.trace_location import MlflowExperimentLocation
from mlflow.genai import load_prompt, register_prompt, search_prompts, set_prompt_alias

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.tracking.workspaces import tenant_mlflow_workspace, workspace_experiment_id

RUN = uuid.uuid4().hex[:8]
TENANT_A, TENANT_B = f"org_probea{RUN}", f"org_probeb{RUN}"  # must look like WorkOS org ids
NAME = f"probe-{RUN}"
TEMPLATE = "Hello {{ name }}.\n{% if formal %}Good day.{% endif %}\n{% for x in items %}- {{ x }}\n{% endfor %}"
created: list[tuple[str, str]] = []  # (tenant, prompt name)


def report(label: str, status: str, detail: str = "") -> None:
    print(f"[{status}] {label}" + (f": {detail}" if detail else ""), flush=True)


def check(label: str):
    def wrap(fn):
        try:
            fn()
        except Exception as exc:  # a probe reports every failure and keeps going
            report(label, "FAIL", f"{type(exc).__name__}: {exc}")
        return fn

    return wrap


def _check_workspace_scoping(settings) -> None:
    with tenant_mlflow_workspace(settings, TENANT_A):
        register_prompt(name=NAME, template="scoped {{ x }}", commit_message="probe")
        created.append((TENANT_A, NAME))
        load_prompt(f"prompts:/{NAME}/1")  # fills MLflow's in-process prompt cache for this URI
    with tenant_mlflow_workspace(settings, TENANT_B):
        # cache off: does the SERVER scope prompts by workspace?
        try:
            load_prompt(f"prompts:/{NAME}/1", cache_ttl_seconds=0)
            report(
                "1a. server scopes prompts by workspace",
                "FAIL",
                "tenant B loaded tenant A's prompt with the cache off",
            )
        except Exception as exc:
            report(
                "1a. server scopes prompts by workspace",
                "PASS",
                f"tenant B cannot load it ({type(exc).__name__})",
            )
        names_b = [p.name for p in search_prompts()]
        report(
            "1b. tenant B's search does not list A's prompt",
            "PASS" if NAME not in names_b else "FAIL",
            str(names_b),
        )
        # cache on: is MLflow's own cache keyed by workspace? (matters for any TTL cache we add)
        try:
            load_prompt(f"prompts:/{NAME}/1")
            report(
                "1c. MLflow's prompt cache is keyed by workspace",
                "FAIL",
                "tenant B was served tenant A's cached prompt",
            )
        except Exception as exc:
            report(
                "1c. MLflow's prompt cache is keyed by workspace",
                "PASS",
                f"B got {type(exc).__name__}",
            )


def _check_tags_and_jinja() -> None:
    spec = '{"tools":["calculator"],"handoffs":["billing"]}'
    v = register_prompt(
        name=f"{NAME}-tags",
        template=TEMPLATE,
        commit_message="probe",
        tags={"agent": "true", "agent.spec": spec},
        model_config={"model_name": "probe-model", "temperature": 0.2},
    )
    created.append((TENANT_A, f"{NAME}-tags"))
    loaded = load_prompt(f"prompts:/{NAME}-tags/{v.version}")
    report(
        "2. version tags round-trip",
        "PASS" if loaded.tags.get("agent.spec") == spec else "FAIL",
        str(loaded.tags),
    )
    temp = (loaded.model_config or {}).get("temperature")
    temp_ok = isinstance(temp, int | float) and not isinstance(temp, bool) and math.isclose(temp, 0.2)
    report(
        "2. model_config round-trip",
        "PASS" if temp_ok else "FAIL",
        str(loaded.model_config),
    )
    report(
        "3. Jinja control flow preserved",
        "PASS" if loaded.template == TEMPLATE else "FAIL",
        repr(loaded.template[:60]),
    )


def _check_tag_search() -> None:
    for flt in ("tag.agent = 'true'", "tags.agent = 'true'", "tag.`agent` = 'true'"):
        try:
            found = [p.name for p in search_prompts(filter_string=flt)]
        except Exception as exc:
            report(f"4. filter {flt!r}", "INFO", f"rejected ({type(exc).__name__})")
            continue
        ok = f"{NAME}-tags" in found
        report(f"4. filter {flt!r}", "PASS" if ok else "INFO", f"returned {found}")
    report(
        "4. all prompts visible to an unfiltered search",
        "INFO",
        str([p.name for p in search_prompts()][:10]),
    )


def _check_aliases() -> None:
    nm = f"{NAME}-tags"
    v2 = register_prompt(
        name=nm, template="v2 {{ x }}", commit_message="probe v2", tags={"agent": "true"}
    )
    set_prompt_alias(nm, "production", 1)
    first = load_prompt(f"prompts:/{nm}@production").version
    set_prompt_alias(nm, "production", v2.version)
    moved = load_prompt(f"prompts:/{nm}@production", cache_ttl_seconds=0).version
    report(
        "5. alias resolves and moves",
        "PASS" if (first, moved) == (1, v2.version) else "FAIL",
        f"{first} -> {moved}",
    )


def _check_active_model_isolation(settings, ids: list[str]) -> None:
    seen: dict[int, str | None] = {}
    barrier = threading.Barrier(2)

    def worker(i: int) -> None:
        try:
            # a new thread starts without the workspace context variable, so enter the tenant again
            with tenant_mlflow_workspace(settings, TENANT_A):
                mlflow.set_active_model(model_id=ids[i])
                barrier.wait()  # both have set theirs before either reads
                seen[i] = mlflow.get_active_model_id()
        except Exception as exc:
            seen[i] = f"error: {type(exc).__name__}: {exc}"
            barrier.abort()

    threads = [threading.Thread(target=worker, args=(i,)) for i in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    isolated = seen.get(0) == ids[0] and seen.get(1) == ids[1]
    report(
        "6c. set_active_model isolated per thread",
        "PASS" if isolated else "FAIL",
        f"expected {ids}, each thread read {seen}"
        + ("" if isolated else "  -> process-global: do NOT use it per request; tag traces explicitly"),
    )


def _check_trace_linking(settings, exp: str, ids: list[str]) -> None:
    # explicit per-trace linking, the fallback if 6c fails
    trace_ids: list[tuple[str, str]] = []

    def traced(i: int) -> None:
        with (
            tenant_mlflow_workspace(settings, TENANT_A),
            mlflow.start_span(
                name="probe", trace_destination=MlflowExperimentLocation(experiment_id=exp)
            ) as span,
        ):
            mlflow.update_current_trace(metadata={"mlflow.modelId": ids[i]})
            trace_ids.append((span.trace_id, ids[i]))

    threads = [threading.Thread(target=traced, args=(i,)) for i in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    mlflow.flush_trace_async_logging()
    for trace_id, want in trace_ids:
        trace = mlflow.get_trace(trace_id)
        got = trace.info.request_metadata.get("mlflow.modelId") if trace else None
        report(
            "6d. explicit trace -> model link",
            "PASS" if got == want else "FAIL",
            f"want {want}, trace has {got}",
        )


def _check_logged_models(settings) -> None:
    exp = workspace_experiment_id(f"probe-agent-versioning-{RUN}")
    models = []
    for i in (1, 2):
        m = mlflow.create_external_model(
            name=f"{NAME}-agent",
            experiment_id=exp,
            params={
                "prompt_uri": f"prompts:/{NAME}-tags/{i}",
                "model": "probe-model",
                "tools": "calculator",
            },
            tags={"git_sha": "probe", "spec_hash": f"hash{i}"},
        )
        models.append(m)
    fetched = mlflow.get_logged_model(models[0].model_id)
    report(
        "6a. create_external_model + get_logged_model",
        "PASS",
        f"{fetched.model_id} params={dict(fetched.params)}",
    )
    found = mlflow.search_logged_models(experiment_ids=[exp], output_format="list")
    report("6b. search_logged_models", "PASS" if len(found) >= 2 else "FAIL", f"{len(found)} found")

    ids = [m.model_id for m in models]
    _check_active_model_isolation(settings, ids)
    _check_trace_linking(settings, exp, ids)


def _cleanup_prompts(settings) -> None:
    for tenant, name in created:
        try:
            with tenant_mlflow_workspace(settings, tenant):
                client = mlflow.MlflowClient()
                for alias in ("production",):
                    with contextlib.suppress(Exception):
                        client.delete_prompt_alias(name, alias)
                found = client.search_prompt_versions(name)
                for version in getattr(found, "prompt_versions", found):
                    client.delete_prompt_version(name, str(version.version))
                client.delete_prompt(name)
        except Exception as exc:
            report(
                f"cleanup {name}",
                "INFO",
                f"left in place ({type(exc).__name__}); delete it by hand",
            )


def main() -> None:
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    print(f"tracking uri: {settings.mlflow_tracking_uri}  run id: {RUN}\n")

    # 1. workspace scoping of the prompt registry
    check("1. prompts are workspace-scoped")(lambda: _check_workspace_scoping(settings))

    with tenant_mlflow_workspace(settings, TENANT_A):
        # 2. tags and model_config round-trip on a version; 3. Jinja text survives
        check("2/3. version tags, model_config, Jinja text round-trip")(_check_tags_and_jinja)
        # 4. search by tag: try the filter spellings and report which one works
        check("4. search_prompts by tag")(_check_tag_search)
        # 5. aliases, and a second version so the alias can move
        check("5. aliases and version bump")(_check_aliases)
        # 6. LoggedModel snapshots and per-request linking
        check("6. LoggedModel + active-model concurrency")(lambda: _check_logged_models(settings))

    # cleanup of the throwaway prompts
    _cleanup_prompts(settings)


if __name__ == "__main__":
    main()
