import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

out = Path(os.environ.get("TRACER_SHOTS", "review-shots"))
out.mkdir(exist_ok=True)
base = "http://127.0.0.1:8080"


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

        def start(name: str) -> None:
            p.get_by_label("Main").get_by_role("link", name="Incidents", exact=True).click()
            click("Browse bundles")
            p.get_by_label("Search", exact=True).fill(name)
            p.locator(".bundle").filter(has=p.get_by_text(name, exact=True)).get_by_role("button").click()
            p.get_by_text("Root cause", exact=True).wait_for(timeout=900000)

        def decision(which: str, note: str = "") -> None:
            click(which)
            if note:
                p.locator("textarea").fill(note)
            with p.expect_response(lambda r: r.url.endswith("/review")) as saved:
                click("Confirm decision")
            assert saved.value.ok, saved.value.text()

        p.goto(base)
        p.get_by_label("Username").fill(os.environ["TRACER_TEST_USER"])
        p.get_by_label("Password").fill(os.environ["TRACER_TEST_PASSWORD"])
        click("Sign in")
        p.get_by_role("heading", name="Incident queue").wait_for()
        shot("inbox")
        if p.locator("button.queue").count() != 1:
            raise RuntimeError("This check requires a fresh test database with only the golden fixture.")
        p.locator("button.queue").first.click()
        p.get_by_text("Root cause", exact=True).wait_for()
        shot("review")
        p.reload()
        p.get_by_text("Root cause", exact=True).wait_for()
        api = base + "/api/v1/incidents/" + p.url.split("/")[-1] + "/packages/1"
        pack = p.request.get(api).json()
        if (
            pack["observation"]["locations"]["alerting_asset"] != "zephyr-sales-dashboard"
            or not any(
                r["values"].get("source_event_id") == "evt-golden-2" for r in pack["evidence"]["records"]
            )
            or pack["review"]["decision_state"] != "awaiting_review"
        ):
            raise RuntimeError(
                "Expected the unreviewed synthetic golden bundle. Stopping before any decisions."
            )
        assert pack["recommendation"]["description"] in p.locator("body").inner_text()
        report = p.request.get(api + "/report.html")
        assert report.ok and pack["recommendation"]["rollback"] in report.text()
        assert p.request.get(base + pack["run_declaration"]["trace_reference"]).ok
        assert p.request.get(api + "/report.md").ok
        assert p.request.get(base + "/api/v1/runs/" + pack["identity"]["run_id"] + "/usage").ok
        (out / "package.json").write_text(json.dumps(pack, indent=2))
        (out / "report.html").write_text(report.text())
        print("Verified queue, refresh, recommendation, exports, trace, usage", flush=True)
        click("Evidence D1")
        click("Close evidence")
        for tab in ("Proposal", "Timeline", "Impact", "Hypotheses", "Run", "Evidence"):
            click(tab)
        p.locator(".record").first.click()
        shot("evidence")
        click("Close evidence")
        click("Findings")
        p.set_viewport_size({"width": 390, "height": 844})
        p.evaluate("window.scrollTo(0, 0)")
        shot("mobile")
        p.set_viewport_size({"width": 1366, "height": 768})
        decision("Approve recommendation")
        p.locator(".saved").wait_for()
        assert p.request.get(api).json()["review"]["decision_state"] == "approved"
        print("Verified approval", flush=True)
        start("a1_no_contract")
        assert p.get_by_text("Change withheld", exact=False).count()
        decision("Reject", "Confirm field semantics first")
        p.locator(".saved").wait_for()
        print("Verified rejection and withheld advice", flush=True)
        start("coincident")
        decision("Request more investigation", "Compare the schema and contract revisions")
        p.get_by_text("Latest · r2", exact=True).wait_for(state="attached", timeout=900000)
        p.get_by_label("Package revision").select_option("1")
        p.locator(".saved").wait_for()
        p.get_by_label("Package revision").select_option("")
        p.get_by_text("Root cause", exact=True).wait_for()
        shot("followup")
        decision("Approve recommendation")
        p.locator(".saved").wait_for()
        p.get_by_label("Main").get_by_role("link", name="Incidents", exact=True).click()
        p.locator("button.queue").first.wait_for()
        shot("queue")
        assert not errors, errors
        print("Verified linked follow-up, revision history, reapproval, no JS errors", flush=True)
        b.close()


if __name__ == "__main__":
    main()
