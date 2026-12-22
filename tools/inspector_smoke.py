from __future__ import annotations

import argparse
import os
import sys
import uuid
from collections.abc import Mapping
from typing import Any

import httpx
from agentmem import Memory

PAGES = ["/", "/ask", "/runs", "/log", "/erase", "/review", "/jobs", "/policy"]


class Smoke:
    def __init__(self, ui: str) -> None:
        jar = httpx.Cookies()
        self.client = httpx.Client(base_url=ui.rstrip("/") + "/api/am/v1/", timeout=30, cookies=jar)
        self.pages = httpx.Client(base_url=ui.rstrip("/"), timeout=30, cookies=jar)
        self.failures: list[str] = []

    def expect(self, label: str, got: int, wanted: int) -> None:
        print(f"{'ok ' if got == wanted else 'BAD'} {label} -> {got}")
        if got != wanted:
            self.failures.append(f"{label}: wanted {wanted}, got {got}")

    def sign_in(self, password: str) -> None:
        self.expect("signed-out page redirects", self.pages.get("/runs").status_code, 307)
        self.expect("signed-out API call", self.client.get("scopes").status_code, 401)
        self.expect("sign in", self.pages.post("/api/session", json={"password": password}).status_code, 200)
        self.client.cookies = self.pages.cookies

    def sign_out(self) -> None:
        self.expect("sign out", self.pages.delete("/api/session").status_code, 200)
        self.client.cookies = self.pages.cookies
        self.expect("API call after sign-out", self.client.get("scopes").status_code, 401)

    def call(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        expect: tuple[int, ...] = (200, 201, 202),
    ) -> Any:
        headers = {"idempotency-key": f"inspector-{uuid.uuid4()}"} if method != "GET" else {}
        response = self.client.request(method, path, json=body, params=params, headers=headers)
        passed = response.status_code in expect
        print(f"{'ok ' if passed else 'BAD'} {method} {path} -> {response.status_code}")
        if not passed:
            self.failures.append(f"{method} {path}: {response.status_code} {response.text[:300]}")
        return response.json() if response.content else None

    def page(self, path: str) -> None:
        status = self.pages.get(path).status_code
        print(f"{'ok ' if status == 200 else 'BAD'} page {path} -> {status}")
        if status != 200:
            self.failures.append(f"page {path}: {status}")


def seed(api: str, key: str, user: str, prefix: str) -> None:
    with Memory(api, key, user=user) as memory:
        with memory.run(f"{prefix}-parent") as run:
            run.remember_fact(user, "lives_in", entity=f"{prefix} Hyderabad", entity_type="city", cardinality="one")
            run.remember_fact(user, "prefers_drink", value="green tea", cardinality="many")
            with memory.run(f"{prefix}-child", parent_run_id=f"{prefix}-parent") as child:
                child.remember_fact(
                    user, "lives_in", entity=f"{prefix} Bengaluru", entity_type="city", cardinality="one"
                )
        memory.remember_fact(user, "works_at", entity=f"{prefix} Express Analytics", cardinality="one")
        memory.remember_later(f"{user} likes chess {prefix}", extract=False)


def run(api: str, key: str, ui: str, user: str, password: str) -> list[str]:
    prefix = "smoke" + uuid.uuid4().hex[:8]
    seed(api, key, user, prefix)
    smoke = Smoke(ui)
    smoke.sign_in(password)
    scope = {"user": user}
    smoke.call("GET", "scopes")
    facts = smoke.call("GET", "facts", params={**scope, "limit": 1000})
    smoke.call("GET", "facts", params={**scope, "as_of": "2020-01-01T00:00:00Z", "limit": 1000})
    smoke.call("GET", "runs", params={"limit": 200})
    children = smoke.call("GET", "runs", params={"limit": 200, "parent": f"{prefix}-parent"})
    if [child["run_id"] for child in children] != [f"{prefix}-child"]:
        smoke.failures.append(f"child runs of {prefix}-parent: {children}")
    smoke.call("GET", f"runs/{prefix}-parent/steps/1")
    operations = smoke.call("GET", "operations", params={"run_id": f"{prefix}-parent", "limit": 50})
    smoke.call("GET", "operations", params={"limit": 2, "before_seq": operations[-1]["seq"]})
    lives = next(fact for fact in facts if fact["predicate"] == "lives_in" and prefix in fact["statement"])
    drink = next(fact for fact in facts if fact["predicate"] == "prefers_drink")
    works = next(fact for fact in facts if fact["predicate"] == "works_at" and prefix in fact["statement"])
    smoke.call("GET", f"facts/{lives['id']}/provenance", params=scope)
    smoke.call("GET", f"facts/{lives['id']}/history", params=scope)
    smoke.call("GET", f"entities/{lives['subject']['id']}/timeline", params=scope)
    smoke.call(
        "POST",
        f"facts/{drink['id']}/correct",
        {"scope": scope, "correction": {"object": {"value": "masala chai"}, "source_kind": "manual"}},
    )
    smoke.call("POST", f"facts/{lives['id']}/publish", {"scope": scope, "to": "project"})
    smoke.call(
        "POST",
        f"facts/{works['id']}/retract",
        {"scope": scope, "retraction": {"reason": "smoke test", "source_kind": "manual"}},
    )
    candidates = smoke.call("GET", "entity-candidates", params=scope)
    if candidates:
        pair = candidates[0]
        merged = smoke.call(
            "POST", f"entities/{pair['entity']['id']}/merge", {"scope": scope, "into": pair["candidate"]["id"]}
        )
        smoke.call("POST", f"merges/{merged['operation_id']}/split", {})
    jobs = smoke.call("GET", "jobs", params={"limit": 200})
    smoke.call("GET", "jobs", params={"status": "succeeded", "limit": 200})
    if jobs:
        smoke.call("POST", f"jobs/{jobs[0]['id']}/retry", {}, expect=(200, 409))
        smoke.call("POST", f"jobs/{jobs[0]['id']}/cancel", {}, expect=(200, 409))
    current = smoke.call("GET", "policy")
    smoke.call("PUT", "policy", current["policy"])
    smoke.call("GET", "policy/versions")
    city = next(fact for fact in facts if fact["predicate"] == "lives_in" and prefix in fact["statement"])
    target = {"scope": scope, "target": "entity", "reason": "smoke test", "entity_id": city["object"]["entity"]["id"]}
    smoke.call("POST", "erase/preview", target)
    smoke.call("POST", "erase", target)
    for path in [
        *PAGES,
        f"/runs/{prefix}-parent?step=1",
        f"/facts/{lives['id']}",
        f"/entities/{lives['subject']['id']}",
    ]:
        smoke.page(path)
    smoke.sign_out()
    return smoke.failures


def main() -> int:
    parser = argparse.ArgumentParser(description="seed a project and call every inspector action through its proxy")
    parser.add_argument("--api", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--ui", required=True)
    parser.add_argument("--user", default="smoke-user")
    parser.add_argument("--password", default=os.environ.get("AGENTMEM_INSPECTOR_PASSWORD", ""))
    args = parser.parse_args()
    failures = run(args.api, args.key, args.ui, args.user, args.password)
    for failure in failures:
        print("FAILED", failure)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
