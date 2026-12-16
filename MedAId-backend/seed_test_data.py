"""Fill the database with realistic TEST data for one bracelet, so the site has something to show.

    python seed_test_data.py                  # bracelet-01, last 24 h (1 measure / second)
    python seed_test_data.py --hours 72       # longer history (slower)
    python seed_test_data.py --clear          # delete ALL measures and alerts of this bracelet

The data goes through the real ingest route (same validation and alert rules as the watch),
but without the device token, so the token in the firmware stays valid.

A simulated day (PC local time):
  23:00-07:00 asleep (low BPM, still)      07:30-08:15 watch off (charging -> gap)
  12:00-12:15 no finger on the sensor      18:00-18:45 sport (high BPM, ~18:30 peak > 150)
  10:42, 15:17, 21:05 falls (> 2.5 g)      03:30 short low-BPM episode (< 40)
"""
import argparse
import math
import random
import sys
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.db import Alert, Device, Measure, SessionLocal, init_db
from app.main import app, authenticate_device

p = argparse.ArgumentParser()
p.add_argument("--device", default="bracelet-01")
p.add_argument("--hours", type=int, default=24)
p.add_argument("--clear", action="store_true", help="delete this bracelet's measures and alerts")
p.add_argument("--seed", type=int, default=42)
args = p.parse_args()

init_db()
with SessionLocal() as db:
    dev = db.scalar(select(Device).where(Device.device_uid == args.device))
    if not dev:
        sys.exit(f"Unknown device '{args.device}'. Run: python register_device.py {args.device}")
    if args.clear:
        n_a = db.execute(delete(Alert).where(Alert.device_id == dev.id)).rowcount
        n_m = db.execute(delete(Measure).where(Measure.device_id == dev.id)).rowcount
        db.commit()
        sys.exit(f"Deleted {n_m} measures and {n_a} alerts of '{args.device}'.")

rnd = random.Random(args.seed)
FALLS = [(10, 42), (15, 17), (21, 5)]


def hour_of(t: datetime) -> float:
    lt = t.astimezone()  # PC local time
    return lt.hour + lt.minute / 60 + lt.second / 3600


def ramp(h: float, a: float, b: float, width: float = 5 / 60) -> float:
    """0 outside [a, b], 1 inside, with 5-minute slopes."""
    if h < a or h > b:
        return 0.0
    return min(1.0, (h - a) / width, (b - h) / width)


drift = 0.0
sleep_angle = 80.0
measures = []
now = datetime.now(timezone.utc).replace(microsecond=0)
t = now - timedelta(hours=args.hours)
while t <= now:
    h = hour_of(t)
    lt = t.astimezone()
    t_next = t + timedelta(seconds=1)

    if 7.5 <= h < 8.25:  # charging: the watch sends nothing
        t = t_next
        continue

    asleep = h >= 23 or h < 7
    sport = ramp(h, 18.0, 18.75)
    drift = 0.995 * drift + rnd.gauss(0, 0.3)

    # Heart rate
    base = 56 if asleep else 74 if h < 12 else 70
    bpm = base + 66 * sport + 4 * math.sin(h * 1.3) + drift + rnd.gauss(0, 1.2)
    bpm = min(bpm, 148)  # the sport peak below is the only time > 150
    if 18.5 <= h < 18.5 + 6 / 3600:
        bpm = rnd.uniform(151, 156)
    if 3.5 <= h < 3.5 + 3 / 3600:
        bpm = rnd.uniform(36, 39)
    bpm = None if 12.0 <= h < 12.25 else round(bpm)

    # Acceleration (g) and wrist angle (deg)
    if asleep:
        acc = abs(rnd.gauss(1.0, 0.015))
        if rnd.random() < 1 / 2400:  # turns over in bed every ~40 min
            sleep_angle = rnd.choice([-80.0, 85.0, 10.0, -20.0])
        angle = sleep_angle + rnd.gauss(0, 1)
    elif sport:
        acc = min(1.0 + abs(rnd.gauss(0, 0.35)), 2.2)
        angle = 30 * math.sin(t.timestamp() / 3) + rnd.gauss(0, 8)
    else:
        acc = 1.0 + abs(rnd.gauss(0, 0.08))
        angle = 15 + 20 * math.sin(t.timestamp() / 900) + rnd.gauss(0, 5)

    alerte = False
    if (lt.hour, lt.minute) in FALLS and lt.second == 30:
        acc, alerte = rnd.uniform(3.1, 3.9), True

    measures.append({"t": t.isoformat().replace("+00:00", "Z"), "bpm": bpm,
                     "angle": round(max(-180, min(180, angle)), 1), "acc": round(acc, 2), "alerte": alerte})
    t = t_next

# Send through the real ingest route; skip the token check for this script only.
app.dependency_overrides[authenticate_device] = lambda: dev
print(f"Sending {len(measures)} measures for '{args.device}' ...")
with TestClient(app) as c:
    alerts = 0
    for i in range(0, len(measures), 500):
        r = c.post("/api/v1/measures", json=measures[i:i + 500])
        r.raise_for_status()
        alerts += r.json()["alerts"]
        if (i // 500) % 20 == 0:
            print(f"  {i + 500 if i + 500 < len(measures) else len(measures)}/{len(measures)}")

with SessionLocal() as db:
    total = db.scalar(select(func.count(Measure.id)).where(Measure.device_id == dev.id))
print(f"Done: {len(measures)} measures and {alerts} alerts added ({total} measures in total for '{args.device}').")
