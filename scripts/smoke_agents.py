"""Live smoke test of the agents API: create, version, promote, roll back, run, and the refusals.

Needs a running API and an administrator's access token (it is read from the environment and never printed):

    export TOKEN=<access token>
    python scripts/smoke_agents.py                      # API at http://localhost:8001
    BASE=http://localhost:8000 python scripts/smoke_agents.py

It creates the agent ``smoke-front`` in your organization, works with it, and deletes it at the end (set KEEP=1 to
leave it). Safe to repeat. Each step prints PASS, FAIL or INFO; paste the whole output back.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://localhost:8001").rstrip("/")
TOKEN = os.environ.get("TOKEN", "")
AGENT = "smoke-front"
AGENTS_PATH = "/agents"
CHAT_AGENT_PATH = "/chat/agent"
FAILED: list[str] = []


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict | list | str]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {TOKEN}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=240) as response:
            status, text = response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        status, text = exc.code, exc.read().decode()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return status, {"detail": text}  # a plain-text error body, as the server's 500 is
    return status, parsed


def report(step: str, ok: bool, detail: str = "") -> None:
    if not ok:
        FAILED.append(step)
    print(f"[{'PASS' if ok else 'FAIL'}] {step}" + (f": {detail}" if detail else ""), flush=True)


def info(step: str, detail: str) -> None:
    print(f"[INFO] {step}: {detail}", flush=True)


def versions_of(detail: dict) -> str:
    return ", ".join(
        f"v{v['version']}{'*' if v['production'] else ''}{'(staging)' if v['staging'] else ''}"
        for v in detail.get("versions", [])
    )


def _check_staged_and_prod(live: int, new_version: int) -> None:
    question = {"question": "What is 12 * 12?", "agent": AGENT}
    status, tried = call("POST", CHAT_AGENT_PATH, {**question, "agent_version": "staging"})
    report(
        f"4b. run the staged version (v{new_version}) before promoting it",
        status == 200 and tried.get("agent_versions") == {AGENT: new_version},
        f"{status}, agent_versions={tried.get('agent_versions')}" if status == 200 else f"{status}, {tried}",
    )
    status, prod = call("POST", CHAT_AGENT_PATH, question)
    report(
        f"4c. a plain run still uses production (v{live})",
        status == 200 and prod.get("agent_versions", {}).get(AGENT) == live,
        f"{status}, agent_versions={prod.get('agent_versions')}" if status == 200 else f"{status}, {prod}",
    )
    status, _ = call("POST", CHAT_AGENT_PATH, {**question, "agent_version": "999"})
    report("4d. a version that does not exist is a 404", status == 404, str(status))
    status, _ = call("POST", CHAT_AGENT_PATH, {"question": "hi", "agent": "auto", "agent_version": "staging"})
    report("4e. agent_version needs a named agent", status == 422, str(status))


def _check_promote_and_rollback(live: int, new_version: int) -> None:
    status, promoted = call("POST", f"{AGENTS_PATH}/{AGENT}/promote", {"version": new_version})
    report(
        f"5. promote v{new_version}",
        status == 200 and promoted.get("version") == new_version and bool(promoted.get("model_id")),
        f"{status}, production=v{promoted.get('version')}, model_id={promoted.get('model_id')}"
        if status == 200
        else f"{status}, {promoted}",
    )

    status, back = call("POST", f"{AGENTS_PATH}/{AGENT}/promote", {"version": live})
    report(
        f"6. roll back to v{live}",
        status == 200 and back.get("version") == live,
        f"{status}, production=v{back.get('version')}; versions: {versions_of(back)}" if status == 200 else f"{status}, {back}",
    )


def _check_agent_runs(draft: dict) -> None:
    status, ran = call("POST", CHAT_AGENT_PATH, {"question": "What is 12 * 12?", "agent": AGENT})
    if status == 200:
        info("7. run the agent", f"agent_chain={ran['agent_chain']} answer={ran['final_answer']!r} tokens={ran['total_tokens']}")
        for line in ran["trace"]:
            info("   trace", line)
        report("7. run returns a chain", bool(ran["agent_chain"]))
    else:
        report("7. run the agent", False, f"{status} {ran}")

    status, auto = call("POST", CHAT_AGENT_PATH, {"question": "What is the date today?", "agent": "auto"})
    if status == 200:
        info("8. auto (supervisor chooses)", f"agent_chain={auto['agent_chain']} answer={auto['final_answer']!r}")
        report("8. auto returns a chain", bool(auto["agent_chain"]))
    else:
        report("8. auto", False, f"{status} {auto}")

    status, _ = call("POST", AGENTS_PATH, {"name": "agent", **draft})
    report("9. reserved name is refused", status == 422, str(status))
    status, _ = call("POST", CHAT_AGENT_PATH, {"question": "hi", "agent": "no-such-agent"})
    report("10. unknown agent is a 404", status == 404, str(status))
    status, _ = call("POST", f"{AGENTS_PATH}/{AGENT}/promote", {"version": 9999})
    report("11. promoting a missing version is a 404", status == 404, str(status))


def _check_delete() -> None:
    if os.environ.get("KEEP"):
        info("12. delete", f"skipped (KEEP is set); {AGENT} stays")
        return
    status, _ = call("DELETE", f"{AGENTS_PATH}/{AGENT}")
    report("12. delete without ?confirm is refused", status == 422, str(status))
    status, gone = call("DELETE", f"{AGENTS_PATH}/{AGENT}?confirm={AGENT}")
    report(
        "13. delete the agent",
        status == 200 and gone.get("versions_deleted", 0) >= 1,
        f"{status}, {gone}",
    )
    status, _ = call("GET", f"{AGENTS_PATH}/{AGENT}")
    report("14. it is gone", status == 404, str(status))
    status, _ = call("DELETE", f"{AGENTS_PATH}/{AGENT}?confirm={AGENT}")
    report("15. deleting it again is a 404", status == 404, str(status))


def _create_and_fetch_agent(draft: dict) -> dict | None:
    status, created = call("POST", AGENTS_PATH, {"name": AGENT, **draft})
    if status == 409:
        info("2. create", f"{AGENT} already exists from an earlier run; continuing")
    else:
        report(
            "2. create (goes live as version 1)",
            status == 201 and created.get("version") == 1 and bool(created.get("model_id")),
            f"{status}, {created if status != 201 else {'version': created['version'], 'model_id': created['model_id']}}",
        )

    status, shown = call("GET", f"{AGENTS_PATH}/{AGENT}")
    report(
        "3. show",
        status == 200 and bool(shown.get("editable")),
        f"{status}, source={shown.get('source')}, versions: {versions_of(shown)}"
        if status == 200
        else f"{status}, {shown}",
    )
    if status != 200:
        print("\nStopping: the agent cannot be shown, so the later steps cannot run. See the API's traceback.")
        return None
    return shown


def main() -> int:
    if not TOKEN:
        print("Set TOKEN to an administrator's access token first.")
        return 2
    print(f"API: {BASE}\n")

    status, listed = call("GET", AGENTS_PATH)
    report(
        "1. list agents",
        status == 200 and isinstance(listed, list),
        f"{status}, {[a['name'] for a in listed] if isinstance(listed, list) else listed}",
    )
    if status in (401, 403):
        print("The token was refused: use a fresh administrator token.")
        return 1

    draft = {
        "description": "Smoke-test front desk that hands questions to general-assistant",
        "instructions": "You are the front desk. Hand any factual or arithmetic question to general-assistant.",
        "handoff_mode": "model",
        "handoffs": ["general-assistant"],
    }
    shown = _create_and_fetch_agent(draft)
    if shown is None:
        return 1
    live = shown["version"]

    status, staged = call("POST", f"{AGENTS_PATH}/{AGENT}/versions", {**draft, "instructions": draft["instructions"] + " Be brief."})
    report(
        "4. add a version (stays on staging, production unchanged)",
        status == 201 and staged.get("version") == live,
        f"{status}, production still v{staged.get('version')}; versions: {versions_of(staged) if status == 201 else staged}",
    )
    if status != 201:
        print("\nStopping: no new version, so there is nothing to promote.")
        return 1
    new_version = max(v["version"] for v in staged["versions"])

    _check_staged_and_prod(live, new_version)
    _check_promote_and_rollback(live, new_version)
    _check_agent_runs(draft)
    _check_delete()

    print(f"\n{len(FAILED)} failed" + (f": {', '.join(FAILED)}" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
