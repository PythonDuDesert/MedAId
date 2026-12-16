"""Accounts, sign-in and roles.

Roles (slide "Une journée avec MedAId"):
  user       (Utilisateur)    sees only the bracelets they wear
  caregiver  (Accompagnant)   sees the bracelets of the users who gave them access
  admin      (Administrateur) manages accounts, bracelets and access; sees no health data

Sign-in uses a session cookie: a random token, HttpOnly, SameSite=Lax. The database only
stores the token's SHA-256, and passwords are stored as PBKDF2-SHA256 hashes.
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, exists, false, func, select, update
from sqlalchemy.orm import Session, aliased

from .db import Consent, Device, Measure, User, UserSession, get_db, utcnow

COOKIE = "medaid_session"
SESSION_HOURS = int(os.getenv("SESSION_HOURS", 12))
PASSWORD_MIN = 12
PBKDF2_ITERATIONS = 600_000
ROLES = ("user", "caregiver", "admin")
UID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

router = APIRouter(prefix="/api/v1")


# ---------- passwords & tokens ----------

def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iters))
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except ValueError:
        return False


# Checked when the e-mail is unknown, so a wrong e-mail takes as long as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def check_password_rules(pw: str) -> str:
    if len(pw) < PASSWORD_MIN:
        raise ValueError(f"Le mot de passe doit faire au moins {PASSWORD_MIN} caractères.")
    if len(pw) > 200:
        raise ValueError("Mot de passe trop long.")
    return pw


def normalize_email(v: str) -> str:
    v = v.strip().lower()
    if not EMAIL_RE.match(v) or len(v) > 255:
        raise ValueError("Adresse e-mail invalide.")
    return v


# ---------- brute-force protection (in memory, per e-mail and per IP) ----------

FAIL_WINDOW_S = 15 * 60
MAX_FAILS_EMAIL = 5
MAX_FAILS_IP = 30
_fails: dict[str, deque] = defaultdict(deque)


def _recent(key: str) -> deque:
    q = _fails[key]
    while q and q[0] < time.monotonic() - FAIL_WINDOW_S:
        q.popleft()
    return q


def _too_many(email: str, ip: str) -> bool:
    return len(_recent("e:" + email)) >= MAX_FAILS_EMAIL or len(_recent("i:" + ip)) >= MAX_FAILS_IP


def _record_fail(email: str, ip: str):
    now = time.monotonic()
    _recent("e:" + email).append(now)
    _recent("i:" + ip).append(now)


# ---------- current user & access rules ----------

def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE)
    if token:
        row = db.execute(
            select(User, UserSession)
            .join(UserSession, UserSession.user_id == User.id)
            .where(UserSession.token_hash == sha256(token), UserSession.expires_at > utcnow())
        ).first()
        if row and row[0].active:
            return row[0]
    raise HTTPException(401, "Connexion requise.")


def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Réservé aux administrateurs.")
    return user


def _consent_active(owner_id, caregiver_id):
    return exists().where(Consent.user_id == owner_id, Consent.caregiver_id == caregiver_id,
                          Consent.revoked_at.is_(None))


def visible_devices(user: User):
    """Query of the bracelets whose data this user may see."""
    q = select(Device)
    if user.role == "user":
        return q.where(Device.owner_id == user.id)
    if user.role == "caregiver":
        owner = aliased(User)   # own alias: must not correlate with a User join in the caller
        owner_ok = select(owner.id).where(owner.id == Device.owner_id, owner.active.is_(True))
        return q.where(owner_ok.exists(), _consent_active(Device.owner_id, user.id))
    return q.where(false())   # admin: manages accounts, never reads health data


def device_for(db: Session, user: User, uid: str) -> Device:
    """The bracelet, if this user may see it. Same 404 whether it is unknown or not theirs."""
    dev = db.scalar(visible_devices(user).where(Device.device_uid == uid))
    if not dev:
        raise HTTPException(404, "Bracelet introuvable ou accès non autorisé.")
    return dev


def _user_out(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name or "", "role": u.role, "active": u.active}


# ---------- sign-in ----------

class LoginIn(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(max_length=200)


class PasswordIn(BaseModel):
    current: str = Field(max_length=200)
    new: str

    @field_validator("new")
    @classmethod
    def _rules(cls, v):
        return check_password_rules(v)


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    ip = request.client.host if request.client else "?"
    if _too_many(email, ip):
        raise HTTPException(429, "Trop de tentatives. Réessayez dans 15 minutes.")
    user = db.scalar(select(User).where(User.email == email))
    ok = verify_password(body.password, user.password_hash if user else _DUMMY_HASH)
    if not (user and ok and user.active):
        _record_fail(email, ip)
        raise HTTPException(401, "E-mail ou mot de passe incorrect.")
    _fails.pop("e:" + email, None)

    token = secrets.token_urlsafe(32)
    db.execute(delete(UserSession).where(UserSession.expires_at <= utcnow()))   # housekeeping
    db.add(UserSession(token_hash=sha256(token), user_id=user.id,
                       expires_at=utcnow() + timedelta(hours=SESSION_HOURS)))
    db.commit()
    response.set_cookie(COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https", path="/")
    return _user_out(user)


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get(COOKIE)
    if token:
        db.execute(delete(UserSession).where(UserSession.token_hash == sha256(token)))
        db.commit()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return _user_out(user)


@router.post("/auth/password")
def change_password(body: PasswordIn, request: Request, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    if not verify_password(body.current, user.password_hash):
        raise HTTPException(400, "Mot de passe actuel incorrect.")
    user.password_hash = hash_password(body.new)
    # Sign out every other browser of this account
    keep = sha256(request.cookies.get(COOKIE, ""))
    db.execute(delete(UserSession).where(UserSession.user_id == user.id, UserSession.token_hash != keep))
    db.commit()
    return {"ok": True}


# ---------- what the signed-in person can see ----------

@router.get("/me/devices")
def my_devices(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.execute(
        visible_devices(user).add_columns(User.name, User.email)
        .outerjoin(User, User.id == Device.owner_id).order_by(Device.device_uid)
    ).all()
    return [{"uid": d.device_uid, "owner_name": name or "", "owner_email": email or "",
             "mine": d.owner_id == user.id} for d, name, email in rows]


class EmailIn(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return normalize_email(v)


def _require_wearer(user: User):
    if user.role != "user":
        raise HTTPException(403, "Seul l’utilisateur qui porte le bracelet gère ses accès.")


@router.get("/me/caregivers")
def my_caregivers(user: User = Depends(current_user), db: Session = Depends(get_db)):
    _require_wearer(user)
    rows = db.execute(
        select(User, Consent.granted_at).join(Consent, Consent.caregiver_id == User.id)
        .where(Consent.user_id == user.id, Consent.revoked_at.is_(None)).order_by(User.name)
    ).all()
    return [{"id": u.id, "name": u.name or "", "email": u.email, "granted_at": g} for u, g in rows]


def grant(db: Session, owner: User, caregiver: User):
    c = db.scalar(select(Consent).where(Consent.user_id == owner.id, Consent.caregiver_id == caregiver.id))
    if c and c.revoked_at is None:
        raise HTTPException(409, "Cet accompagnant a déjà accès.")
    if c:
        c.revoked_at, c.granted_at = None, utcnow()
    else:
        db.add(Consent(user_id=owner.id, caregiver_id=caregiver.id))
    db.commit()


@router.post("/me/caregivers", status_code=201)
def add_caregiver(body: EmailIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _require_wearer(user)
    cg = db.scalar(select(User).where(User.email == body.email, User.role == "caregiver",
                                      User.active.is_(True)))
    if not cg:
        raise HTTPException(404, "Aucun compte accompagnant avec cette adresse.")
    grant(db, user, cg)
    return {"ok": True}


@router.delete("/me/caregivers/{caregiver_id}")
def remove_caregiver(caregiver_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _require_wearer(user)
    n = db.execute(update(Consent).where(Consent.user_id == user.id, Consent.caregiver_id == caregiver_id,
                                         Consent.revoked_at.is_(None)).values(revoked_at=utcnow())).rowcount
    db.commit()
    if not n:
        raise HTTPException(404, "Accès introuvable.")
    return {"ok": True}


# ---------- administration ----------

class UserCreate(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=100)
    role: str
    password: str

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return normalize_email(v)

    @field_validator("password")
    @classmethod
    def _pw(cls, v):
        return check_password_rules(v)

    @field_validator("role")
    @classmethod
    def _role(cls, v):
        if v not in ROLES:
            raise ValueError("Rôle inconnu.")
        return v


class UserPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    role: str | None = None
    active: bool | None = None
    password: str | None = None

    @field_validator("password")
    @classmethod
    def _pw(cls, v):
        return None if v is None else check_password_rules(v)

    @field_validator("role")
    @classmethod
    def _role(cls, v):
        if v is not None and v not in ROLES:
            raise ValueError("Rôle inconnu.")
        return v


def _get_user(db: Session, user_id: int) -> User:
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "Compte introuvable.")
    return u


@router.get("/admin/users")
def admin_users(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.role, User.name, User.email)).all()
    return [{**_user_out(u), "created_at": u.created_at} for u in users]


@router.post("/admin/users", status_code=201)
def admin_create_user(body: UserCreate, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(409, "Un compte existe déjà avec cette adresse.")
    u = User(email=body.email, name=body.name.strip(), role=body.role,
             password_hash=hash_password(body.password), active=True)
    db.add(u)
    db.commit()
    return _user_out(u)


@router.patch("/admin/users/{user_id}")
def admin_update_user(user_id: int, body: UserPatch, admin: User = Depends(require_admin),
                      db: Session = Depends(get_db)):
    u = _get_user(db, user_id)
    if u.id == admin.id and (body.active is False or (body.role and body.role != "admin")):
        raise HTTPException(400, "Vous ne pouvez pas retirer vos propres droits d’administrateur.")
    sign_out = False
    if body.name is not None:
        u.name = body.name.strip()
    if body.role is not None and body.role != u.role:
        if u.role == "caregiver":      # no longer a caregiver: their access ends
            db.execute(update(Consent).where(Consent.caregiver_id == u.id, Consent.revoked_at.is_(None))
                       .values(revoked_at=utcnow()))
        if u.role == "user":           # no longer wears a bracelet
            db.execute(update(Device).where(Device.owner_id == u.id).values(owner_id=None))
            db.execute(update(Consent).where(Consent.user_id == u.id, Consent.revoked_at.is_(None))
                       .values(revoked_at=utcnow()))
        u.role = body.role
        sign_out = True
    if body.active is not None and body.active != u.active:
        u.active = body.active
        sign_out = sign_out or not body.active
    if body.password is not None:
        u.password_hash = hash_password(body.password)
        sign_out = True
    if sign_out:
        db.execute(delete(UserSession).where(UserSession.user_id == u.id))
    db.commit()
    return _user_out(u)


class DeviceCreate(BaseModel):
    uid: str
    owner_id: int | None = None

    @field_validator("uid")
    @classmethod
    def _uid(cls, v):
        v = v.strip()
        if not UID_RE.match(v):
            raise ValueError("Identifiant : lettres, chiffres, - et _ uniquement (64 max).")
        return v


class DevicePatch(BaseModel):
    owner_id: int | None


def _check_owner(db: Session, owner_id: int | None):
    if owner_id is None:
        return
    u = db.get(User, owner_id)
    if not u or u.role != "user" or not u.active:
        raise HTTPException(400, "Le porteur doit être un compte Utilisateur actif.")


def _new_device_token() -> str:
    return secrets.token_urlsafe(24)


@router.get("/admin/devices")
def admin_devices(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    last = (select(Measure.device_id, func.max(Measure.t).label("last"))
            .group_by(Measure.device_id).subquery())
    rows = db.execute(
        select(Device, User.name, User.email, last.c.last)
        .outerjoin(User, User.id == Device.owner_id)
        .outerjoin(last, last.c.device_id == Device.id)
        .order_by(Device.device_uid)
    ).all()
    return [{"uid": d.device_uid, "owner_id": d.owner_id, "owner_name": n or "", "owner_email": e or "",
             "created_at": d.created_at, "last_seen": ls} for d, n, e, ls in rows]


@router.post("/admin/devices", status_code=201)
def admin_create_device(body: DeviceCreate, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.scalar(select(Device).where(Device.device_uid == body.uid)):
        raise HTTPException(409, "Ce bracelet existe déjà.")
    _check_owner(db, body.owner_id)
    token = _new_device_token()
    db.add(Device(device_uid=body.uid, token_hash=sha256(token), owner_id=body.owner_id))
    db.commit()
    return {"uid": body.uid, "token": token}


def _get_device(db: Session, uid: str) -> Device:
    d = db.scalar(select(Device).where(Device.device_uid == uid))
    if not d:
        raise HTTPException(404, "Bracelet introuvable.")
    return d


@router.patch("/admin/devices/{uid}")
def admin_update_device(uid: str, body: DevicePatch, _: User = Depends(require_admin),
                        db: Session = Depends(get_db)):
    d = _get_device(db, uid)
    _check_owner(db, body.owner_id)
    d.owner_id = body.owner_id
    db.commit()
    return {"ok": True}


@router.post("/admin/devices/{uid}/token")
def admin_rotate_token(uid: str, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    d = _get_device(db, uid)
    token = _new_device_token()
    d.token_hash = sha256(token)
    db.commit()
    return {"uid": uid, "token": token}


class LinkIn(BaseModel):
    user_id: int
    caregiver_id: int


@router.get("/admin/links")
def admin_links(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    owner = User.__table__.alias("owner")
    cg = User.__table__.alias("cg")
    rows = db.execute(
        select(Consent.id, Consent.granted_at, owner.c.id, owner.c.name, owner.c.email,
               cg.c.id, cg.c.name, cg.c.email)
        .join(owner, owner.c.id == Consent.user_id).join(cg, cg.c.id == Consent.caregiver_id)
        .where(Consent.revoked_at.is_(None)).order_by(owner.c.name, cg.c.name)
    ).all()
    return [{"id": r[0], "granted_at": r[1],
             "user": {"id": r[2], "name": r[3] or "", "email": r[4]},
             "caregiver": {"id": r[5], "name": r[6] or "", "email": r[7]}} for r in rows]


@router.post("/admin/links", status_code=201)
def admin_create_link(body: LinkIn, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    owner, cg = _get_user(db, body.user_id), _get_user(db, body.caregiver_id)
    if owner.role != "user" or cg.role != "caregiver":
        raise HTTPException(400, "Il faut un compte Utilisateur et un compte Accompagnant.")
    grant(db, owner, cg)
    return {"ok": True}


@router.delete("/admin/links/{link_id}")
def admin_delete_link(link_id: int, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    c = db.get(Consent, link_id)
    if not c or c.revoked_at is not None:
        raise HTTPException(404, "Accès introuvable.")
    c.revoked_at = utcnow()
    db.commit()
    return {"ok": True}
