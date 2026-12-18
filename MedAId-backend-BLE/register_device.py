"""Register a bracelet and print its token (shown once - paste it into the ESP32 firmware).

    python register_device.py bracelet-01
"""
import secrets
import sys

from sqlalchemy import select

from app.db import Device, SessionLocal, init_db
from app.main import hash_token

uid = sys.argv[1] if len(sys.argv) > 1 else "bracelet-01"
init_db()
token = secrets.token_urlsafe(24)

with SessionLocal() as db:
    dev = db.scalar(select(Device).where(Device.device_uid == uid))
    if dev:
        dev.token_hash = hash_token(token)
        print(f"Device '{uid}' existed - token rotated.")
    else:
        db.add(Device(device_uid=uid, token_hash=hash_token(token)))
        print(f"Device '{uid}' created.")
    db.commit()

print(f"DEVICE_ID    = {uid}")
print(f"DEVICE_TOKEN = {token}")
