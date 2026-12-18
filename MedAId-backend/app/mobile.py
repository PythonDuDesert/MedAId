"""API for the other group's Android app (Flutter "medaid_gateway", MedAid-app-ble-debug.apk).

That app was written for its own server. This module answers the requests it makes,
with the same paths and JSON, on top of our database. It is served under /mobile, so the
app must be built with:

    flutter build apk --dart-define=MEDAID_API_URL=http://<PC IPv4>:8000/mobile

How their words map onto ours:
  patient            = our "user" role (wears a bracelet)
  caregiver          = our "caregiver" role; following a patient = a row in `consents`
  admin              = our "admin" role (manages; sees no health data)
  hospital_staff     = not supported (hospital screens get empty lists)
  bracelet           = a row in `devices` owned by the patient
  reading            = a row in `measures` (+ `positions` when the phone sends its location)

Sign-in uses bearer tokens: a 1 h access token (stored hashed in `sessions`, like the
website's cookie) and a 30-day refresh token that works once (stored hashed in
`refresh_tokens`).

Values our own watch does not measure (SpO2, temperature, and BPM when no finger is on the
sensor) are returned as null.
"""
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .auth import (_DUMMY_HASH, _fails, _record_fail, _too_many, check_password_rules, grant,
                   hash_password, normalize_email, sha256, verify_password)
from .db import (Alert, AlertEvent, Consent, Device, Invite, Measure, Position, Profile,
                 RefreshToken, User, UserSession, get_db, utcnow)

router = APIRouter(prefix="/mobile", tags=["mobile app"])

ACCESS_MINUTES = int(os.getenv("MOBILE_ACCESS_MINUTES", 60))
REFRESH_DAYS = int(os.getenv("MOBILE_REFRESH_DAYS", 30))
ALLOW_REGISTRATION = os.getenv("ALLOW_REGISTRATION", "1") not in ("0", "false", "no")
ACC_ALERT_G = float(os.getenv("ACC_ALERT_G", 2.5))
BPM_HIGH = int(os.getenv("BPM_HIGH", 150))
BPM_LOW = int(os.getenv("BPM_LOW", 40))
SPO2_LOW = int(os.getenv("SPO2_LOW", 91))

COUNTDOWN_S = 10            # the app's "Are you OK?" screen lasts at most 10 s
LIVE_WINDOW = timedelta(minutes=2)       # older red readings (offline queue) skip the countdown
REPEAT_WINDOW = timedelta(minutes=2)     # same alert code again within this: not a new alert
TECH_REPEAT_WINDOW = timedelta(minutes=30)
ESCALATE_AFTER = timedelta(minutes=5)
INVITE_HOURS = 24
HISTORY_DAYS = 7
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I

ROLE_OUT = {"user": "patient", "caregiver": "caregiver", "admin": "admin"}
ROLE_IN = {"patient": "user", "caregiver": "caregiver"}

# Our alert kinds -> the app's codes and colours
CODE_OF_TYPE = {"acc": "POSSIBLE_FALL", "bpm_high": "HIGH_HEART_RATE", "bpm_low": "LOW_HEART_RATE",
                "spo2_low": "LOW_SPO2", "battery": "LOW_BATTERY", "signal": "ADJUST_BRACELET",
                "device": "EARLY_WARNING", "ai": "EARLY_WARNING"}
RED_TYPES = {"acc", "bpm_high", "bpm_low", "spo2_low"}
TECH_TYPES = {"battery", "signal"}
CLOSED = ("cancelled", "resolved")

NOT_SUPPORTED = "Hospitals are not supported by this server."


# ---------- small helpers ----------

def iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.isoformat(timespec="seconds") + "Z"


def naive_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def display_name(u: User) -> str:
    return u.name or u.email.split("@")[0]


def level_of(a: Alert) -> str:
    return a.level or ("red" if a.type in RED_TYPES else "technical" if a.type in TECH_TYPES else "yellow")


