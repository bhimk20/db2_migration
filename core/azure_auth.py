"""
In-app Microsoft Entra ID OAuth 2.0 authentication for Azure Resource Manager (ARM).
Pure Python stdlib — requires no local Azure CLI (`az`) and no Azure Python SDK.

Supports two interactive flows directly inside the app:
1. Browser Sign-In (OAuth 2.0 Authorization Code + PKCE with a temporary localhost loopback listener)
2. Device Code Sign-In (for headless or browser-restricted environments)

Tokens live strictly in memory (caller's session state) and are never written to disk.
"""

import base64
import hashlib
import http.server
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_TENANT = "organizations"
# Microsoft first-party public client ID (Azure CLI) — works with ARM user_impersonation without custom app setup.
DEFAULT_CLIENT_ID = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
ARM_SCOPE = "https://management.azure.com/user_impersonation offline_access openid profile"
ARM_BASE_URL = "https://management.azure.com"
LOGIN_BASE_URL = "https://login.microsoftonline.com"
_USER_AGENT = "db2-migration-sizing"

# Process-scoped in-memory auth cache so browser refreshes on localhost stay signed in
# without ever writing tokens to disk. Cleared on Sign out or process exit.
_MEM_AUTH_STATE: Optional[Dict[str, Any]] = None


def get_cached_auth_state() -> Optional[Dict[str, Any]]:
    return _MEM_AUTH_STATE


def set_cached_auth_state(state: Optional[Dict[str, Any]]) -> None:
    global _MEM_AUTH_STATE
    _MEM_AUTH_STATE = state


def clear_cached_auth_state() -> None:
    global _MEM_AUTH_STATE
    _MEM_AUTH_STATE = None


class AzureAuthError(RuntimeError):
    """Raised when Entra ID OAuth2 or ARM subscription discovery fails."""


def _oauth_url(tenant: str, endpoint: str) -> str:
    clean = (tenant or DEFAULT_TENANT).strip() or DEFAULT_TENANT
    return f"{LOGIN_BASE_URL}/{urllib.parse.quote(clean, safe='')}/oauth2/v2.0/{endpoint}"


def _post_form(url: str, data: Dict[str, str], timeout: int = 20) -> Dict[str, Any]:
    encoded = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https endpoint
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
            payload = json.loads(body)
            if isinstance(payload, dict):
                err = payload.get("error", f"HTTP {exc.code}")
                desc = payload.get("error_description") or body
                raise AzureAuthError(f"{err}: {desc}") from exc
            raise AzureAuthError(f"HTTP {exc.code}: {payload or body or exc.reason}") from exc
        except (ValueError, json.JSONDecodeError):
            raise AzureAuthError(f"HTTP {exc.code}: {body or exc.reason}") from exc
    except OSError as exc:
        raise AzureAuthError(f"Could not reach Microsoft Entra ID: {exc}") from exc


def arm_get_json(url: str, token: str, timeout: int = 25) -> Dict[str, Any]:
    """Authenticated GET request against Azure Resource Manager."""
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https endpoint
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
            payload = json.loads(body)
            if isinstance(payload, dict):
                err_obj = payload.get("error")
                if isinstance(err_obj, dict):
                    msg = err_obj.get("message") or body
                else:
                    msg = payload.get("error_description") or payload.get("message") or err_obj or body
            else:
                msg = str(payload) if payload else (body or str(exc.reason))
        except (ValueError, json.JSONDecodeError):
            msg = body or str(exc.reason)
        raise AzureAuthError(f"ARM API HTTP {exc.code}: {msg}") from exc
    except OSError as exc:
        raise AzureAuthError(f"ARM API network error: {exc}") from exc


def _parse_jwt_claims(token: str) -> Dict[str, Any]:
    """Extracts unverified display claims (username, name, tenant) from a JWT."""
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return {}
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8"))
    except Exception:
        return {}


