from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


def test_app_version_defaults():
    r = TestClient(app).get("/api/v1/public/app-version")
    assert r.status_code == 200
    body = r.json()
    assert body["latest_version_code"] == settings.ANDROID_LATEST_VERSION_CODE
    assert body["min_version_code"] <= body["latest_version_code"]
    assert body["message"]
    assert "s-maxage=600" in r.headers["cache-control"]


def test_app_version_min_never_above_latest(monkeypatch):
    monkeypatch.setattr(settings, "ANDROID_LATEST_VERSION_CODE", 16)
    monkeypatch.setattr(settings, "ANDROID_MIN_VERSION_CODE", 99)
    body = TestClient(app).get("/api/v1/public/app-version").json()
    assert body["latest_version_code"] == 16
    assert body["min_version_code"] == 16


def test_app_version_rejects_unknown_platform():
    assert TestClient(app).get("/api/v1/public/app-version?platform=web").status_code == 422


def test_large_responses_are_gzipped():
    r = TestClient(app).get("/api/v1/openapi.json", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