def code_of(a: Alert) -> str:
    return a.code or CODE_OF_TYPE.get(a.type, a.type.upper())


def message_of(code: str, value: float | None) -> str:
    v = None if value is None else round(value)
    return {
        "HIGH_HEART_RATE": f"Heart rate {v} bpm.",
        "LOW_HEART_RATE": f"Heart rate {v} bpm.",
        "LOW_SPO2": f"Blood oxygen {v} %.",
        "POSSIBLE_FALL": "Fall-like movement" + (f" ({value:.1f} g)." if value else "."),
        "LOW_BATTERY": f"Bracelet battery at {v} %.",
        "BATTERY_CRITICAL": f"Bracelet battery at {v} %.",
        "ADJUST_BRACELET": "The sensor signal is weak: adjust the bracelet.",
        "EARLY_WARNING": "The bracelet raised an alert.",
    }.get(code, code)


def event(db: Session, alert: Alert, detail: str, at: datetime | None = None):
    db.add(AlertEvent(alert_id=alert.id, at=at or utcnow(), detail=detail))


# ---------- sign-in (bearer tokens) ----------

_bearer = HTTPBearer(auto_error=False)


def app_user(creds: HTTPAuthorizationCredentials | None = Depends(_bearer), db: Session = Depends(get_db)) -> User:
    if creds:
        user = db.scalar(
            select(User).join(UserSession, UserSession.user_id == User.id)
            .where(UserSession.token_hash == sha256(creds.credentials), UserSession.expires_at > utcnow())
        )
        if user and user.active:
            return user
    raise HTTPException(401, "Your session has ended. Sign in again.", headers={"WWW-Authenticate": "Bearer"})


def require(user: User, role: str, what: str):
    if user.role != role:
        raise HTTPException(403, f"Only a {ROLE_OUT[role]} account can {what}.")


def user_out(db: Session, u: User) -> dict:
    uids = db.scalars(select(Device.device_uid).where(Device.owner_id == u.id).order_by(Device.device_uid)).all()
    return {"id": str(u.id), "email": u.email, "display_name": display_name(u), "role": ROLE_OUT[u.role],
            "patient_id": str(u.id) if u.role == "user" else None, "bracelet_ids": list(uids)}


def issue_tokens(db: Session, u: User) -> dict:
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = utcnow()
    db.execute(delete(UserSession).where(UserSession.expires_at <= now))
    db.execute(delete(RefreshToken).where(RefreshToken.expires_at <= now))
    db.add(UserSession(token_hash=sha256(access), user_id=u.id, expires_at=now + timedelta(minutes=ACCESS_MINUTES)))
    db.add(RefreshToken(token_hash=sha256(refresh), user_id=u.id, expires_at=now + timedelta(days=REFRESH_DAYS)))
    db.commit()
    return {"access_token": access, "refresh_token": refresh, "token_type": "bearer", "user": user_out(db, u)}


class LoginIn(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(max_length=200)


class RegisterIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=100)
    email: str
    password: str
    role: Literal["patient", "caregiver"]

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return normalize_email(v)

    @field_validator("password")
    @classmethod
    def _pw(cls, v):
        return check_password_rules(v)


class RefreshIn(BaseModel):
    refresh_token: str = Field(max_length=200)


