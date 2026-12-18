import hashlib
import hmac
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from .auth import current_user, device_for, router as auth_router, visible_devices
from .db import Alert, Device, Measure, User, get_db, init_db, utcnow
from .mobile import router as mobile_router

# Alert thresholds (P3: ~2.5 g; F1: extreme BPM) - tune after breadboard tests
ACC_ALERT_G = float(os.getenv("ACC_ALERT_G", 2.5))
BPM_HIGH = int(os.getenv("BPM_HIGH", 150))
BPM_LOW = int(os.getenv("BPM_LOW", 40))

app = FastAPI(title="MedAId API", version="0.2.0")

# Let the website (other origin/port) call the API. Restrict in production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(auth_router)
app.include_router(mobile_router)   # the other group's Android app, under /mobile (see mobile.py)


@app.on_event("startup")
def _startup():
    init_db()


# ---------- helpers ----------

def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def to_naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def authenticate_device(
    db: Session = Depends(get_db),
    x_device_id: str = Header(..., description="e.g. bracelet-01"),
    x_device_token: str = Header(...),
) -> Device:
    dev = db.scalar(select(Device).where(Device.device_uid == x_device_id))
    if not dev or not hmac.compare_digest(dev.token_hash, hash_token(x_device_token)):
        raise HTTPException(401, "Invalid device credentials")
    return dev


# ---------- schemas ----------

class MeasureIn(BaseModel):
    """Matches the payload in the technical outline (section 5.3)."""
    device: str | None = None          # optional, header is authoritative
    t: datetime
    bpm: int | None = Field(None, ge=0, le=250)
    angle: float | None = Field(None, ge=-360, le=360)
    acc: float | None = Field(None, ge=0, le=16)   # MPU6050 max range ±16 g
    alerte: bool = False

    @field_validator("t")
    @classmethod
    def not_in_future(cls, v: datetime):
        if to_naive_utc(v) > utcnow() + timedelta(minutes=5):
            raise ValueError("timestamp is in the future (check ESP32 NTP sync)")
        return v


class MeasureOut(BaseModel):
    t: datetime
    bpm: int | None
    angle: float | None
    acc: float | None
    alerte: bool


class AlertOut(BaseModel):
    id: int
    type: str
    value: float | None
    t: datetime
    acknowledged: bool


# ---------- device -> server ----------

@app.post("/api/v1/measures", status_code=201)
def ingest(
    payload: MeasureIn | list[MeasureIn],
    dev: Device = Depends(authenticate_device),
    db: Session = Depends(get_db),
):
    """Receive one measure or a batch (recommended: ESP32 buffers ~1 s of data)."""
    items = payload if isinstance(payload, list) else [payload]
    if len(items) > 500:
        raise HTTPException(413, "Batch too large (max 500)")

    alerts_created = 0
    for m in items:
        row = Measure(device_id=dev.id, t=to_naive_utc(m.t), bpm=m.bpm,
                      angle=m.angle, acc=m.acc, alerte=m.alerte)
        db.add(row)
        db.flush()  # get row.id

        # Server-side checks, so alerts work even if the firmware misses one
        triggers = []
        if m.acc is not None and m.acc >= ACC_ALERT_G:
            triggers.append(("acc", m.acc))
        if m.bpm is not None and m.bpm > BPM_HIGH:
            triggers.append(("bpm_high", m.bpm))
        if m.bpm is not None and 0 < m.bpm < BPM_LOW:
            triggers.append(("bpm_low", m.bpm))
        if m.alerte and not triggers:
            triggers.append(("device", None))
        for typ, val in triggers:
            db.add(Alert(device_id=dev.id, measure_id=row.id, type=typ, value=val, t=row.t))
            alerts_created += 1

    db.commit()
    return {"stored": len(items), "alerts": alerts_created}


# ---------- website -> server (read) ----------
# Every route below needs a signed-in user who may see this bracelet (see auth.py):
# its wearer, or a caregiver the wearer gave access to. Otherwise: 401 / 404.

