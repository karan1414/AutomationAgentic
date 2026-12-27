import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from packages.core import Evidence, Failure, Scenario, Snapshot
from packages.generation import Agent, parse_cases, starter
from packages.generation.browser import inspect_case
from packages.hermes import Hermes


class Scripted(Hermes):
    def __init__(self, replies):
        super().__init__({"password": "dummy-PW"})
        self.replies = iter(replies)
        self.prompts = []

    def _run(self, prompt):
        self.prompts.append(prompt)
        return json.dumps(next(self.replies))


def test_parse_outlines_and_background():
    scenario = Scenario(
        "feature",
        """Feature: Search
  Background:
    Given I am signed in
  Scenario Outline: Query search
    When I search for <query>
    Then I find <query>
    Examples:
      | query |
      | apple |
      | orange |
""",
    )
    a, b = parse_cases(scenario, Scripted([]))
    assert a["steps"] == ["I am signed in", "I search for apple"]
    assert b["outcomes"] == ["I find orange"]


@pytest.mark.parametrize(
    "value",
    ["", "not Gherkin", "Feature: Empty", "Feature: No result\n  Scenario: Test\n    Given a user"],
)
def test_reject_missing_expectations(value):
    with pytest.raises(Failure) as exc:
        parse_cases(Scenario("feature", value), Scripted([]))
    assert exc.value.code == "needs_input"


def test_manual_cannot_invent_expected_outcome():
    model = Scripted([{"steps": ["Visit store"], "outcomes": ["shows login"]}])
    with pytest.raises(Failure):
        parse_cases(Scenario("test_case", "Visit store"), model)


@pytest.mark.parametrize("brownfield", [False, True])
def test_generate_and_repair(tmp_path, brownfield):
    if brownfield:
        (tmp_path / "package.json").write_text("{}")
    spec = "tests/dashboard.spec.ts"
    reply = {
        "files": {spec: "test('login', async()=>{expect(heading).toBe('Dashboard')})"},
        "reused": ["LoginPage.signIn"] if brownfield else [],
        "tests": [spec],
        "mapping": {"Display Dashboard": "login"},
    }
    model = Scripted([reply, reply])
    agent = Agent({}, {}, model=model)
    args = (
        Snapshot(tmp_path, "c" * 40),
        "Use signIn",
        Scenario("test_case", "Display Dashboard"),
        "LoginPage.signIn()",
        Evidence(["sign in"], ["heading"], ["Display Dashboard"]),
    )
    patch = agent.generate(*args, None, "")
    assert set(patch.files) == ({spec} if brownfield else {spec, *starter()})
    agent.generate(*args, patch, "wrong import")
    assert all("Display Dashboard" in prompt for prompt in model.prompts)
    assert "wrong import" in model.prompts[-1]


@pytest.mark.parametrize("danger", ["../outside.ts", "tests/temp.spec.ts"])
def test_reject_transient_or_unsafe_patch(tmp_path, danger):
    reply = {
        "files": {danger: "[ref=e3]"},
        "reused": [],
        "tests": [danger],
        "mapping": {"Dashboard": "login"},
    }
    agent = Agent({}, {}, model=Scripted([reply]))
    with pytest.raises(Failure) as exc:
        agent.generate(
            Snapshot(tmp_path, "c" * 40),
            "",
            Scenario("feature", ""),
            "",
            Evidence([], [], ["Dashboard"]),
            None,
            "",
        )
    assert exc.value.code == "unsafe_change"


class LoginSite(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"""
        <label>Account<input type="text"></label>
        <label>Password<input type="password"></label>
        <button onclick="document.body.innerHTML='<h1>Dashboard</h1>'">Sign in</button>
        <button>Duplicate</button><button>Duplicate</button>""")


@pytest.mark.skipif(os.getenv("CHECK_MCP") != "1", reason="requires installed local MCP and Chrome")
@pytest.mark.parametrize("ambiguous", [True, False])
def test_real_mcp(monkeypatch, ambiguous):
    monkeypatch.delenv("PLAYWRIGHT_PROXY", raising=False)
    with HTTPServer(("127.0.0.1", 0), LoginSite) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        replies = [
            {"operation": "fill", "strategy": "label", "name": "Account", "value": "$username"},
            {"operation": "fill", "strategy": "label", "name": "Password", "value": "$password"},
            {"operation": "click", "role": "button", "name": "Sign in"},
            {"operation": "verify", "role": "heading", "name": "Dashboard"},
            {"operation": "done"},
        ]
        model = Scripted(
            [{"operation": "click", "role": "button", "name": "Duplicate"}]
            if ambiguous
            else replies
        )
        coro = inspect_case(
            model,
            url,
            {"username": "user", "password": "dummy-PW"},
            {"steps": ["login"], "outcomes": ["Dashboard"]},
            "",
        )
        try:
            if ambiguous:
                with pytest.raises(Failure) as error:
                    asyncio.run(coro)
                assert error.value.code == "locator_unverified"
            else:
                history = asyncio.run(coro)
                assert len(history) == 4 and "Dashboard" in history[-1]
                assert not any("dummy-PW" in item for item in model.prompts + history)
        finally:
            server.shutdown()
            thread.join()


def test_empty_snapshot_waits_for_render_before_planning(monkeypatch):
    from packages.generation import browser

    url = "https://example.org/login"
    trees = iter(["\n", '- heading "Login"'])

    async def call(session, tool, **arguments):
        if tool == "browser_navigate":
            return ""
        assert tool == "browser_snapshot"
        return f"- Page URL: {url}\n```yaml\n{next(trees)}\n```"

    monkeypatch.setattr(browser, "call", call)
    model = Scripted([{"operation": "blocked", "reason": "No account"}])
    with pytest.raises(Failure, match="No account"):
        asyncio.run(browser.explore(None, model, url, {}, {}, ""))
    assert len(model.prompts) == 1
    payload = json.loads(model.prompts[0].split("\nInput: ")[1])
    assert payload["tree"].strip() == '- heading "Login"'


def test_hosted_text_preserves_every_explicit_outcome_without_a_model():
    filename = "login.txt"
    scenario = Scenario("test_case", "Sign in.\n\nExpected: The Dashboard heading is visible.\nExpected: I see Welcome.", filename)
    cases = parse_cases(scenario, Scripted([]))
    assert cases[0]["steps"] == ["Sign in."]
    assert cases[0]["outcomes"] == ["The Dashboard heading is visible.", "I see Welcome."]
    with pytest.raises(Failure, match="Expected:"):
        parse_cases(Scenario("test_case", "Sign in and check.", filename), Scripted([]))