@router.post("/auth/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    key = request.client.host if request.client else "?"
    if _too_many(email, key):
        raise HTTPException(429, "Too many failed attempts. Try again in 15 minutes.")
    u = db.scalar(select(User).where(User.email == email))
    ok = verify_password(body.password, u.password_hash if u else _DUMMY_HASH)
    if not (u and ok and u.active):
        _record_fail(email, key)
        raise HTTPException(401, "Incorrect email or password.")
    _fails.pop("e:" + email, None)
    return issue_tokens(db, u)


@router.post("/auth/register", status_code=201)
def register(body: RegisterIn, db: Session = Depends(get_db)):
    if not ALLOW_REGISTRATION:
        raise HTTPException(403, "Registration is closed. Ask an administrator for an account.")
    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(409, "An account with this email already exists.")
    u = User(email=body.email, name=body.display_name.strip(), role=ROLE_IN[body.role],
             password_hash=hash_password(body.password), active=True)
    db.add(u)
    db.commit()
    return issue_tokens(db, u)


@router.post("/auth/refresh")
def refresh(body: RefreshIn, db: Session = Depends(get_db)):
    rt = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == sha256(body.refresh_token)))
    if not rt or rt.expires_at <= utcnow():
        raise HTTPException(401, "Your session has ended. Sign in again.")
    if rt.used_at is not None:
        # A refresh token used twice may have been copied: end every app session of this account.
        db.execute(delete(RefreshToken).where(RefreshToken.user_id == rt.user_id))
        db.commit()
        raise HTTPException(401, "Your session has ended. Sign in again.")
    u = db.get(User, rt.user_id)
    if not u or not u.active:
        raise HTTPException(401, "Your session has ended. Sign in again.")
    rt.used_at = utcnow()
    return issue_tokens(db, u)


@router.post("/auth/logout")
def logout(body: RefreshIn, creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
           db: Session = Depends(get_db)):
    db.execute(delete(RefreshToken).where(RefreshToken.token_hash == sha256(body.refresh_token)))
    if creds:
        db.execute(delete(UserSession).where(UserSession.token_hash == sha256(creds.credentials)))
    db.commit()
    return {"ok": True}


# ---------- who may see whom ----------

def visible_patients(db: Session, u: User) -> list[User]:
    if u.role == "user":
        return [u]
    if u.role == "caregiver":
        return list(db.scalars(
            select(User).join(Consent, Consent.user_id == User.id)
            .where(Consent.caregiver_id == u.id, Consent.revoked_at.is_(None), User.active.is_(True))
            .order_by(User.name)))
    return []


def patient_for(db: Session, u: User, patient_id: str) -> User:
    for p in visible_patients(db, u):
        if str(p.id) == patient_id:
            return p
    raise HTTPException(404, "Patient not found, or you no longer follow them.")


def device_ids_of(db: Session, patient: User) -> list[int]:
    return list(db.scalars(select(Device.id).where(Device.owner_id == patient.id)))


# ---------- alert life cycle ----------
# red reading -> "countdown" (10 s for the patient to answer "I'm OK")
#   "I'm OK"         -> "cancelled"
#   "Send help now"  -> "sent"
#   no answer        -> "sent" (carers see it), then "escalated" after 5 min without acknowledgement
# yellow / technical alerts start as "sent". Our watch's alerts have no status: read as "sent".

def settle(db: Session, alerts: list[Alert]):
    """Moves alerts forward in time; called whenever alerts are read."""
    now, changed = utcnow(), False
    for a in alerts:
        if a.status == "countdown" and a.deadline_at and a.deadline_at <= now:
            a.status = "sent"
            event(db, a, "No answer in time: carers alerted.", a.deadline_at)
            changed = True
        start = a.deadline_at or a.t
        if (a.status == "sent" and level_of(a) == "red" and not a.acknowledged and not a.escalated
                and start + ESCALATE_AFTER <= now):
            a.escalated = True
            event(db, a, "Nobody acknowledged it for 5 minutes: escalated.", start + ESCALATE_AFTER)
            changed = True
    if changed:
        db.commit()


def alert_out(a: Alert, owner: User) -> dict:
    code, level = code_of(a), level_of(a)
    return {"id": a.id, "patient_id": str(owner.id), "patient_name": display_name(owner), "code": code,
            "message": message_of(code, a.value), "severity": "high_demo" if level == "red" else "review",
            "acknowledged": a.acknowledged, "created_at": iso(a.t), "level": level,
            "status": a.status or "sent", "deadline_at": iso(a.deadline_at), "escalated": a.escalated,
            "location_origin": a.location_origin}


