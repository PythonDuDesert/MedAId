import os
from datetime import datetime, timezone

from dotenv import load_dotenv
from sqlalchemy import (Boolean, DateTime, Enum, Float, ForeignKey, Integer, BigInteger,
                        SmallInteger, String, UniqueConstraint, Index, create_engine, inspect, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

load_dotenv()

# MySQL:  mysql+pymysql://user:pass@localhost:3306/medaid
# Dev:    sqlite:///./medaid.db  (default, zero setup)
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./medaid.db")

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

# SQLite has no BIGINT autoincrement; MySQL gets BIGINT.
BigId = BigInteger().with_variant(Integer, "sqlite")


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


# Alert kinds. The last three come from the mobile app's readings.
ALERT_TYPES = ("acc", "bpm_high", "bpm_low", "device", "ai", "spo2_low", "battery", "signal")


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(Enum("user", "caregiver", "admin", name="role"), default="user")
    name: Mapped[str | None] = mapped_column(String(100))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UserSession(Base):
    """A signed-in browser. The cookie holds a random token; only its SHA-256 is stored."""
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_uid: Mapped[str] = mapped_column(String(64), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    label: Mapped[str | None] = mapped_column(String(100))   # name chosen in the mobile app
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Measure(Base):
    __tablename__ = "measures"
    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    t: Mapped[datetime] = mapped_column(DateTime)
    bpm: Mapped[int | None] = mapped_column(SmallInteger)
    angle: Mapped[float | None] = mapped_column(Float)
    acc: Mapped[float | None] = mapped_column(Float)
    alerte: Mapped[bool] = mapped_column(Boolean, default=False)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Sent only by the mobile app (its bracelet or simulator); our watch leaves them empty.
    spo2: Mapped[int | None] = mapped_column(SmallInteger)
    temperature: Mapped[float | None] = mapped_column(Float)
    activity: Mapped[str | None] = mapped_column(String(16))
    asleep: Mapped[bool | None] = mapped_column(Boolean)
    signal_quality: Mapped[int | None] = mapped_column(SmallInteger)
    battery: Mapped[int | None] = mapped_column(SmallInteger)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (Index("idx_device_time", "device_id", "t"),)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    measure_id: Mapped[int | None] = mapped_column(ForeignKey("measures.id", ondelete="SET NULL"))
    type: Mapped[str] = mapped_column(Enum(*ALERT_TYPES, name="alert_type"))
    value: Mapped[float | None] = mapped_column(Float)
    t: Mapped[datetime] = mapped_column(DateTime)
    acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)
    # Alert life cycle used by the mobile app (see mobile.py). Empty for our watch's
    # alerts, which the app reads as already sent.
    code: Mapped[str | None] = mapped_column(String(32))
    level: Mapped[str | None] = mapped_column(String(16))        # red, yellow, technical
    status: Mapped[str | None] = mapped_column(String(16))       # countdown, sent, answered, cancelled
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime)
    escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    location_origin: Mapped[str | None] = mapped_column(String(16))  # current, last_known, home
    __table_args__ = (Index("idx_alert_device_time", "device_id", "t"),)


class AlertEvent(Base):
    """What happened to an alert, for the mobile app's timeline."""
    __tablename__ = "alert_events"
    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    detail: Mapped[str] = mapped_column(String(255))


class RefreshToken(Base):
    """Mobile app sign-in: each refresh token works once (only its SHA-256 is stored)."""
    __tablename__ = "refresh_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class Invite(Base):
    """Short code a patient gives a caregiver so they can follow them (mobile app)."""
    __tablename__ = "invites"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class Profile(Base):
    """Emergency settings of a patient, edited in the mobile app."""
    __tablename__ = "profiles"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    location_choice: Mapped[str] = mapped_column(String(16), default="unset")
    home_address: Mapped[str | None] = mapped_column(String(255))
    home_latitude: Mapped[float | None] = mapped_column(Float)
    home_longitude: Mapped[float | None] = mapped_column(Float)
    carer_phone: Mapped[str | None] = mapped_column(String(32))
    second_phone: Mapped[str | None] = mapped_column(String(32))


class Position(Base):
    """Phone position sent with a reading, only when the patient allowed it."""
    __tablename__ = "positions"
    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    measure_id: Mapped[int | None] = mapped_column(ForeignKey("measures.id", ondelete="CASCADE"))
    t: Mapped[datetime] = mapped_column(DateTime)
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    accuracy_m: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(32))


class Consent(Base):
    __tablename__ = "consents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    caregiver_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    granted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    __table_args__ = (UniqueConstraint("user_id", "caregiver_id", name="uq_pair"),)


# Columns added after the first version: create_all() never alters an existing table,
# so databases created before them (e.g. an existing medaid.db) get them here.
_ADDED_COLUMNS = {
    "users": {
        "name": "VARCHAR(100) NULL",
        "active": "BOOLEAN NOT NULL DEFAULT 1",
    },
    "devices": {
        "label": "VARCHAR(100) NULL",
    },
    "measures": {
        "spo2": "SMALLINT NULL",
        "temperature": "FLOAT NULL",
        "activity": "VARCHAR(16) NULL",
        "asleep": "BOOLEAN NULL",
        "signal_quality": "SMALLINT NULL",
        "battery": "SMALLINT NULL",
        "synthetic": "BOOLEAN NOT NULL DEFAULT 0",
    },
    "alerts": {
        "code": "VARCHAR(32) NULL",
        "level": "VARCHAR(16) NULL",
        "status": "VARCHAR(16) NULL",
        "deadline_at": "DATETIME NULL",
        "escalated": "BOOLEAN NOT NULL DEFAULT 0",
        "location_origin": "VARCHAR(16) NULL",
    },
}


def init_db():
    Base.metadata.create_all(engine)
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in _ADDED_COLUMNS.items():
            have = {c["name"] for c in insp.get_columns(table)}
            for col, ddl in cols.items():
                if col not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
        # MySQL stores alerts.type as a real ENUM: give it the newer kinds too.
        # (SQLite keeps it as plain text, nothing to do.)
        if engine.dialect.name == "mysql":
            kinds = ",".join(f"'{k}'" for k in ALERT_TYPES)
            conn.execute(text(f"ALTER TABLE alerts MODIFY type ENUM({kinds}) NOT NULL"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
