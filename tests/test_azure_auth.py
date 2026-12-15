import base64
import hashlib
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from core import azure_auth as aa


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_jwt(claims: dict) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).rstrip(b"=").decode("ascii")
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode("ascii")
    return f"{header}.{body}.sig"


def _make_http_error(code: int, payload: dict, url: str = "https://login.microsoftonline.com/token") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url=url,
        code=code,
        msg="Bad Request",
        hdrs=None,
        fp=io.BytesIO(json.dumps(payload).encode("utf-8")),
    )


def test_pkce_pair_generation():
    v1, c1 = aa._pkce_pair()
    v2, c2 = aa._pkce_pair()
    assert v1 != v2 and c1 != c2
    assert "=" not in c1
    expected = base64.urlsafe_b64encode(hashlib.sha256(v1.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert c1 == expected


def test_parse_jwt_claims():
    token = _make_jwt({"preferred_username": "alice@contoso.com", "name": "Alice", "tid": "t-123"})
    claims = aa._parse_jwt_claims(token)
    assert claims["preferred_username"] == "alice@contoso.com"
    assert claims["name"] == "Alice"
    assert claims["tid"] == "t-123"
    assert aa._parse_jwt_claims("not-a-jwt") == {}
    assert aa._parse_jwt_claims("a.!!!invalid-base64!!!.c") == {}


def test_get_valid_token_cached_and_missing(monkeypatch):
    def _fail(*args, **kwargs):
        raise AssertionError("network should not be called")

    monkeypatch.setattr(urllib.request, "urlopen", _fail)

    assert aa.get_valid_token(None) is None
    assert aa.get_valid_token({}) is None

    fresh = {"access_token": "tok-fresh", "expires_at": time.time() + 600}
    assert aa.get_valid_token(fresh) == "tok-fresh"

    expired_no_refresh = {"access_token": "tok-old", "expires_at": time.time() + 30, "refresh_token": ""}
    assert aa.get_valid_token(expired_no_refresh) is None


def test_get_valid_token_refreshes_near_expiry(monkeypatch):
    captured = {}

    def _fake_urlopen(req, timeout=20):
        captured["url"] = req.full_url
        captured["body"] = urllib.parse.parse_qs(req.data.decode("utf-8"))
        return _FakeHTTPResponse({
            "access_token": "tok-new",
            "refresh_token": "ref-new",
            "expires_in": 3600,
        })

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    state = {
        "access_token": "tok-old",
        "refresh_token": "ref-old",
        "expires_at": time.time() + 60,  # within 120s refresh window
        "tenant": "contoso.onmicrosoft.com",
        "client_id": "client-1",
    }
    tok = aa.get_valid_token(state)
    assert tok == "tok-new"
    assert state["access_token"] == "tok-new"
    assert state["refresh_token"] == "ref-new"
    assert state["expires_at"] > time.time() + 3000
    assert captured["url"] == "https://login.microsoftonline.com/contoso.onmicrosoft.com/oauth2/v2.0/token"
    assert captured["body"]["grant_type"] == ["refresh_token"]
    assert captured["body"]["refresh_token"] == ["ref-old"]
    assert captured["body"]["client_id"] == ["client-1"]


def test_post_form_http_error_raises_azure_auth_error(monkeypatch):
    def _fake_urlopen(req, timeout=20):
        raise _make_http_error(400, {"error": "invalid_grant", "error_description": "Token expired"})

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    with pytest.raises(aa.AzureAuthError, match="invalid_grant: Token expired"):
        aa._post_form("https://login.microsoftonline.com/organizations/oauth2/v2.0/token", {"a": "b"})


def test_list_subscriptions_paginates_and_sorts_enabled_first(monkeypatch):
    pages = {
        f"{aa.ARM_BASE_URL}/subscriptions?api-version=2022-12-01": {
            "value": [
                {"subscriptionId": "sub-dis", "displayName": "Alpha Disabled", "state": "Disabled"},
                {"subscriptionId": "sub-z", "displayName": "Zeta Prod", "state": "Enabled"},
            ],
            "nextLink": f"{aa.ARM_BASE_URL}/subscriptions?page=2",
        },
        f"{aa.ARM_BASE_URL}/subscriptions?page=2": {
            "value": [
                {"subscriptionId": "sub-a", "displayName": "beta dev", "state": "Enabled"},
                {"subscriptionId": "sub-w", "displayName": "Warned Sub", "state": "Warned"},
            ],
        },
    }

    def _fake_urlopen(req, timeout=25):
        assert req.get_header("Authorization") == "Bearer tok-123"
        return _FakeHTTPResponse(pages[req.full_url])

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    subs = aa.list_subscriptions("tok-123")
    assert [s["id"] for s in subs] == ["sub-a", "sub-z", "sub-dis", "sub-w"]
    assert [s["state"] for s in subs] == ["Enabled", "Enabled", "Disabled", "Warned"]


def test_device_code_start_pending_success_and_expired(monkeypatch):
    # 1. Start device code flow
    def _start_urlopen(req, timeout=20):
        assert req.full_url.endswith("/oauth2/v2.0/devicecode")
        return _FakeHTTPResponse({
            "device_code": "dev-code-1",
            "user_code": "ABCD-1234",
            "verification_uri": "https://microsoft.com/devicelogin",
            "message": "Enter code ABCD-1234",
            "interval": 1,  # clamped to min 2
            "expires_in": 600,
        })

    monkeypatch.setattr(urllib.request, "urlopen", _start_urlopen)
    pending = aa.start_device_code_login(tenant="my-tenant", client_id="cid")
    assert pending["mode"] == "device_code"
    assert pending["device_code"] == "dev-code-1"
    assert pending["user_code"] == "ABCD-1234"
    assert pending["interval"] == 2
    assert pending["expires_at"] > time.time()

    # 2. Poll -> authorization_pending returns None
    def _pending_urlopen(req, timeout=20):
        raise _make_http_error(400, {"error": "authorization_pending", "error_description": "Waiting"})

    monkeypatch.setattr(urllib.request, "urlopen", _pending_urlopen)
    assert aa.poll_device_code_login(pending) is None

    # 3. Poll -> slow_down also returns None
    def _slow_urlopen(req, timeout=20):
        raise _make_http_error(400, {"error": "slow_down", "error_description": "Slow down"})

    monkeypatch.setattr(urllib.request, "urlopen", _slow_urlopen)
    assert aa.poll_device_code_login(pending) is None

    # 4. Poll -> hard error raises AzureAuthError
    def _denied_urlopen(req, timeout=20):
        raise _make_http_error(400, {"error": "access_denied", "error_description": "User declined"})

    monkeypatch.setattr(urllib.request, "urlopen", _denied_urlopen)
    with pytest.raises(aa.AzureAuthError, match="access_denied"):
        aa.poll_device_code_login(pending)

    # 5. Poll -> success returns full auth_state with parsed user and subscriptions
    id_jwt = _make_jwt({"preferred_username": "bob@contoso.com"})

    def _success_urlopen(req, timeout=20):
        if "/oauth2/v2.0/token" in req.full_url:
            return _FakeHTTPResponse({
                "access_token": "arm-access-tok",
                "refresh_token": "arm-refresh-tok",
                "id_token": id_jwt,
                "expires_in": 3600,
            })
        if "/subscriptions" in req.full_url:
            return _FakeHTTPResponse({
                "value": [
                    {"subscriptionId": "sub-disabled", "displayName": "Old", "state": "Disabled"},
                    {"subscriptionId": "sub-enabled", "displayName": "Prod", "state": "Enabled"},
                ]
            })
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", _success_urlopen)
    auth_state = aa.poll_device_code_login(pending)
    assert auth_state is not None
    assert auth_state["access_token"] == "arm-access-tok"
    assert auth_state["user"] == "bob@contoso.com"
    assert auth_state["subscription_id"] == "sub-enabled"
    assert len(auth_state["subscriptions"]) == 2

    # 6. Poll -> expired raises AzureAuthError without network call
    def _no_net(*args, **kwargs):
        raise AssertionError("network should not be called for expired device code")

    monkeypatch.setattr(urllib.request, "urlopen", _no_net)
    expired = dict(pending, expires_at=time.time() - 5)
    with pytest.raises(aa.AzureAuthError, match="expired"):
        aa.poll_device_code_login(expired)