def alerts_of(db: Session, patients: list[User], since: datetime | None = None, limit: int = 200):
    owners = {p.id: p for p in patients}
    if not owners:
        return []
    q = (select(Alert, Device.owner_id).join(Device, Device.id == Alert.device_id)
         .where(Device.owner_id.in_(list(owners))).order_by(Alert.t.desc()).limit(limit))
    if since:
        q = q.where(Alert.t >= since)
    rows = db.execute(q).all()
    settle(db, [a for a, _ in rows])
    return [(a, owners[o]) for a, o in rows]


def own_alert(db: Session, patient: User, alert_id: int) -> Alert:
    a = db.get(Alert, alert_id)
    if not a or db.scalar(select(Device.owner_id).where(Device.id == a.device_id)) != patient.id:
        raise HTTPException(404, "Alert not found.")
    return a


@router.get("/alerts")
def list_alerts(u: User = Depends(app_user), db: Session = Depends(get_db)):
    since = utcnow() - timedelta(days=HISTORY_DAYS)
    return [alert_out(a, owner) for a, owner in alerts_of(db, visible_patients(db, u), since)]


@router.post("/patients/{patient_id}/alerts/{alert_id}/acknowledge")
def acknowledge(patient_id: str, alert_id: int, u: User = Depends(app_user), db: Session = Depends(get_db)):
    a = own_alert(db, patient_for(db, u, patient_id), alert_id)
    if not a.acknowledged:
        a.acknowledged = True
        event(db, a, f"Acknowledged by {display_name(u)}.")
        db.commit()
    return {"ok": True}


@router.get("/patients/{patient_id}/alerts/{alert_id}/timeline")
def timeline(patient_id: str, alert_id: int, u: User = Depends(app_user), db: Session = Depends(get_db)):
    a = own_alert(db, patient_for(db, u, patient_id), alert_id)
    settle(db, [a])
    # In the order things happened here (the phone's clock may differ from the server's)
    events = db.scalars(select(AlertEvent).where(AlertEvent.alert_id == a.id).order_by(AlertEvent.id))
    return [{"at": iso(a.t), "detail": f"Raised: {message_of(code_of(a), a.value)}"}] + \
        [{"at": iso(e.at), "detail": e.detail} for e in events]


class AnswerIn(BaseModel):
    answer: Literal["ok", "help"]


@router.post("/me/alerts/{alert_id}/answer")
def answer(alert_id: int, body: AnswerIn, u: User = Depends(app_user), db: Session = Depends(get_db)):
    require(u, "user", "answer an alert")
    target = own_alert(db, u, alert_id)
    settle(db, [target])
    waiting = db.scalars(select(Alert).join(Device, Device.id == Alert.device_id)
                         .where(Device.owner_id == u.id, Alert.status.in_(("countdown", "watching")))).all()
    if body.answer == "ok":
        for a in set(waiting) | {target}:
            if a.status in ("countdown", "watching"):
                a.status = "cancelled"
            elif a.status in (None, "sent"):
                a.status = "answered"
            else:
                continue
            event(db, a, "The patient answered: I'm OK.")
    else:
        for a in set(waiting) | {target}:
            if a.status not in CLOSED:
                a.status = "sent"
                event(db, a, "The patient asked for help.")
    db.commit()
    return {"ok": True}


# ---------- readings ----------

