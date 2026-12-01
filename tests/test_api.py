import shutil

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture(scope="module")
def client(demo_folder, tmp_path_factory):
    root = tmp_path_factory.mktemp("api")
    reports = root / "reports"
    shutil.copytree(demo_folder, reports)
    cfg = Settings()
    cfg.reports_dir = reports
    cfg.demo_dir = root / "demo"
    cfg.aliases_file = root / "aliases.json"
    cfg.allow_demo = False
    cfg.gcs_bucket = None
    cfg.backtest_folds = 2
    cfg.db_path = lambda demo: root / "test.db"  # type: ignore[method-assign]
    app = create_app(cfg)
    with TestClient(app) as c:
        app.state.app_state.wait_for_model()
        yield c


def test_status(client):
    s = client.get("/api/status").json()
    assert s["demo"] is False
    assert s["model"]["state"] == "ready"
    assert s["data_end"] == "2026-06-30"


@pytest.mark.parametrize("path", [
    "/api/reports/summary", "/api/reports/daily", "/api/reports/items", "/api/reports/weekday",
    "/api/items", "/api/forecast?days=7", "/api/model", "/api/insights", "/api/inventory/plan",
    "/api/ingredients", "/api/recipes", "/api/events",
])
def test_endpoints_ok(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text


def test_item_names_with_symbols(client):
    assert client.get("/api/items/history", params={"item": "R&B"}).status_code == 200
    r = client.get("/api/forecast/item", params={"item": "R&B Combo"})
    assert r.status_code == 200 and r.json()["forecast"]
    assert client.get("/api/forecast/item", params={"item": "Nope"}).status_code == 404


def test_csv_export(client):
    r = client.get("/api/reports/export.csv?start=2026-06-01&end=2026-06-02")
    assert r.status_code == 200
    assert r.text.splitlines()[0] == "date,item_name,quantity,sales"
    assert "attachment" in r.headers["content-disposition"]


def test_bad_range(client):
    assert client.get("/api/reports/summary?start=2026-06-10&end=2026-06-01").status_code == 400


def test_ingredient_and_stock_flow(client):
    r = client.post("/api/ingredients", json={"name": "Test sauce", "unit": "ml", "pack_size": 1000, "lead_time_days": 1, "order_every_days": 7})
    assert r.status_code == 201
    ing = r.json()
    assert client.post("/api/ingredients", json={"name": "test SAUCE"}).status_code == 409
    assert client.put("/api/recipes", params={"item": "Classic"}, json=[{"ingredient_id": ing["id"], "qty": 20}]).status_code == 200
    assert client.post(f"/api/ingredients/{ing['id']}/events", json={"kind": "count", "qty": 5000, "day": "2026-06-28"}).status_code == 201
    assert client.post(f"/api/ingredients/{ing['id']}/events", json={"kind": "steal", "qty": 1}).status_code == 422
    row = next(i for i in client.get("/api/inventory/plan").json()["ingredients"] if i["id"] == ing["id"])
    assert row["last_count"]["qty"] == 5000
    assert row["used_since_count"] > 0  # Classic sales on Jun 29-30 used some
    assert row["status"] in {"ok", "order_soon", "order_now", "out"}
    assert client.delete(f"/api/ingredients/{ing['id']}").status_code == 204
    assert client.get(f"/api/ingredients/{ing['id']}/usage").status_code == 404


def test_upload_rejects_non_csv(client):
    r = client.post("/api/upload", files={"files": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 400


def test_dashboard_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Burgertone" in r.text
