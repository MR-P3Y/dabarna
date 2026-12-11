"""Offline HTTP regression against the current Mini auth endpoints."""
import base64
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core import mini_security
from app.core.db import get_db
from app.main import app
from app.models.user import User

BOT = "123456:offline-auth-fixture"
SECRET = "offline-session-fixture"


def signed_init_data(user, *, age=0):
    fields = {"auth_date": str(int(time.time()) - age), "user": json.dumps(user)}
    key = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    canonical = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    return urlencode({**fields, "hash": hmac.new(key, canonical.encode(), hashlib.sha256).hexdigest()})


def legacy_bearer(expiry):
    # Generate the pre-release compact, unpadded wire format independently.
    def encode(raw):
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    now = int(time.time())
    payload = encode(json.dumps({"uid": 42, "iat": now - 60, "exp": expiry}, separators=(",", ":")).encode())
    signature = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{encode(signature)}"


def test_telegram_exchange_refresh_and_legacy_bearer(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    User.__table__.create(engine)
    with Session(engine) as db:
        db.add(User(id=42, tg_user_id=770042))
        db.commit()

    def fixture_db():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, fixture_db)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", BOT)
    monkeypatch.setattr(mini_security, "TELEGRAM_BOT_TOKEN", BOT)
    monkeypatch.setattr(mini_security, "MINI_SESSION_SECRET", SECRET)
    monkeypatch.setattr(mini_security, "consume_init_data_nonce", lambda _: True)
    try:
        # Keep server-side exceptions as HTTP 500 responses so the status is asserted.
        with TestClient(app, raise_server_exceptions=False) as client:
            signed = signed_init_data({"id": 770042, "first_name": "کاربر"})
            assert client.post("/auth/telegram/verify", json={"init_data": signed}).status_code == 200
            response = client.post("/mini-api/auth/exchange", json={"init_data": signed})
            assert response.status_code == 200
            assert response.json()["user_id"] == 42
            for bearer in (response.json()["access_token"], legacy_bearer(int(time.time()) + 600)):
                result = client.post("/mini-api/auth/refresh", headers={"Authorization": f"Bearer {bearer}"})
                assert result.status_code == 200
                assert result.json()["user_id"] == 42

            for bearer in ("invalid.signature", "é.signature", legacy_bearer(int(time.time()) - 1)):
                result = client.post("/mini-api/auth/refresh", headers=[(b"authorization", f"Bearer {bearer}".encode("latin-1"))])
                assert result.status_code == 401

            for init_data in (signed.replace("hash=", "hash=a"), signed.split("&hash=")[0] + "&hash=" + "0" * 64,
                              signed_init_data(["unexpected"]),
                              signed_init_data({"id": 770042}, age=86400 * 10)):
                result = client.post("/mini-api/auth/exchange", json={"init_data": init_data})
                assert result.status_code == 401
                assert client.post("/auth/telegram/verify", json={"init_data": init_data}).status_code == 401
    finally:
        engine.dispose()