class Reading(BaseModel):
    patient_id: str | None = None
    device_id: str | None = Field(None, max_length=64)
    observed_at: datetime
    heart_rate_bpm: float | None = Field(None, ge=0, le=250)
    spo2_pct: float | None = Field(None, ge=0, le=100)
    temperature_c: float | None = Field(None, ge=20, le=45)
    activity: Literal["still", "rest", "light", "intense"] | None = None
    asleep: bool = False
    fall_suspected: bool = False
    signal_quality: float | None = Field(None, ge=0, le=100)
    battery_pct: float | None = Field(None, ge=0, le=100)
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)
    location_accuracy_m: float | None = Field(None, ge=0, le=100_000)
    location_source: str | None = Field(None, max_length=32)
    synthetic: bool = False

    @field_validator("observed_at")
    @classmethod
    def _not_future(cls, v):
        if naive_utc(v) > utcnow() + timedelta(minutes=5):
            raise ValueError("observed_at is in the future (check the phone's clock)")
        return v


class Batch(BaseModel):
    measurements: list[Reading] = Field(max_length=500)


def phone_device(db: Session, u: User) -> Device:
    """Readings sent without a bracelet id go to a per-patient "phone" bracelet."""
    uid = f"phone-{u.id}"
    dev = db.scalar(select(Device).where(Device.device_uid == uid))
    if not dev:
        dev = Device(device_uid=uid, label="This phone", owner_id=u.id, token_hash=sha256(secrets.token_urlsafe(24)))
        db.add(dev)
        db.flush()
    return dev


def triggers(r: Reading) -> list[tuple[str, str, float | None]]:
    """(our alert kind, the app's code, value) raised by one reading."""
    out = []
    hr, spo2 = r.heart_rate_bpm, r.spo2_pct
    if r.signal_quality is None or r.signal_quality >= 50:
        if hr and hr > BPM_HIGH and r.activity != "intense":
            out.append(("bpm_high", "HIGH_HEART_RATE", hr))
        if hr and 0 < hr < BPM_LOW and not r.asleep:
            out.append(("bpm_low", "LOW_HEART_RATE", hr))
        if spo2 and spo2 <= SPO2_LOW:
            out.append(("spo2_low", "LOW_SPO2", spo2))
    else:
        out.append(("signal", "ADJUST_BRACELET", r.signal_quality))
    if r.fall_suspected:
        out.append(("acc", "POSSIBLE_FALL", None))
    if r.battery_pct is not None and r.battery_pct <= 5:
        out.append(("battery", "BATTERY_CRITICAL", r.battery_pct))
    elif r.battery_pct is not None and r.battery_pct <= 15:
        out.append(("battery", "LOW_BATTERY", r.battery_pct))
    return out


def store(db: Session, u: User, r: Reading, devices: dict[str, Device]) -> list[str]:
    if r.patient_id is not None and r.patient_id != str(u.id):
        raise HTTPException(403, "This reading belongs to another patient.")
    if r.device_id:
        dev = devices.get(r.device_id)
        if not dev:
            raise HTTPException(403, f"The bracelet {r.device_id} is not linked to your account.")
    else:
        dev = phone_device(db, u)
    t = naive_utc(r.observed_at)
    rnd = lambda x: None if x is None else round(x)   # noqa: E731
    m = Measure(device_id=dev.id, t=t, bpm=rnd(r.heart_rate_bpm) or None, spo2=rnd(r.spo2_pct) or None,
                temperature=r.temperature_c, activity=r.activity, asleep=r.asleep, alerte=r.fall_suspected,
                signal_quality=rnd(r.signal_quality), battery=rnd(r.battery_pct), synthetic=r.synthetic)
    db.add(m)
    db.flush()
    has_place = r.latitude is not None and r.longitude is not None
    if has_place:
        db.add(Position(user_id=u.id, measure_id=m.id, t=t, latitude=r.latitude, longitude=r.longitude,
                        accuracy_m=r.location_accuracy_m, source=r.location_source or "phone_gps"))

    raised = []
    now = utcnow()
    for kind, code, value in triggers(r):
        window = TECH_REPEAT_WINDOW if kind in TECH_TYPES else REPEAT_WINDOW
        repeat = db.scalar(select(Alert.id).join(Device, Device.id == Alert.device_id)
                           .where(Device.owner_id == u.id, Alert.code == code, Alert.t >= t - window,
                                  Alert.t <= t + window).limit(1))
        if repeat:
            continue
        red = kind in RED_TYPES
        live = red and t >= now - LIVE_WINDOW
        if has_place:
            origin = "current"
        elif db.scalar(select(Position.id).where(Position.user_id == u.id).limit(1)):
            origin = "last_known"
        elif db.scalar(select(Profile.home_latitude).where(Profile.user_id == u.id)) is not None:
            origin = "home"
        else:
            origin = None
        a = Alert(device_id=dev.id, measure_id=m.id, type=kind, value=value, t=t, code=code,
                  level="red" if red else "technical" if kind in TECH_TYPES else "yellow",
                  status="countdown" if live else "sent",
                  deadline_at=now + timedelta(seconds=COUNTDOWN_S) if live else None,
                  location_origin=origin if red else None)
        db.add(a)
        db.flush()
        if live:
            event(db, a, f"Countdown started: {COUNTDOWN_S} s for the patient to answer.", now)
        elif red:
            event(db, a, "Received late (kept on the phone while offline): carers alerted.", now)
        raised.append(code)
    return raised