@app.get("/api/v1/devices/{uid}/measures", response_model=list[MeasureOut])
def list_measures(
    uid: str,
    since: datetime | None = Query(None, description="default: last 1 h"),
    until: datetime | None = None,
    limit: int = Query(2000, le=10000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    dev = device_for(db, user, uid)
    since = to_naive_utc(since) if since else utcnow() - timedelta(hours=1)
    q = select(Measure).where(Measure.device_id == dev.id, Measure.t >= since)
    if until:
        q = q.where(Measure.t <= to_naive_utc(until))
    q = q.order_by(Measure.t.desc()).limit(limit)
    return list(reversed(db.scalars(q).all()))  # oldest -> newest for charts


@app.get("/api/v1/devices/{uid}/latest", response_model=MeasureOut | None)
def latest(uid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    dev = device_for(db, user, uid)
    return db.scalar(select(Measure).where(Measure.device_id == dev.id)
                     .order_by(Measure.t.desc()).limit(1))


@app.get("/api/v1/devices/{uid}/series")
def series(
    uid: str,
    since: datetime | None = Query(None, description="default: 1 h before `until`"),
    until: datetime | None = Query(None, description="default: now"),
    points: int = Query(900, ge=10, le=5000, description="max points returned"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Time series for the site's charts, grouped into equal time buckets so that
    any range (15 min ... 7 days) returns at most `points` points.
    Per bucket: BPM avg/min/max, peak acc (falls), mean angle."""
    dev = device_for(db, user, uid)
    until_n = to_naive_utc(until) if until else utcnow()
    since_n = to_naive_utc(since) if since else until_n - timedelta(hours=1)
    if since_n >= until_n:
        raise HTTPException(422, "`since` must be before `until`")
    bucket_s = max(1, math.ceil((until_n - since_n).total_seconds() / points))

    rows = db.execute(
        select(Measure.t, Measure.bpm, Measure.acc, Measure.angle)
        .where(Measure.device_id == dev.id, Measure.t >= since_n, Measure.t <= until_n)
        .order_by(Measure.t)
    ).all()

    buckets: dict[int, dict] = {}
    for t, bpm, acc, angle in rows:
        k = int((t - since_n).total_seconds() // bucket_s)
        b = buckets.setdefault(k, {"n": 0, "bpm": [], "acc": None, "angle_sum": 0.0, "angle_n": 0})
        b["n"] += 1
        if bpm:  # None or 0 = no finger on the sensor
            b["bpm"].append(bpm)
        if acc is not None:
            b["acc"] = acc if b["acc"] is None else max(b["acc"], acc)
        if angle is not None:
            b["angle_sum"] += angle
            b["angle_n"] += 1

    def iso(dt: datetime) -> str:
        return dt.isoformat(timespec="seconds") + "Z"

    out = []
    for k in sorted(buckets):
        b = buckets[k]
        out.append({
            "t": iso(since_n + timedelta(seconds=k * bucket_s)),
            "n": b["n"],
            "bpm_avg": round(sum(b["bpm"]) / len(b["bpm"]), 1) if b["bpm"] else None,
            "bpm_min": min(b["bpm"]) if b["bpm"] else None,
            "bpm_max": max(b["bpm"]) if b["bpm"] else None,
            "acc_max": b["acc"],
            "angle_avg": round(b["angle_sum"] / b["angle_n"], 1) if b["angle_n"] else None,
        })

    all_bpm = [bpm for _, bpm, _, _ in rows if bpm]
    all_acc = [acc for _, _, acc, _ in rows if acc is not None]
    return {
        "since": iso(since_n), "until": iso(until_n), "bucket_s": bucket_s,
        "summary": {
            "count": len(rows),
            "bpm_avg": round(sum(all_bpm) / len(all_bpm), 1) if all_bpm else None,
            "bpm_min": min(all_bpm) if all_bpm else None,
            "bpm_max": max(all_bpm) if all_bpm else None,
            "acc_max": max(all_acc) if all_acc else None,
        },
        "points": out,
    }


@app.get("/api/v1/devices/{uid}/stats")
def stats(uid: str, hours: int = Query(24, le=24 * 30), user: User = Depends(current_user),
          db: Session = Depends(get_db)):
    dev = device_for(db, user, uid)
    since = utcnow() - timedelta(hours=hours)
    r = db.execute(
        select(func.count(Measure.id), func.avg(Measure.bpm), func.min(Measure.bpm),
               func.max(Measure.bpm), func.max(Measure.acc))
        .where(Measure.device_id == dev.id, Measure.t >= since)
    ).one()
    n_alerts = db.scalar(select(func.count(Alert.id))
                         .where(Alert.device_id == dev.id, Alert.t >= since))
    return {"hours": hours, "count": r[0],
            "bpm_avg": round(r[1], 1) if r[1] is not None else None,
            "bpm_min": r[2], "bpm_max": r[3], "acc_max": r[4], "alerts": n_alerts}


@app.get("/api/v1/devices/{uid}/alerts", response_model=list[AlertOut])
def list_alerts(uid: str, only_open: bool = False, since: datetime | None = None,
                limit: int = Query(100, le=1000), user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    dev = device_for(db, user, uid)
    q = select(Alert).where(Alert.device_id == dev.id)
    if since:
        q = q.where(Alert.t >= to_naive_utc(since))
    if only_open:
        q = q.where(Alert.acknowledged.is_(False))
    return db.scalars(q.order_by(Alert.t.desc()).limit(limit)).all()


@app.post("/api/v1/alerts/{alert_id}/ack")
def ack_alert(alert_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = db.get(Alert, alert_id)
    if not a or not db.scalar(visible_devices(user).where(Device.id == a.device_id)):
        raise HTTPException(404, "Alert not found")
    a.acknowledged = True
    db.commit()
    return {"ok": True}


@app.get("/health")
def health():
    return {"status": "ok"}


# ---------- website ----------
# Serves ../site (index.html, app.js, style.css) at http://<host>:8000/
# Mounted last so /api, /docs and /health keep priority.
SITE_DIR = Path(__file__).resolve().parent.parent / "site"
if SITE_DIR.is_dir():
    app.mount("/", StaticFiles(directory=SITE_DIR, html=True), name="site")