def _pkce_pair() -> Tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def list_subscriptions(token: str) -> List[Dict[str, str]]:
    """Lists Azure subscriptions accessible to the signed-in user (Enabled first)."""
    url = f"{ARM_BASE_URL}/subscriptions?api-version=2022-12-01"
    subs: List[Dict[str, str]] = []
    for _ in range(10):
        page = arm_get_json(url, token)
        for item in page.get("value", []):
            subs.append({
                "id": item.get("subscriptionId", ""),
                "name": item.get("displayName", item.get("subscriptionId", "")),
                "state": item.get("state", "Unknown"),
            })
        url = page.get("nextLink") or ""
        if not url:
            break
    subs.sort(key=lambda s: (s["state"] != "Enabled", s["name"].lower()))
    return subs


def _build_auth_state(token_resp: Dict[str, Any], tenant: str, client_id: str) -> Dict[str, Any]:
    access_token = token_resp.get("access_token")
    if not access_token:
        raise AzureAuthError("Authentication succeeded but no access token was returned.")
    expires_in = int(token_resp.get("expires_in") or 3600)
    claims = _parse_jwt_claims(token_resp.get("id_token") or access_token)
    user = claims.get("preferred_username") or claims.get("upn") or claims.get("name") or "Signed-in user"
    subs = list_subscriptions(access_token)
    default_sub = subs[0]["id"] if subs else ""
    return {
        "access_token": access_token,
        "refresh_token": token_resp.get("refresh_token") or "",
        "expires_at": time.time() + expires_in,
        "tenant": tenant,
        "client_id": client_id,
        "user": user,
        "subscriptions": subs,
        "subscription_id": default_sub,
    }


def get_valid_token(auth_state: Optional[Dict[str, Any]]) -> Optional[str]:
    """Returns a valid ARM bearer token, refreshing silently if within 2 minutes of expiry."""
    if not auth_state or not auth_state.get("access_token"):
        return None
    if time.time() < float(auth_state.get("expires_at") or 0) - 120:
        return auth_state["access_token"]
    refresh = auth_state.get("refresh_token")
    if not refresh:
        return None
    resp = _post_form(
        _oauth_url(auth_state.get("tenant", DEFAULT_TENANT), "token"),
        {
            "client_id": auth_state.get("client_id", DEFAULT_CLIENT_ID),
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "scope": ARM_SCOPE,
        },
    )
    auth_state["access_token"] = resp["access_token"]
    if resp.get("refresh_token"):
        auth_state["refresh_token"] = resp["refresh_token"]
    auth_state["expires_at"] = time.time() + int(resp.get("expires_in") or 3600)
    return auth_state["access_token"]


# ---------------- BROWSER PKCE FLOW ----------------

_CALLBACK_OK_HTML = (
    "<!doctype html><html><body style='font-family:system-ui,sans-serif;padding:2rem;max-width:480px;margin:auto'>"
    "<h2>Signed in to Azure</h2>"
    "<p>Authentication succeeded. You can close this tab and return to the Migration Sizing app.</p>"
    "</body></html>"
).encode("utf-8")

_CALLBACK_ERR_HTML = (
    "<!doctype html><html><body style='font-family:system-ui,sans-serif;padding:2rem;max-width:480px;margin:auto'>"
    "<h2>Sign-in cancelled or failed</h2>"
    "<p>Return to the Migration Sizing app to view details or try again.</p>"
    "</body></html>"
).encode("utf-8")


