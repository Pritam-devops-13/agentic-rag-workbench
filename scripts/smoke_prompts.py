"""Live smoke test of the prompt template API: create, version, preview, promote, roll back, refusals, delete.

Needs a running API and an administrator's access token (read from the environment, never printed):

    export TOKEN=<access token>
    python scripts/smoke_prompts.py                      # API at http://localhost:8001
    BASE=http://localhost:8000 python scripts/smoke_prompts.py

It creates the template ``smoke_template`` in your organization, works with it, and deletes it at the end (set KEEP=1 to
leave it). Each step prints PASS, FAIL or INFO; paste the whole output back.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://localhost:8001").rstrip("/")
TOKEN = os.environ.get("TOKEN", "")
NAME = "smoke_template"
PROMPTS_PATH = "/prompts"
FAILED: list[str] = []


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict | list]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {TOKEN}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            status, text = response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        status, text = exc.code, exc.read().decode()
    try:
        return status, json.loads(text)
    except json.JSONDecodeError:
        return status, {"detail": text}


def report(step: str, ok: bool, detail: str = "") -> None:
    if not ok:
        FAILED.append(step)
    print(f"[{'PASS' if ok else 'FAIL'}] {step}" + (f": {detail}" if detail else ""), flush=True)


def info(step: str, detail: str) -> None:
    print(f"[INFO] {step}: {detail}", flush=True)


def states(detail: dict) -> str:
    return ", ".join(f"{v['label']}{'*' if v['production'] else ''}{'(staging)' if v['staging'] else ''}" for v in detail.get("versions", []))


def _create_and_fetch_prompt(first: str) -> dict | None:
    status, created = call(
        "POST", PROMPTS_PATH, {"name": NAME, "description": "Smoke test", "template": first}
    )
    if status == 409:
        info("3. create", f"{NAME} already exists from an earlier run; continuing")
    else:
        report(
            "3. create (goes live as version 1)",
            status == 201 and created.get("version") == 1 and created.get("variables") == ["style", "text"],
            f"{status}, {created if status != 201 else {'version': created['version'], 'variables': created['variables']}}",
        )

    status, shown = call("GET", f"{PROMPTS_PATH}/{NAME}")
    report(
        "4. show",
        status == 200 and bool(shown.get("editable")),
        f"{status}, source={shown.get('source')}, versions: {states(shown)}" if status == 200 else f"{status}, {shown}",
    )
    if status != 200:
        print("\nStopping: the template cannot be shown, so the later steps cannot run. See the API's traceback.")
        return None
    return shown


def _check_preview_and_promotion(live: int, new: int, first: str, second: str) -> None:
    status, preview = call("POST", f"{PROMPTS_PATH}/{NAME}/preview", {"variables": {"text": "Alice met Bob."}, "version": new})
    report(f"6. preview the staged version (v{new}) without a model", status == 200 and preview.get("rendered_prompt") == "Briefly summarize Alice met Bob.", f"{status}, {preview.get('rendered_prompt')!r}" if status == 200 else f"{status}, {preview}")
    status, preview = call("POST", f"{PROMPTS_PATH}/{NAME}/preview", {"variables": {"text": "x"}})
    report("7. a preview without a version renders the live one and names what was left empty", status == 200 and preview.get("missing") in (["style"], []), f"{status}, missing={preview.get('missing')}" if status == 200 else f"{status}, {preview}")

    status, promoted = call("POST", f"{PROMPTS_PATH}/{NAME}/promote", {"version": new})
    report(f"8. promote v{new}", status == 200 and promoted.get("version") == new and promoted.get("template") == second, f"{status}, live=v{promoted.get('version')}" if status == 200 else f"{status}, {promoted}")
    status, back = call("POST", f"{PROMPTS_PATH}/{NAME}/promote", {"version": live})
    report(f"9. roll back to v{live}", status == 200 and back.get("version") == live and back.get("template") == first, f"{status}, live=v{back.get('version')}; versions: {states(back)}" if status == 200 else f"{status}, {back}")

    status, run = call("POST", "/prompt-lab/run", {"prompt_name": NAME, "variables": {"text": "Alice met Bob.", "style": "one sentence"}})
    info("10. run it in the prompt lab (needs the model)", f"{status}, {str(run.get('answer', run.get('detail')))[:100]!r}")


def _check_refusals() -> None:
    status, _ = call("POST", PROMPTS_PATH, {"name": "options", "template": "x"})
    report("11. a reserved name is refused", status == 422, str(status))
    status, _ = call("POST", PROMPTS_PATH, {"name": "agent_mine", "template": "x"})
    report("12. a name starting agent_ is refused", status == 422, str(status))
    status, broken = call("POST", PROMPTS_PATH, {"name": "smoke_broken", "template": "line one\n{% if %}"})
    report("13. a template that cannot be parsed is refused with its line", status == 422 and "line 2" in str(broken.get("detail")), f"{status}, {broken.get('detail')}")
    status, hostile = call("POST", PROMPTS_PATH, {"name": "smoke_hostile", "template": "{{ ''.__class__.__mro__ }}"})
    report("14. a template the sandbox refuses is never saved", status == 422, f"{status}, {hostile.get('detail')}")
    status, _ = call("GET", f"{PROMPTS_PATH}/smoke_hostile")
    report("15. ...and it does not exist afterwards", status == 404, str(status))
    status, _ = call("POST", f"{PROMPTS_PATH}/{NAME}/promote", {"version": 9999})
    report("16. promoting a missing version is a 404", status == 404, str(status))


def _check_delete() -> None:
    if os.environ.get("KEEP"):
        info("17. delete", f"skipped (KEEP is set); {NAME} stays")
        return
    status, _ = call("DELETE", f"{PROMPTS_PATH}/{NAME}")
    report("17. delete without ?confirm is refused", status == 422, str(status))
    status, gone = call("DELETE", f"{PROMPTS_PATH}/{NAME}?confirm={NAME}")
    report("18. delete the template", status == 200 and gone.get("versions_deleted", 0) >= 1, f"{status}, {gone}")
    status, _ = call("GET", f"{PROMPTS_PATH}/{NAME}")
    report("19. it is gone", status == 404, str(status))
    status, _ = call("DELETE", f"{PROMPTS_PATH}/{NAME}?confirm={NAME}")
    report("20. deleting it again is a 404", status == 404, str(status))


def main() -> int:
    if not TOKEN:
        print("Set TOKEN to an administrator's access token first.")
        return 2
    print(f"API: {BASE}\n")

    status, listed = call("GET", PROMPTS_PATH)
    report("1. list templates", status == 200 and isinstance(listed, list), f"{status}, {[t['name'] for t in listed] if isinstance(listed, list) else listed}")
    if status in (401, 403):
        print("The token was refused: use a fresh administrator token.")
        return 1

    status, options = call("GET", f"{PROMPTS_PATH}/options")
    report("2. options", status == 200 and "limits" in options, f"{status}, {options.get('limits')}")

    first = "Summarize {{ text }} in {{ style }} style."
    shown = _create_and_fetch_prompt(first)
    if shown is None:
        return 1
    live = shown["version"]

    second = "Briefly summarize {{ text }}."
    status, staged = call("POST", f"{PROMPTS_PATH}/{NAME}/versions", {"description": "Shorter", "template": second})
    report("5. add a version (stays on staging, live unchanged)", status == 201 and staged.get("version") == live, f"{status}, live still v{staged.get('version')}; versions: {states(staged)}" if status == 201 else f"{status}, {staged}")
    if status != 201:
        return 1
    new = max(v["version"] for v in staged["versions"])

    _check_preview_and_promotion(live, new, first, second)
    _check_refusals()
    _check_delete()

    print(f"\n{len(FAILED)} failed" + (f": {', '.join(FAILED)}" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
