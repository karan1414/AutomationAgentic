"""The planner selects typed operations. No model-authored JS, URLs or shell arguments."""

import asyncio
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from urllib.parse import urlsplit

import httpx2
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field

from packages.core import Failure
from packages.hermes import Hermes


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["click", "fill", "submit", "verify", "done", "blocked"]
    strategy: Literal["role", "label", "text", "testId", "placeholder"] = "role"
    name: str = Field(default="", max_length=300)
    role: str = Field(default="", max_length=60)
    value: str = Field(default="", max_length=500)
    reason: str = Field(default="", max_length=250)

    def selector(self):
        name = json.dumps(self.name)
        if self.strategy == "role":
            if not re.fullmatch("[a-z]+", self.role):
                raise Failure("locator_unverified", "No accessible role for a required target.")
            arg = f", {{ name: {name}, exact: true }}" if self.name else ""
            return f"getByRole({json.dumps(self.role)}{arg})"
        if not self.name:
            raise Failure("locator_unverified", "A required target has no usable label.")
        if self.strategy == "testId":
            return f"getByTestId({name})"
        return f"getBy{self.strategy.capitalize()}({name}, {{ exact: true }})"


PLAN = """Choose ONLY the next action to exercise this test on the current staging page.
Prefer exact locators already used for the same controls in existing page objects. For example,
use strategy "placeholder" for getByPlaceholder, not "label": visible text may not be an
associated label. Otherwise prefer role and accessible name. Never use a snapshot ref. Use $username / $password as value for account fields, never literal credentials.
submit means fill then Enter. Select verify on each expected result's actual target even if
the displayed result is wrong; use a unique role without name for a heading with wrong text.
Preserve original expectations; never invent selectors or try unrelated actions. Select done
only after all actions and verify steps. Select blocked with a concise reason if impossible."""


async def call(session, tool, **arguments) -> str:
    result = await asyncio.wait_for(session.call_tool(tool, arguments), timeout=35)
    if result.is_error:
        if tool == "browser_navigate":
            raise Failure(
                "mcp_unavailable", "Cannot open staging. Check the URL and network policy."
            )
        raise Failure("locator_unverified", "A target was missing, ambiguous or not actionable.")
    return "\n".join(getattr(item, "text", "") for item in result.content)


async def rendered_snapshot(session, url):
    # Client-rendered pages can briefly have an empty tree after navigation.
    for attempt in range(11):
        if attempt:
            await asyncio.sleep(0.5)
        state = await call(session, "browser_snapshot")
        match = re.search(r"^- Page URL: (.+)$", state, re.MULTILINE)
        if not match or urlsplit(match[1])[:2] != urlsplit(url)[:2]:
            raise Failure("access_denied", "Staging redirected outside the approved origin.")
        snapshot = re.search(r"```yaml\n([\s\S]*?)```", state)
        if not snapshot:
            raise Failure("locator_unverified", "No inline accessibility tree was available.")
        tree = re.sub(r"\s*\[ref=[^\]]+\]", "", snapshot[1])
        if tree.strip():
            return urlsplit(match[1]).path, tree
    raise Failure("locator_unverified", "The staging page remained empty after navigation.")


async def explore(session, model: Hermes, url, credentials, case, candidates) -> list[str]:
    await call(session, "browser_navigate", url=url)
    history = []
    verified = False
    for _ in range(24):
        path, tree = await rendered_snapshot(session, url)
        action = await asyncio.to_thread(
            model.ask,
            PLAN,
            {
                "case": case,
                "completed": history,
                "tree": tree[:16000],
                "existing": candidates[:4500],
            },
            Action,
        )
        if action.operation == "blocked":
            raise Failure("needs_input", model.clean(action.reason) or "Clarify the blocked step.")
        if action.operation == "done":
            if not verified:
                raise Failure(
                    "locator_unverified", "No result target was verified after the last action."
                )
            return history
        selector = action.selector()
        # MCP's exact selector resolution is strict: zero and multiple matches both fail.
        probe = await call(
            session,
            "browser_evaluate",
            target=selector,
            function="(el) => ({origin:el.ownerDocument.location.origin, type:el.type || '', visible:!!el.getClientRects().length})",
        )
        try:
            info = json.loads(probe.split("### Result\n", 1)[1].split("\n###", 1)[0])
            if not info["visible"] or urlsplit(info["origin"])[:2] != urlsplit(url)[:2]:
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            raise Failure(
                "locator_unverified", "The required target was hidden or outside staging."
            ) from None
        verified = action.operation == "verify"
        if action.operation in ("fill", "submit"):
            key = {"$username": "username", "$password": "password"}.get(action.value)
            if (info["type"] == "password") != (key == "password"):
                raise Failure(
                    "access_denied", "Password fields require a staging password reference."
                )
            if key and not credentials.get(key):
                raise Failure("needs_input", "Add the required staging account to this project.")
            value = credentials[key] if key else action.value
            await call(
                session,
                "browser_type",
                target=selector,
                text=value,
                submit=action.operation == "submit",
            )
        elif action.operation == "click":
            await call(session, "browser_click", target=selector)
        history.append(model.clean(f"{path}: {action.operation} {selector} {action.value}".strip()))
    raise Failure("timeout", "Inspection reached its action limit. Split this scenario.")


async def inspect_case(model, url, credentials, case, candidates, endpoint=None):
    executable = Path(__file__).parent / "node_modules/.bin/playwright-mcp"
    origin = urlsplit(url)
    args = [
        "--isolated",
        "--headless",
        "--block-service-workers",
        "--allowed-origins",
        f"{origin.scheme}://{origin.netloc}",
    ]
    for env, flag in (
        ("PLAYWRIGHT_PROXY", "--proxy-server"),
        ("PLAYWRIGHT_EXECUTABLE_PATH", "--executable-path"),
    ):
        if os.getenv(env):
            args.extend([flag, os.environ[env]])
    if os.getenv("PLAYWRIGHT_PROXY"):
        # The outer container is unprivileged and already network-isolated.
        args.append("--no-sandbox")
    with TemporaryDirectory(prefix="browser-") as home, open(os.devnull, "w") as err:
        params = StdioServerParameters(
            command=str(executable.absolute()),
            args=args,
            cwd=home,
            env={"HOME": home, "TMPDIR": home},
        )
        try:
            if endpoint:
                token = credentials.get("mcp_token")
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                async with (
                    httpx2.AsyncClient(
                        headers=headers, timeout=40, follow_redirects=False
                    ) as client,
                    streamable_http_client(endpoint, http_client=client) as streams,
                    ClientSession(streams[0], streams[1]) as session,
                ):
                    await asyncio.wait_for(session.initialize(), timeout=30)
                    return await explore(session, model, url, credentials, case, candidates)
            async with (
                stdio_client(params, errlog=err) as streams,
                ClientSession(*streams) as session,
            ):
                await asyncio.wait_for(session.initialize(), timeout=30)
                return await explore(session, model, url, credentials, case, candidates)
        except Exception as exc:
            # AnyIO wraps failures on context-manager exit. Do not leak raw browser details.
            while isinstance(exc, ExceptionGroup):
                exc = exc.exceptions[0]
            if isinstance(exc, Failure):
                raise exc from None
            raise Failure(
                "mcp_unavailable", "Check Playwright MCP and browser connectivity."
            ) from None