def my_devices(db: Session, u: User) -> dict[str, Device]:
    return {d.device_uid: d for d in db.scalars(select(Device).where(Device.owner_id == u.id))}


@router.post("/measurements", status_code=201)
def send_reading(r: Reading, u: User = Depends(app_user), db: Session = Depends(get_db)):
    require(u, "user", "send readings")
    codes = store(db, u, r, my_devices(db, u))
    db.commit()
    return {"stored": 1, "alert_codes": codes}


@router.post("/measurements/batch", status_code=201)
def send_batch(body: Batch, u: User = Depends(app_user), db: Session = Depends(get_db)):
    require(u, "user", "send readings")
    devices, codes = my_devices(db, u), []
    for r in sorted(body.measurements, key=lambda x: naive_utc(x.observed_at)):
        codes += [c for c in store(db, u, r, devices) if c not in codes]
    db.commit()
    return {"stored": len(body.measurements), "alert_codes": codes}


@router.delete("/me/test-data")
def clear_test_data(u: User = Depends(app_user), db: Session = Depends(get_db)):
    """Removes this patient's readings marked synthetic (the app marks all of its own)."""
    require(u, "user", "clear test data")
    devs = device_ids_of(db, u)
    ms = select(Measure.id).where(Measure.device_id.in_(devs), Measure.synthetic.is_(True))
    alerts = select(Alert.id).where(Alert.measure_id.in_(ms))
    # SQLite does not apply ON DELETE CASCADE unless asked to: delete children first.
    db.execute(delete(AlertEvent).where(AlertEvent.alert_id.in_(alerts)))
    db.execute(delete(Alert).where(Alert.id.in_(alerts)))
    db.execute(delete(Position).where(Position.measure_id.in_(ms)))
    n = db.execute(delete(Measure).where(Measure.id.in_(ms))).rowcount
    db.commit()
    return {"deleted": n}


def vitals_out(m: Measure) -> dict:
    return {"observed_at": iso(m.t), "heart_rate_bpm": m.bpm or None, "spo2_pct": m.spo2,
            "temperature_c": m.temperature,
            "fall_suspected": bool(m.alerte) or (m.acc is not None and m.acc >= ACC_ALERT_G)}


@router.get("/patients/{patient_id}/measurements")
def history(patient_id: str, limit: int = Query(50, ge=1, le=500), u: User = Depends(app_user),
            db: Session = Depends(get_db)):
    p = patient_for(db, u, patient_id)
    rows = db.scalars(select(Measure).where(Measure.device_id.in_(device_ids_of(db, p)))
                      .order_by(Measure.t.desc()).limit(limit))
    return [vitals_out(m) for m in rows]


