"""HTTP API. Item names go in query strings (?item=R%26B) because names like
"R&B" and "Classic + Pop" don't survive as path segments."""

from __future__ import annotations

import math
import re
from datetime import date

import numpy as np
import pandas as pd
from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from .. import insights, reporting
from ..inventory import NotFound, actual_usage, plan
from ..state import AppState

router = APIRouter(prefix="/api")


def clean(obj):
    """Make anything JSON-safe: NaN/inf -> None, numpy/pandas scalars -> Python."""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (pd.Timestamp, date)):
        return obj.isoformat()[:10]
    return obj


def st(request: Request) -> AppState:
    return request.app.state.app_state


def data(request: Request):
    sd = st(request).sd
    if sd is None or sd.empty:
        raise HTTPException(404, "No sales data loaded yet. Add TouchBistro exports to data/reports or upload them.")
    return sd


def model(request: Request):
    s = st(request)
    if s.result is None:
        if s.training:
            raise HTTPException(503, "The forecast model is still training. Try again in a few seconds.")
        raise HTTPException(503, s.train_error or "No forecast available yet.")
    return s.result


def _plan(request: Request) -> dict:
    s = st(request)
    sd = data(request)
    return plan(s.inventory, sd.qty, s.result.forecast if s.result else None, s.settings.service_level)


# ---------------------------------------------------------------------------- status & data
@router.get("/status")
def status(request: Request):
    return clean(st(request).status())


@router.post("/refresh")
def refresh(request: Request):
    """Reload exports from disk (and GCS if configured) and retrain in the background."""
    s = st(request)
    s.load(train=True)
    return clean(s.status())


@router.post("/upload")
async def upload(request: Request, files: list[UploadFile] = File(...)):
    s = st(request)
    folder = s.settings.reports_dir
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for f in files:
        name = re.sub(r"[^A-Za-z0-9._-]", "_", f.filename or "upload.csv")
        if not name.lower().endswith(".csv"):
            raise HTTPException(400, f"{f.filename}: only .csv files are accepted")
        (folder / name).write_bytes(await f.read())
        saved.append(name)
    s.load(train=True)
    return clean({"saved": saved, "status": s.status()})


# ---------------------------------------------------------------------------- reports
@router.get("/reports/summary")
def report_summary(request: Request, start: date | None = None, end: date | None = None):
    try:
        return clean(reporting.summary(data(request), start, end))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/reports/daily")
def report_daily(request: Request, start: date | None = None, end: date | None = None):
    return clean(reporting.daily(data(request), start, end))


@router.get("/reports/items")
def report_items(request: Request, start: date | None = None, end: date | None = None):
    return clean(reporting.items(data(request), start, end))


@router.get("/reports/weekday")
def report_weekday(request: Request, start: date | None = None, end: date | None = None):
    return clean(reporting.weekday(data(request), start, end))


@router.get("/reports/export.csv", response_class=PlainTextResponse)
def report_export(request: Request, start: date | None = None, end: date | None = None):
    sd = data(request)
    s, e = reporting.resolve_range(sd, start, end)
    return PlainTextResponse(
        reporting.export_csv(sd, start, end),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="burgertone-sales-{s.date()}-to-{e.date()}.csv"'},
    )


@router.get("/items")
def list_items(request: Request):
    sd = data(request)
    return clean([
        {"item": i, "active": i in sd.active_items, "first_sale": sd.first_sale[i], "last_sale": sd.last_sale[i]}
        for i in sd.items
    ])


@router.get("/items/history")
def item_history(request: Request, item: str, start: date | None = None, end: date | None = None):
    try:
        return clean(reporting.item_history(data(request), item, start, end))
    except KeyError:
        raise HTTPException(404, f"Unknown item {item!r}")


# ---------------------------------------------------------------------------- forecast
@router.get("/forecast")
def forecast(request: Request, days: int = Query(7, ge=1, le=28)):
    sd, r = data(request), model(request)
    f = r.forecast[r.forecast["h"] <= days]
    prices = {i: sd.recent_price(i) for i in f["item"].unique()}
    f = f.assign(revenue=f["qty"] * f["item"].map(prices))
    totals = f.groupby("date").agg(units=("qty", "sum"), revenue=("revenue", "sum"), closed=("closed", "all")).reset_index()
    per_item = []
    for item, part in f.groupby("item", sort=False):
        per_item.append({
            "item": item,
            "total": float(part["qty"].sum()),
            "days": [{"date": d, "qty": q, "lo": lo, "hi": hi} for d, q, lo, hi in part[["date", "qty", "lo", "hi"]].itertuples(index=False)],
            "accuracy": r.backtest.get("items", {}).get(item),
        })
    per_item.sort(key=lambda x: -x["total"])
    return clean({
        "model": r.model,
        "data_end": sd.end,
        "horizon": int(f["h"].max()) if not f.empty else 0,
        "totals": totals.to_dict("records"),
        "items": per_item,
    })