def start_browser_login(
    tenant: str = DEFAULT_TENANT,
    client_id: str = DEFAULT_CLIENT_ID,
    open_browser: bool = True,
    timeout_s: int = 180,
) -> Dict[str, Any]:
    """Starts an OAuth 2.0 PKCE login with a one-shot localhost callback server."""
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)
    result: Dict[str, Any] = {"done": False, "code": None, "error": None}

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if "error" in qs:
                result["error"] = (qs.get("error_description") or qs["error"])[0]
                result["done"] = True
                body = _CALLBACK_ERR_HTML
            elif qs.get("state", [""])[0] != state:
                result["error"] = "OAuth state mismatch."
                result["done"] = True
                body = _CALLBACK_ERR_HTML
            elif "code" in qs:
                result["code"] = qs["code"][0]
                result["done"] = True
                body = _CALLBACK_OK_HTML
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return  # silence stdlib HTTP access log

    server = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    server.timeout = 1.0
    port = server.server_address[1]
    redirect_uri = f"http://localhost:{port}"
    deadline = time.time() + timeout_s

    def _serve():
        try:
            while not result["done"] and time.time() < deadline:
                server.handle_request()
            if not result["done"]:
                result["error"] = "Sign-in timed out before browser callback was received."
                result["done"] = True
        finally:
            try:
                server.server_close()
            except Exception:
                pass

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()

    params = urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "response_mode": "query",
        "scope": ARM_SCOPE,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    })
    auth_url = f"{_oauth_url(tenant, 'authorize')}?{params}"
    if open_browser:
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass

    return {
        "mode": "browser",
        "auth_url": auth_url,
        "redirect_uri": redirect_uri,
        "verifier": verifier,
        "tenant": tenant,
        "client_id": client_id,
        "result": result,
        "expires_at": deadline,
    }


def poll_browser_login(pending: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Checks a pending browser login. Returns auth_state on completion, None while waiting, or raises AzureAuthError."""
    result = pending["result"]
    if not result["done"]:
        return None
    if result["error"]:
        raise AzureAuthError(str(result["error"]))
    token_resp = _post_form(
        _oauth_url(pending["tenant"], "token"),
        {
            "client_id": pending["client_id"],
            "grant_type": "authorization_code",
            "code": result["code"],
            "redirect_uri": pending["redirect_uri"],
            "code_verifier": pending["verifier"],
            "scope": ARM_SCOPE,
        },
    )
    return _build_auth_state(token_resp, pending["tenant"], pending["client_id"])


def cancel_pending_login(pending: Optional[Dict[str, Any]]) -> None:
    """Marks a pending browser login as done so its background listener exits cleanly."""
    if pending and pending.get("mode") == "browser":
        res = pending.get("result")
        if isinstance(res, dict):
            res["done"] = True


# ---------------- DEVICE CODE FLOW ----------------

def start_device_code_login(
    tenant: str = DEFAULT_TENANT,
    client_id: str = DEFAULT_CLIENT_ID,
) -> Dict[str, Any]:
    """Starts an OAuth 2.0 Device Code flow against Microsoft Entra ID."""
    resp = _post_form(
        _oauth_url(tenant, "devicecode"),
        {"client_id": client_id, "scope": ARM_SCOPE},
    )
    expires_in = int(resp.get("expires_in") or 900)
    return {
        "mode": "device_code",
        "device_code": resp["device_code"],
        "user_code": resp["user_code"],
        "verification_uri": resp.get("verification_uri") or "https://microsoft.com/devicelogin",
        "message": resp.get("message", ""),
        "interval": max(2, int(resp.get("interval") or 5)),
        "expires_at": time.time() + expires_in,
        "tenant": tenant,
        "client_id": client_id,
    }


def poll_device_code_login(pending: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Polls Entra ID once for device-code completion. Returns auth_state, None if pending, or raises AzureAuthError."""
    if time.time() >= float(pending.get("expires_at") or 0):
        raise AzureAuthError("Device code expired. Start sign-in again.")
    try:
        token_resp = _post_form(
            _oauth_url(pending["tenant"], "token"),
            {
                "client_id": pending["client_id"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": pending["device_code"],
            },
        )
    except AzureAuthError as exc:
        msg = str(exc)
        if "authorization_pending" in msg or "slow_down" in msg:
            return None
        raise
    return _build_auth_state(token_resp, pending["tenant"], pending["client_id"])