@router.get("/patients/summary")
def summary(u: User = Depends(app_user), db: Session = Depends(get_db)):
    out = []
    since = utcnow() - timedelta(days=HISTORY_DAYS)
    for p in visible_patients(db, u):
        devs = device_ids_of(db, p)
        latest = db.scalar(select(Measure).where(Measure.device_id.in_(devs)).order_by(Measure.t.desc()).limit(1))
        pending = db.scalar(select(func.count(Alert.id)).where(
            Alert.device_id.in_(devs), Alert.t >= since, Alert.acknowledged.is_(False),
            (Alert.status.is_(None)) | (Alert.status.notin_(CLOSED))))
        pos = db.scalar(select(Position).where(Position.user_id == p.id).order_by(Position.t.desc()).limit(1))
        out.append({
            "id": str(p.id), "display_name": display_name(p), "pending_alerts": pending,
            "latest": vitals_out(latest) if latest else None,
            "location": None if not pos else {"latitude": pos.latitude, "longitude": pos.longitude,
                                              "accuracy_m": pos.accuracy_m, "source": pos.source,
                                              "observed_at": iso(pos.t)},
        })
    return out


# ---------- patient: bracelets, caregivers, invites, profile ----------

class BraceletIn(BaseModel):
    label: str = Field(min_length=1, max_length=100)


@router.get("/me/bracelets")
def bracelets(u: User = Depends(app_user), db: Session = Depends(get_db)):
    devs = db.scalars(select(Device).where(Device.owner_id == u.id).order_by(Device.created_at))
    return [{"id": d.device_uid, "label": d.label or d.device_uid} for d in devs]


@router.post("/me/bracelets", status_code=201)
def add_bracelet(body: BraceletIn, u: User = Depends(app_user), db: Session = Depends(get_db)):
    require(u, "user", "add a bracelet")
    while True:
        uid = f"app-{secrets.token_hex(3)}"
        if not db.scalar(select(Device.id).where(Device.device_uid == uid)):
            break
    # Bracelets added in the app send through the phone. If one should ever post directly
    # (like our watch), an admin creates its token with "Nouveau jeton" on the website.
    db.add(Device(device_uid=uid, label=body.label.strip(), owner_id=u.id,
                  token_hash=sha256(secrets.token_urlsafe(24))))
    db.commit()
    return {"id": uid, "label": body.label.strip()}


@router.delete("/me/bracelets/{bracelet_id}")
def remove_bracelet(bracelet_id: str, u: User = Depends(app_user), db: Session = Depends(get_db)):
    """Detaches the bracelet from the account. Its past readings are kept."""
    n = db.execute(update(Device).where(Device.device_uid == bracelet_id, Device.owner_id == u.id)
                   .values(owner_id=None)).rowcount
    db.commit()
    if not n:
        raise HTTPException(404, "Bracelet not found.")
    return {"ok": True}


@router.get("/me/caregivers")
def caregivers(u: User = Depends(app_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(User).join(Consent, Consent.caregiver_id == User.id)
                      .where(Consent.user_id == u.id, Consent.revoked_at.is_(None)).order_by(User.name))
    return [{"user_id": str(c.id), "display_name": display_name(c), "email": c.email} for c in rows]


@router.delete("/me/caregivers/{user_id}")
def remove_caregiver(user_id: str, u: User = Depends(app_user), db: Session = Depends(get_db)):
    n = 0
    if user_id.isdigit():
        n = db.execute(update(Consent).where(Consent.user_id == u.id, Consent.caregiver_id == int(user_id),
                                             Consent.revoked_at.is_(None)).values(revoked_at=utcnow())).rowcount
    db.commit()
    if not n:
        raise HTTPException(404, "This person does not follow you.")
    return {"ok": True}


@router.post("/me/invite", status_code=201)
def invite(u: User = Depends(app_user), db: Session = Depends(get_db)):
    require(u, "user", "create an invite code")
    code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(8))
    expires = utcnow() + timedelta(hours=INVITE_HOURS)
    db.add(Invite(code_hash=sha256(code), user_id=u.id, expires_at=expires))
    db.commit()
    return {"code": code, "expires_at": iso(expires)}


