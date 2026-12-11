"""HTTP assertions for a disposable PR75 candidate on loopback."""
import argparse
import base64
import hashlib
import hmac
import json
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = "http://127.0.0.1:8000"
PLAYER = "/mini-api/me/active-games"
ADMIN = "/mini-api/admin/autopilot/runtime"
EXCHANGE = "/mini-api/auth/exchange"
REFRESH = "/mini-api/auth/refresh"
BOT = b"123456:offline-auth-fixture"
SECRET = b"offline-session-fixture"


def request(path, status, *, data=None, bearer=None, init_data=None):
    headers = {}
    if bearer is not None:
        headers["Authorization"] = "Bearer " + bearer
    if init_data is not None:
        headers["X-Tg-Init-Data"] = init_data
    if data is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    try:
        response = urlopen(Request(BASE + path, data=data, headers=headers), timeout=3)
    except HTTPError as exc:
        response = exc
    with response:
        assert response.code == status, (path, response.code, status)
        return response.read()


def signed_init_data(user, age=0):
    fields = {"auth_date": str(int(time.time()) - age), "user": json.dumps(user)}
    canonical = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    key = hmac.new(b"WebAppData", BOT, hashlib.sha256).digest()
    return urlencode({**fields, "hash": hmac.new(key, canonical.encode(), hashlib.sha256).hexdigest()})


def legacy_bearer(exp):
    def encode(raw):
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    now = int(time.time())
    payload = encode(json.dumps({"uid": 42, "iat": now - 60, "exp": exp}, separators=(",", ":")).encode())
    return payload + "." + encode(hmac.new(SECRET, payload.encode(), hashlib.sha256).digest())


def validate_auth(role):
    valid = signed_init_data({"id": 770042, "first_name": "کاربر"})
    invalid = (valid.split("&hash=")[0] + "&hash=" + "0" * 64,
               valid.replace("hash=", "hash=a"), signed_init_data(["unexpected"]),
               signed_init_data({"id": 770042}, 86400 * 10))
    legacy = legacy_bearer(int(time.time()) + 600)
    bad_tokens = ("not.a.session", "é.signature", legacy_bearer(int(time.time()) - 1))

    if role == "core":
        assert json.loads(request("/health/db", 200))["ok"]
        request(PLAYER, 404)
        request(ADMIN, 401)
        token = json.loads(request(EXCHANGE, 200, data={"init_data": valid}))
        assert token["user_id"] == 42
        assert json.loads(request("/auth/telegram/verify", 200, data={"init_data": valid}))["user_id"] == 42
        request(EXCHANGE, 409, data={"init_data": valid})
        for bearer in (token["access_token"], legacy):
            assert json.loads(request(REFRESH, 200, data={}, bearer=bearer))["user_id"] == 42
        for bearer in bad_tokens:
            request(REFRESH, 401, data={}, bearer=bearer)
        for init_data in invalid:
            request(EXCHANGE, 401, data={"init_data": init_data})
            request("/auth/telegram/verify", 401, data={"init_data": init_data})
    else:
        request(ADMIN, 404)
        request(PLAYER, 401)
        assert json.loads(request(PLAYER, 200, bearer=legacy))["items"] == []
        assert json.loads(request(PLAYER, 200, init_data=valid))["items"] == []
        for bearer in bad_tokens:
            request(PLAYER, 401, bearer=bearer)
        for init_data in invalid:
            request(PLAYER, 401, init_data=init_data)
        assert b'lang="fa" dir="rtl"' in request("/mini/index.html", 200)
        assert b'lang="en" dir="ltr"' in request("/mini/en.html", 200)
    print(f"{role}: auth boundaries and route contract passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("core", "player"))
    parser.add_argument("--ready", action="store_true")
    args = parser.parse_args()
    if args.ready:
        request("/health/db" if args.role == "core" else PLAYER, 200 if args.role == "core" else 401)
    else:
        validate_auth(args.role)
