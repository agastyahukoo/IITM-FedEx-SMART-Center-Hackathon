import json
import os
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

out = Path(os.environ.get("TRACER_SHOTS", "review-shots"))
out.mkdir(exist_ok=True)
base = os.environ.get("TRACER_URL", "http://127.0.0.1:8080").rstrip("/")


GROUP = {
    "Code": "Change",
    "Risks & checks": "Change",
    "Records": "Investigation",
    "Timeline": "Investigation",
    "Explanations": "Investigation",
    "Impact": "Investigation",
}


def main() -> None:
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        p = b.new_page(viewport={"width": 1366, "height": 768})
        p.set_default_timeout(60000)
        errors = []
        p.on("pageerror", lambda e: errors.append(str(e)))

        def shot(name: str) -> None:
            p.screenshot(path=out / f"{name}.png")
            assert p.evaluate("document.documentElement.scrollWidth<=window.innerWidth"), name

        def click(name: str) -> None:
            p.get_by_role("button", name=name, exact=True).first.click()

        def section(name: str) -> None:
            group = GROUP.get(name)
            if group:
                p.get_by_label("Investigation sections").get_by_role("link", name=group, exact=True).click()
            place = f"{group} views" if group else "Investigation sections"
            p.get_by_label(place).get_by_role("link", name=name, exact=True).click()

        def opened() -> str:
            return f"{base}/api/v1/incidents/{p.url.split('/')[-1]}/packages/1"

        def start(name: str) -> None:
            p.get_by_label("Main").get_by_role("link", name="Recorded cases", exact=True).click()
            p.get_by_label("Search cases").fill(name)
            words = name.replace("_", " ")
            click(f"Investigate {words[0].upper()}{words[1:]}")
            p.get_by_role("region", name="Summary of the incident").wait_for(timeout=900000)

        def decision(which: str, note: str = "") -> dict[str, Any]:
            click(which)
            if note:
                p.locator("textarea").fill(note)
            with p.expect_response(lambda r: r.url.endswith("/review")) as saved:
                click("Confirm decision")
            assert saved.value.ok, saved.value.text()
            return dict(saved.value.request.post_data_json)

        p.goto(base)
        welcome = p.get_by_role("button", name="Get started")
        welcome.or_(p.get_by_label("Username")).first.wait_for()
        if welcome.is_visible():
            welcome.click()
        p.get_by_label("Username").fill(os.environ["TRACER_TEST_USER"])
        p.get_by_label("Password").fill(os.environ["TRACER_TEST_PASSWORD"])
        click("Sign in")
        p.get_by_role("heading", name="Incidents", exact=True).wait_for()
        shot("inbox")
        start("golden_documented")
        shot("review")
        p.reload()
        summary = p.get_by_role("region", name="Summary of the incident")
        summary.wait_for()
        api = opened()
        pack = p.request.get(api).json()
        alerts = {r["values"].get("source_event_id") for r in pack["evidence"]["records"]}
        if "evt-golden_documented-1" not in alerts or pack["review"]["decision_state"] != "awaiting_review":
            raise RuntimeError("Expected the unreviewed synthetic bundle. Stopping before any decisions.")
        assert pack["recommendation"]["description"] in p.locator("body").inner_text()
        report = p.request.get(api + "/report.html")
        assert report.ok and pack["recommendation"]["rollback"] in report.text()
        assert p.request.get(base + pack["run_declaration"]["trace_reference"]).ok
        assert p.request.get(api + "/report.md").ok
        assert p.request.get(base + "/api/v1/runs/" + pack["identity"]["run_id"] + "/usage").ok
        (out / "package.json").write_text(json.dumps(pack, indent=2))
        (out / "report.html").write_text(report.text())
        print("Verified queue, refresh, recommendation, exports, trace, usage", flush=True)
        p.locator(".summary .why .refs .count").click()
        p.locator(".summary .why .refs button").first.click()
        click("Close evidence")
        section("Code")
        tried = pack["recommendation"]["rehearsal"]
        assert tried["status"] == "confirmed", tried
        with p.expect_response(lambda r: r.url.endswith("/trial")) as trial:
            click("Test on made-up rows")
        assert trial.value.ok, trial.value.text()
        p.get_by_text("Same output as before the failure").wait_for()
        assert p.request.get(api).json() == pack, "testing a draft changed the stored package"
        shot("code")
        for name in ("Risks & checks", "Timeline", "Impact", "Explanations", "AI & activity", "Records"):
            section(name)
            if name == "Risks & checks":
                p.get_by_role("region", name="Catch it next time").wait_for()
                shot("checks")
        p.locator(".records button").first.click()
        shot("evidence")
        click("Close evidence")
        section("Overview")
        p.set_viewport_size({"width": 390, "height": 844})
        p.evaluate("window.scrollTo(0, 0)")
        shot("mobile")
        p.set_viewport_size({"width": 1366, "height": 768})

        click("Challenge this fix")
        bench = p.get_by_role("dialog", name="Challenge this fix")
        for scenario in pack["challenge"]["scenarios"]:
            bench.locator("label").filter(has_text=scenario["excluded"]["label"]).first.click()
            bench.get_by_text(scenario["explanation"][:60], exact=False).wait_for()
            shot(f"challenge-{scenario['role']}")
        bench.get_by_role("button", name="Return to original").click()
        assert p.request.get(api).json() == pack, "the comparison changed the stored package"
        print("Verified the comparison and that it leaves the package alone", flush=True)

        sent = decision("Approve recommendation")
        p.locator(".recorded").wait_for()
        assert p.request.get(api).json()["review"]["outcome"] == "Recommendation approved"
        csrf = {"X-CSRF-Token": p.request.get(f"{base}/api/v1/auth/me").json()["csrf_token"]}
        again = p.request.post(f"{api}/review", data=sent, headers=csrf)
        assert again.ok and again.json()["replayed"] is True
        for changed in (
            {"reason": "a different reason"},
            {"fingerprint": "0" * 64},
            {"idempotency_key": "another-key-1"},
        ):
            assert p.request.post(f"{api}/review", data=sent | changed, headers=csrf).status == 409, changed
        print("Verified approval, its replay, and that a changed or stale request is refused", flush=True)
        start("a1_no_contract")
        assert p.get_by_text("Change withheld", exact=False).count()
        decision("Reject", "Confirm field semantics first")
        p.locator(".recorded").wait_for()
        print("Verified rejection and withheld advice", flush=True)
        start("coincident")
        decision("Request more evidence", "Compare the schema and contract revisions")
        revisions = p.get_by_label("Package revision")
        revisions.get_by_text("Revision 2 (latest)").wait_for(state="attached", timeout=900000)
        revisions.select_option("1")
        p.locator(".recorded").wait_for()
        revisions.select_option("")
        summary.wait_for()
        p.get_by_text("Nothing newer was collected", exact=False).wait_for()
        shot("followup")
        decision(p.get_by_label("Your decision").locator(".primary").inner_text())
        p.locator(".recorded").wait_for()
        p.get_by_label("Main").get_by_role("link", name="Incidents", exact=True).click()
        p.locator(".queue li").first.wait_for()
        shot("queue")
        assert not errors, errors
        print("Verified linked follow-up, revision history, reapproval, no JS errors", flush=True)
        b.close()


if __name__ == "__main__":
    main()