class FollowIn(BaseModel):
    code: str = Field(max_length=32)


@router.post("/me/follow", status_code=201)
def follow(body: FollowIn, u: User = Depends(app_user), db: Session = Depends(get_db)):
    require(u, "caregiver", "follow a patient")
    key = f"follow:{u.id}"
    if _too_many(key, key):
        raise HTTPException(429, "Too many wrong codes. Try again in 15 minutes.")
    code = "".join(body.code.split()).upper()
    inv = db.scalar(select(Invite).where(Invite.code_hash == sha256(code), Invite.used_at.is_(None),
                                         Invite.expires_at > utcnow()))
    patient = db.get(User, inv.user_id) if inv else None
    if not patient or not patient.active or patient.role != "user":
        _record_fail(key, key)
        raise HTTPException(404, "This invite code is not valid or has expired.")
    grant(db, patient, u)          # 409 if they already follow this patient
    inv.used_at = utcnow()
    db.commit()
    return {"ok": True, "patient_id": str(patient.id)}


@router.delete("/me/follow/{patient_id}")
def unfollow(patient_id: str, u: User = Depends(app_user), db: Session = Depends(get_db)):
    n = 0
    if patient_id.isdigit():
        n = db.execute(update(Consent).where(Consent.user_id == int(patient_id), Consent.caregiver_id == u.id,
                                             Consent.revoked_at.is_(None)).values(revoked_at=utcnow())).rowcount
    db.commit()
    if not n:
        raise HTTPException(404, "You do not follow this patient.")
    return {"ok": True}


class ProfileIn(BaseModel):
    location_choice: Literal["unset", "allowed", "refused"] = "unset"
    home_address: str | None = Field(None, max_length=255)
    home_latitude: float | None = Field(None, ge=-90, le=90)
    home_longitude: float | None = Field(None, ge=-180, le=180)
    carer_phone: str | None = Field(None, max_length=32, pattern=r"^[0-9 +().\-]*$")
    second_phone: str | None = Field(None, max_length=32, pattern=r"^[0-9 +().\-]*$")


def profile_out(p: Profile | None) -> dict:
    if not p:
        return ProfileIn().model_dump()
    return {k: getattr(p, k) for k in ProfileIn.model_fields}


@router.get("/me/profile")
def get_profile(u: User = Depends(app_user), db: Session = Depends(get_db)):
    return profile_out(db.get(Profile, u.id))


@router.put("/me/profile")
def put_profile(body: ProfileIn, u: User = Depends(app_user), db: Session = Depends(get_db)):
    require(u, "user", "save emergency settings")
    p = db.get(Profile, u.id) or Profile(user_id=u.id)
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    db.merge(p)
    db.commit()
    return profile_out(db.get(Profile, u.id))


# ---------- hospital screens: not part of our project ----------

@router.get("/hospital/notices")
def notices(u: User = Depends(app_user)):
    return []


@router.post("/hospital/notices/{notice_id}/acknowledge")
def acknowledge_notice(notice_id: int, u: User = Depends(app_user)):
    raise HTTPException(404, NOT_SUPPORTED)


@router.get("/admin/hospitals")
def hospitals(u: User = Depends(app_user)):
    require(u, "admin", "list hospitals")
    return []


@router.post("/admin/hospitals")
def add_hospital(u: User = Depends(app_user)):
    raise HTTPException(501, NOT_SUPPORTED)


@router.post("/admin/users")
def add_staff(u: User = Depends(app_user)):
    raise HTTPException(501, f"{NOT_SUPPORTED} Create accounts on the MedAId website.")
