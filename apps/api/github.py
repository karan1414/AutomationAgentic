"""GitHub App setup redirects and signed delivery handling."""

import hmac
import json
import re
from urllib.parse import urlencode
from uuid import UUID

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from packages.core import Failure

from .auth import TOKEN, BrowserAuth, digest, generate


def valid_event(event, payload):
    def has_id(value):
        return isinstance(value, dict) and type(value.get("id")) is int and 0 < value["id"] < 2**63

    if event == "github_app_authorization":
        return has_id(payload.get("sender"))
    if event in {"installation", "installation_repositories"}:
        if not has_id(payload.get("installation")):
            return False
        if event == "installation_repositories" and payload.get("action") == "removed":
            removed = payload.get("repositories_removed")
            return isinstance(removed, list) and all(has_id(repo) for repo in removed)
    return True


class InstallationFlow:
    def __init__(self, auth: BrowserAuth, github):
        self.auth = auth
        self.store = auth.store
        self.settings = auth.settings
        self.github = github

    def install(self, request: Request):
        _, raw = self.auth.authenticated(request)
        slug = self.settings.github_app_slug
        if not self.settings.github_app_enabled or not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
            raise Failure("github_unavailable", "Configure the GitHub App.")
        state = generate()
        self.store.save_setup(digest(state), digest(raw))
        query = urlencode({"state": state})
        return {"url": f"https://github.com/apps/{slug}/installations/new?{query}"}

    def setup(self, request: Request):
        def back(outcome):
            return RedirectResponse(
                self.settings.public_origin + "/?installation=" + outcome, status_code=303
            )

        # A setup URL is not proof that this user can use that installation.
        try:
            user, raw = self.auth.authenticated(request)
            state = request.query_params.get("state", "")
            if (
                not self.settings.github_app_enabled
                or not TOKEN.fullmatch(state)
                or not self.store.consume_setup(digest(state), digest(raw))
            ):
                return back("failed")
            if request.query_params.get("setup_action") == "request":
                return back("pending")
            installation = request.query_params.get("installation_id", "")
            if not re.fullmatch(r"[1-9][0-9]{0,15}", installation):
                return back("failed")
            self.github().validate_installation(user["owner_id"], int(installation))
        except Failure:
            return back("failed")
        return back("connected")

    async def webhook(self, request: Request):
        # Process revocations even if new installations have been disabled.
        if self.settings.email_enabled:
            raise Failure("not_found", "GitHub App webhooks are disabled.")
        secret = self.settings.github_webhook_secret
        if not secret:
            raise Failure("github_unavailable", "Configure the webhook secret.")
        body = bytearray()
        signature = hmac.new(secret.encode(), digestmod="sha256")
        async for chunk in request.stream():
            if len(body) + len(chunk) > 25 * 1024 * 1024:
                raise Failure("invalid_input", "Webhook too large.")
            signature.update(chunk)
            body.extend(chunk)
        expected = ("sha256=" + signature.hexdigest()).encode()
        if not hmac.compare_digest(
            expected, request.headers.get("x-hub-signature-256", "").encode()
        ):
            raise Failure("access_denied", "Invalid webhook signature.")
        event = request.headers.get("x-github-event", "")
        try:
            delivery = str(UUID(request.headers.get("x-github-delivery", "")))
            payload = json.loads(body)
            if not isinstance(payload, dict) or not event or not valid_event(event, payload):
                raise ValueError
        except (ValueError, RecursionError):
            raise Failure("invalid_input", "Invalid webhook delivery.") from None
        if event in {"installation", "installation_repositories", "github_app_authorization"}:
            await run_in_threadpool(self.store.webhook, delivery, event, payload)
