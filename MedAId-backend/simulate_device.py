"""Fake bracelet (December phase, F9/T2): sends realistic fake measures to the API.

    python simulate_device.py --token <DEVICE_TOKEN> [--url http://localhost:8000] [--device bracelet-01]
    python simulate_device.py --token <T> --backfill 60   # also push 60 min of history at once
"""
import argparse
import math
import random
import time
from datetime import datetime, timedelta, timezone

import httpx

p = argparse.ArgumentParser()
p.add_argument("--url", default="http://localhost:8000")
p.add_argument("--device", default="bracelet-01")
p.add_argument("--token", required=True)
p.add_argument("--interval", type=float, default=1.0, help="seconds between sends")
p.add_argument("--backfill", type=int, default=0, help="minutes of history to send first")
p.add_argument("--shake-prob", type=float, default=0.01, help="chance of a sharp-acc event")
args = p.parse_args()

HEADERS = {"X-Device-Id": args.device, "X-Device-Token": args.token}


def fake(t: datetime, k: int) -> dict:
    bpm = 72 + 8 * math.sin(k / 120) + random.gauss(0, 2)
    angle = 15 + 10 * math.sin(k / 30) + random.gauss(0, 1.5)
    acc = abs(random.gauss(1.0, 0.08))
    alerte = False
    if random.random() < args.shake_prob:
        acc = random.uniform(2.6, 4.0)
        alerte = True
    return {"device": args.device, "t": t.isoformat().replace("+00:00", "Z"),
            "bpm": round(bpm), "angle": round(angle, 1), "acc": round(acc, 2), "alerte": alerte}


with httpx.Client(base_url=args.url, headers=HEADERS, timeout=10) as c:
    if args.backfill:
        start = datetime.now(timezone.utc) - timedelta(minutes=args.backfill)
        batch = [fake(start + timedelta(seconds=i), i) for i in range(args.backfill * 60)]
        for i in range(0, len(batch), 500):
            r = c.post("/api/v1/measures", json=batch[i:i + 500])
            r.raise_for_status()
        print(f"backfilled {len(batch)} measures")

    k = 0
    while True:
        m = fake(datetime.now(timezone.utc), k)
        try:
            r = c.post("/api/v1/measures", json=m)
            print(r.status_code, m, r.json())
        except httpx.HTTPError as e:
            print("send failed:", e)
        k += 1
        time.sleep(args.interval)