@router.get("/forecast/item")
def forecast_item(request: Request, item: str, history_days: int = Query(56, ge=7, le=730)):
    sd, r = data(request), model(request)
    if item not in sd.items:
        raise HTTPException(404, f"Unknown item {item!r}")
    hist = sd.qty[item].iloc[-history_days:]
    status = sd.calendar["status"].iloc[-history_days:]
    f = r.forecast[r.forecast["item"] == item]
    bt = r.item_backtests.get(item)
    return clean({
        "item": item,
        "model": r.model,
        "active": item in sd.active_items,
        "history": [{"date": d, "qty": None if pd.isna(q) else q, "status": status[d]} for d, q in hist.items()],
        "backtest": [] if bt is None else [{"date": d, "actual": y, "predicted": p} for d, y, p in bt.itertuples(index=False)],
        "forecast": [{"date": d, "qty": q, "lo": lo, "hi": hi, "closed": c} for d, q, lo, hi, c in f[["date", "qty", "lo", "hi", "closed"]].itertuples(index=False)],
        "accuracy": r.backtest.get("items", {}).get(item),
        "avg_price": sd.recent_price(item),
    })


@router.get("/model")
def model_info(request: Request):
    r = model(request)
    return clean({"chosen": r.model, "trained_at": r.trained_at.isoformat(timespec="seconds"), "seconds": r.seconds, **r.backtest})


@router.get("/insights")
def get_insights(request: Request):
    s = st(request)
    sd = data(request)
    p = _plan(request)
    return clean(insights.build(sd, s.result, p))


# ---------------------------------------------------------------------------- inventory
class IngredientIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    unit: str = Field("each", min_length=1, max_length=20)
    pack_size: float = Field(1, gt=0)
    lead_time_days: int = Field(2, ge=0, le=60)
    order_every_days: int = Field(7, ge=1, le=60)
    cost_per_unit: float = Field(0, ge=0)


class IngredientPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    unit: str | None = Field(None, min_length=1, max_length=20)
    pack_size: float | None = Field(None, gt=0)
    lead_time_days: int | None = Field(None, ge=0, le=60)
    order_every_days: int | None = Field(None, ge=1, le=60)
    cost_per_unit: float | None = Field(None, ge=0)


class EventIn(BaseModel):
    kind: str = Field(pattern="^(count|delivery|waste)$")
    qty: float = Field(ge=0)
    day: date | None = None
    note: str = Field("", max_length=200)


class RecipeLine(BaseModel):
    ingredient_id: int
    qty: float = Field(ge=0)


@router.get("/inventory/plan")
def inventory_plan(request: Request):
    return clean(_plan(request))


@router.get("/ingredients")
def ingredients(request: Request):
    return clean(st(request).inventory.ingredients())


@router.post("/ingredients", status_code=201)
def add_ingredient(request: Request, body: IngredientIn):
    try:
        return clean(st(request).inventory.add_ingredient(body.model_dump()))
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise HTTPException(409, f"An ingredient called {body.name!r} already exists")
        raise


@router.put("/ingredients/{ing_id}")
def update_ingredient(request: Request, ing_id: int, body: IngredientPatch):
    try:
        return clean(st(request).inventory.update_ingredient(ing_id, body.model_dump(exclude_none=True)))
    except NotFound as exc:
        raise HTTPException(404, str(exc))


@router.delete("/ingredients/{ing_id}", status_code=204)
def delete_ingredient(request: Request, ing_id: int):
    try:
        st(request).inventory.delete_ingredient(ing_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc))


@router.get("/ingredients/{ing_id}/usage")
def ingredient_usage(request: Request, ing_id: int, days: int = Query(56, ge=7, le=365)):
    s = st(request)
    sd = data(request)
    try:
        s.inventory.ingredient(ing_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc))
    _, usage = actual_usage(s.inventory, sd.qty)
    status = sd.calendar["status"]
    hist = usage[ing_id].iloc[-days:] if ing_id in usage else pd.Series(dtype=float)
    p = next((i for i in _plan(request)["ingredients"] if i["id"] == ing_id), None)
    return clean({
        "history": [{"date": d, "qty": q if status[d] == "open" else None} for d, q in hist.items()],
        "plan": p,
        "events": s.inventory.events(ing_id, limit=50),
    })


@router.post("/ingredients/{ing_id}/events", status_code=201)
def add_event(request: Request, ing_id: int, body: EventIn):
    s = st(request)
    day = body.day or (s.sd.end if s.sd and not s.sd.empty else date.today())
    try:
        return clean(s.inventory.add_event(ing_id, body.kind, body.qty, day, body.note))
    except NotFound as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/events")
def events(request: Request, limit: int = Query(100, ge=1, le=1000)):
    return clean(st(request).inventory.events(limit=limit))


@router.delete("/events/{event_id}", status_code=204)
def delete_event(request: Request, event_id: int):
    st(request).inventory.delete_event(event_id)


@router.get("/recipes")
def recipes(request: Request):
    s = st(request)
    sd = s.sd
    rec = s.inventory.recipes()
    items = list(sd.items) if sd and not sd.empty else []
    names = items + sorted(k for k in rec if k not in items)
    return clean([
        {"item": i, "sold": i in items, "active": bool(sd and not sd.empty and i in sd.active_items), "lines": rec.get(i, [])}
        for i in names
    ])


@router.put("/recipes")
def set_recipe(request: Request, item: str, lines: list[RecipeLine]):
    inv = st(request).inventory
    known = {i["id"] for i in inv.ingredients()}
    bad = [l.ingredient_id for l in lines if l.ingredient_id not in known]
    if bad:
        raise HTTPException(400, f"Unknown ingredient id(s): {bad}")
    return clean(inv.set_recipe(item, [l.model_dump() for l in lines]))
