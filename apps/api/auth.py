"""GitHub web flow and opaque, server-revocable browser sessions."""

import base64
import hashlib
import hmac
import logging
import re
import secrets
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from starlette.background import BackgroundTask

from packages.core import Failure
from packages.core.demo import OWNER
from packages.store import Store

from .email_auth import EmailLink, EmailProvider
from .security import Settings

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
SESSION_SECONDS = 7 * 24 * 60 * 60
log = logging.getLogger(__name__)


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def generate():
    return secrets.token_urlsafe(32)


class BrowserAuth:
    def __init__(self, settings: Settings, store: Store, transport=None):
        self.settings = settings
        self.store = store
        self.transport = transport
        self.callback_url = settings.public_origin + "/api/v1/auth/github/callback"
        self.session_cookie = "__Host-aa_session" if settings.secure else "aa_session_dev"
        self.flow_cookie = "__Host-aa_oauth" if settings.secure else "aa_oauth_dev"
        self.flags = dict(path="/", secure=settings.secure, httponly=True, samesite="lax")
        self.email_provider = EmailProvider(settings, transport)
        self.email_flow_cookie = "__Host-aa_email" if settings.secure else "aa_email_dev"

    def register(self, router: APIRouter):
        router.get("/auth/mode")(self.mode)
        router.post("/auth/email/start", status_code=204)(self.email_start)
        router.get("/auth/email/callback")(self.email_callback)
        router.get("/auth/github/start")(self.start)
        router.get("/auth/github/callback")(self.callback)
        router.get("/auth/session")(self.session)
        router.post("/auth/logout", status_code=204)(self.logout)

    def mode(self):
        return {"mode": "email" if self.settings.email_enabled else "github"}

    def email_start(self, request: Request, body: EmailLink):
        if not self.settings.email_enabled:
            raise Failure("not_found", "Email sign-in is not enabled.")
        if request.headers.get("origin") != self.settings.public_origin:
            raise Failure("csrf_invalid", "Open the sign-in page and retry.")
        email = body.email.lower()
        response = Response(status_code=204)
        if not self.store.admit_email_link(self.settings.digest(["email-link", email])):
            return response

        binding, verifier = generate(), generate()
        self.store.save_oauth(digest("email:" + binding), digest(binding), verifier)
        response.set_cookie(self.email_flow_cookie, binding, max_age=600, **self.flags)
        if email in self.settings.email_allowed:
            response.background = BackgroundTask(self.send_email_link, email, verifier)
        return response

    def send_email_link(self, email, verifier):
        try:
            self.email_provider.send(
                email, verifier, self.settings.public_origin + "/api/v1/auth/email/callback"
            )
        except httpx.HTTPError:
            log.warning("Email sign-in provider did not accept a link request.")

    def email_redirect(self, error=""):
        location = self.settings.public_origin + "/" + ("?auth_error=" + error if error else "")
        response = RedirectResponse(location, status_code=303)
        response.delete_cookie(self.email_flow_cookie, **self.flags)
        return response

    def email_callback(self, request: Request):
        if not self.settings.email_enabled:
            raise Failure("not_found", "Email sign-in is not enabled.")
        binding = request.cookies.get(self.email_flow_cookie, "")
        code = request.query_params.get("code", "")
        if not TOKEN.fullmatch(binding) or not code or len(code) > 2048:
            return self.email_redirect("email_expired")
        verifier = self.store.consume_oauth(digest("email:" + binding), digest(binding))
        if not verifier:
            return self.email_redirect("email_expired")
        try:
            subject, email = self.email_provider.exchange(code, verifier)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return self.email_redirect("email_expired")
        if email not in self.settings.email_allowed:
            return self.email_redirect("email_forbidden")

        token = generate()
        previous = request.cookies.get(self.session_cookie, "")
        self.store.create_email_session(
            self.settings.email_auth_url,
            subject,
            email,
            digest(token),
            digest(previous) if TOKEN.fullmatch(previous) else None,
        )
        response = self.email_redirect()
        response.set_cookie(self.session_cookie, token, max_age=SESSION_SECONDS, **self.flags)
        return response

    def redirect(self, error=""):
        # Never forward callback parameters, provider errors or arbitrary destinations.
        if error:
            log.warning("GitHub login failed: %s", error)
        location = self.settings.public_origin + "/" + ("?auth_error=" + error if error else "")
        response = RedirectResponse(location, status_code=303)
        response.delete_cookie(self.flow_cookie, **self.flags)
        return response

    def start(self):
        if not self.settings.oauth_enabled:
            return self.redirect("unconfigured")
        state, binding, verifier = generate(), generate(), generate()
        self.store.save_oauth(digest(state), digest(binding), verifier)
        params = urlencode(
            {
                "client_id": self.settings.github_client_id,
                "redirect_uri": self.callback_url,
                "state": state,
                "code_challenge": base64.urlsafe_b64encode(digest(verifier)).decode().rstrip("="),
                "code_challenge_method": "S256",
            }
        )
        response = RedirectResponse("https://github.com/login/oauth/authorize?" + params, 303)
        response.set_cookie(self.flow_cookie, binding, max_age=600, **self.flags)
        return response

    def exchange(self, code, verifier):
        with httpx.Client(
            timeout=15,
            trust_env=False,
            transport=self.transport,
            headers={"Accept": "application/json"},
        ) as client:
            result = (
                client.post(
                    "https://github.com/login/oauth/access_token",
                    data={
                        "client_id": self.settings.github_client_id,
                        "client_secret": self.settings.github_client_secret,
                        "code": code,
                        "redirect_uri": self.callback_url,
                        "code_verifier": verifier,
                    },
                )
                .raise_for_status()
                .json()
            )
            if not isinstance(result, dict) or "error" in result:
                raise ValueError
            token = result["access_token"]
            if (
                not isinstance(token, str)
                or not token
                or not token.isascii()
                or not token.isprintable()
                or any(c.isspace() for c in token)
            ):
                raise ValueError
            user = (
                client.get(
                    "https://api.github.com/user", headers={"Authorization": "Bearer " + token}
                )
                .raise_for_status()
                .json()
            )
            ident, login = user["id"], user["login"]
            if (
                type(ident) is not int
                or ident <= 0
                or not isinstance(login, str)
                or not login.strip()
                or not login.isprintable()
            ):
                raise ValueError
            return ident, login, result

    def callback(self, request: Request):
        if not self.settings.oauth_enabled:
            return self.redirect("unconfigured")
        state = request.query_params.get("state", "")
        binding = request.cookies.get(self.flow_cookie, "")
        if not TOKEN.fullmatch(state) or not TOKEN.fullmatch(binding):
            return self.redirect("expired")
        verifier = self.store.consume_oauth(digest(state), digest(binding))
        if not verifier:
            return self.redirect("expired")
        if request.query_params.get("error") == "access_denied":
            return self.redirect("denied")
        code = request.query_params.get("code")
        if not code or "error" in request.query_params:
            return self.redirect("failed")
        try:
            ident, login, grant = self.exchange(code, verifier)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return self.redirect("failed")
        if ident not in self.settings.github_allowed_user_ids:
            return self.redirect("forbidden")
        session = generate()
        previous = request.cookies.get(self.session_cookie, "")
        try:
            self.store.create_session(
                ident, login, digest(session), digest(previous) if previous else None
            )
        except Failure as exc:
            if exc.code == "access_denied":
                return self.redirect("forbidden")
            raise
        if self.settings.github_app_enabled:
            try:
                self.store.save_grant(ident, grant)
            except Failure:
                self.store.revoke_session(digest(session))
                return self.redirect("failed")
        response = self.redirect()
        response.set_cookie(self.session_cookie, session, max_age=SESSION_SECONDS, **self.flags)
        return response

    def csrf(self, token):
        return hmac.digest(
            self.settings.hmac_key.encode(), b"csrf\0" + token.encode(), "sha256"
        ).hex()

    def authenticated(self, request: Request):
        raw = request.cookies.get(self.session_cookie, "")
        if not TOKEN.fullmatch(raw) or not (
            self.settings.email_enabled or self.settings.oauth_enabled
        ):
            raise Failure("unauthenticated", "Sign in to your workspace.")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            supplied = request.headers.get("x-csrf-token", "").encode()
            if origin != self.settings.public_origin or not hmac.compare_digest(
                supplied, self.csrf(raw).encode()
            ):
                raise Failure("csrf_invalid", "Refresh the page and retry.")
        if self.settings.email_enabled:
            row = self.store.email_session(digest(raw), self.settings.email_auth_url)
            if not row or row["email"] not in self.settings.email_allowed:
                raise Failure("unauthenticated", "Sign in by email.")
            return {
                "email": row["email"],
                "owner_id": self.settings.email_owner_prefix + str(row["subject"]),
            }, raw
        row = self.store.session(digest(raw))
        if not row or row["github_id"] not in self.settings.github_allowed_user_ids:
            raise Failure("unauthenticated", "Sign in with GitHub.")
        return row, raw

    def demo_origin(self, request: Request):
        # The Next.js proxy preserves the browser's original host.
        host = request.headers.get("x-forwarded-host", request.headers.get("host"))
        origin = urlsplit(self.settings.public_origin)
        allowed = {origin.netloc}
        if not self.settings.secure:
            port = f":{origin.port}" if origin.port else ""
            allowed.update({"localhost" + port, "127.0.0.1" + port})
        if host not in allowed:
            raise Failure("access_denied", "Use the configured local address.")
        return f"{origin.scheme}://{host}"

    def owner(self, request: Request):
        if self.settings.local_demo:
            origin = self.demo_origin(request)
            raw = request.cookies.get("aa_demo", "")
            if not TOKEN.fullmatch(raw):
                raise Failure("unauthenticated", "Open the demo workspace.")
            if request.method not in {"GET", "HEAD", "OPTIONS"} and (
                request.headers.get("origin") != origin
                or not hmac.compare_digest(
                    request.headers.get("x-csrf-token", "").encode(), self.csrf(raw).encode()
                )
            ):
                raise Failure("csrf_invalid", "Refresh the local demo.")
            return OWNER
        if self.session_cookie not in request.cookies:
            return self.settings.owner(request.headers.get("authorization"))
        return self.authenticated(request)[0]["owner_id"]

    def session(self, request: Request, response: Response):
        if self.settings.local_demo:
            self.demo_origin(request)
            raw = request.cookies.get("aa_demo", "")
            if not TOKEN.fullmatch(raw):
                raw = generate()
                response.set_cookie("aa_demo", raw, **self.flags)
            return {"login": "Local demo", "demo": True, "csrf_token": self.csrf(raw)}
        row, raw = self.authenticated(request)
        if self.settings.email_enabled:
            return {"email_signin": True, "login": row["email"], "csrf_token": self.csrf(raw)}
        return {"github_id": row["github_id"], "login": row["login"], "csrf_token": self.csrf(raw)}

    def logout(self, request: Request):
        _, raw = self.authenticated(request)
        if self.settings.email_enabled:
            self.store.revoke_email_session(digest(raw))
        else:
            self.store.revoke_session(digest(raw))
        response = Response(status_code=204)
        response.delete_cookie(self.session_cookie, **self.flags)
        return response
