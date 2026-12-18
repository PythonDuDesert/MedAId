# MedAId backend (FastAPI + MySQL)

```
ESP32 --(HTTPS POST JSON + device token)--> FastAPI --> MySQL <--(GET JSON)-- site web (Chart.js)
```

## Run

```bash
pip install -r requirements.txt
python create_user.py --email admin@medaid.fr --name "Admin"   # first administrator (asks for a password)
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000   # site: http://localhost:8000/  API docs: /docs
```

Then sign in as the administrator and, on the **Administration** page, create the accounts,
add the bracelets (the page shows each bracelet's token once) and give caregivers access.

Test data, once a bracelet exists:

```bash
python simulate_device.py --device bracelet-01 --token <TOKEN> --backfill 60   # fake bracelet sending live data
python seed_test_data.py --device bracelet-01          # or: 24 h of realistic test data (no token needed)
python seed_test_data.py --device bracelet-01 --clear  # remove this bracelet's measures and alerts
python register_device.py bracelet-01                  # command-line alternative to the admin page (new token)
```

`--host 0.0.0.0` lets the bracelet (and phones on the same Wi-Fi) reach the PC at `http://<PC IPv4>:8000`.
In the browser, open `http://localhost:8000/` (not `0.0.0.0`).

The website (`site/`) is served by the backend itself: sign-in, live status, BPM / acceleration /
wrist-angle charts over 15 min to 7 days, alerts (mark as seen), data table and CSV export,
"Mon compte" and an administration page.

## Accounts and roles

| Role | Sees | Can |
|---|---|---|
| Utilisateur (`user`) | the bracelets they wear | give or withdraw a caregiver's access ("Mon compte") |
| Accompagnant (`caregiver`) | the bracelets of people who gave them access | mark alerts as seen |
| Administrateur (`admin`) | **no health data** | create / deactivate accounts, change roles, reset passwords, add bracelets, assign them, manage access |

- Passwords: PBKDF2-SHA256 (600 000 iterations), 12 characters minimum. Never stored or logged in clear.
- Sign-in: random session token in an `HttpOnly`, `SameSite=Lax` cookie (`Secure` under HTTPS), 12 h
  (`SESSION_HOURS` in `.env`). Only its SHA-256 is stored, in `sessions`.
- 5 wrong passwords for one e-mail in 15 min → blocked for 15 min (30 per IP).
- Changing a password, a role or deactivating an account signs that person out everywhere.
- A bracelet you may not see answers 404, exactly like one that does not exist.
- Caregiver access = a row in `consents`; withdrawing it sets `revoked_at` (kept as a record).
- Existing databases are upgraded on startup (new columns and tables are added, data is kept).

SQLite is used by default. For MySQL: create the DB (`schema.sql` or empty `CREATE DATABASE medaid`),
copy `.env.example` to `.env` and set `DATABASE_URL`. Tables are created on startup.

## Endpoints

| Method | Path | Who | Purpose |
|---|---|---|---|
| POST | `/api/v1/measures` | bracelet (headers `X-Device-Id`, `X-Device-Token`) | one measure or a batch (≤500) |
| POST | `/api/v1/auth/login` · `/auth/logout` | anyone | sign in (`{"email","password"}`) / out |
| GET | `/api/v1/auth/me` | signed in | who am I |
| POST | `/api/v1/auth/password` | signed in | change own password (`{"current","new"}`) |
| GET | `/api/v1/me/devices` | signed in | bracelets I may see |
| GET · POST · DELETE | `/api/v1/me/caregivers[/{id}]` | user | who can see my data; give (`{"email"}`) / withdraw access |
| GET | `/api/v1/devices/{uid}/measures?since=&until=&limit=` | wearer or caregiver | time series for charts (default last 1 h) |
| GET | `/api/v1/devices/{uid}/latest` | wearer or caregiver | live value |
| GET | `/api/v1/devices/{uid}/series?since=&until=&points=900` | wearer or caregiver | charts: data grouped in time buckets (BPM avg/min/max, peak acc, mean angle) |
| GET | `/api/v1/devices/{uid}/stats?hours=24` | wearer or caregiver | avg/min/max BPM, max acc, alert count |
| GET | `/api/v1/devices/{uid}/alerts?only_open=true&since=` | wearer or caregiver | alerts (F13) |
| POST | `/api/v1/alerts/{id}/ack` | wearer or caregiver | mark alert as seen |
| GET · POST · PATCH | `/api/v1/admin/users[/{id}]` | admin | list / create / edit (name, role, active, password) |
| GET · POST · PATCH | `/api/v1/admin/devices[/{uid}]` | admin | list / add (returns the token once) / assign to a wearer |
| POST | `/api/v1/admin/devices/{uid}/token` | admin | new bracelet token |
| GET · POST · DELETE | `/api/v1/admin/links[/{id}]` | admin | caregiver access |

Payload = section 5.3 of the technical outline:
`{"device":"bracelet-01","t":"2026-12-01T10:00:00Z","bpm":72,"angle":15.2,"acc":1.1,"alerte":false}`

The server re-checks thresholds (`acc ≥ 2.5 g`, `bpm > 150` or `< 40`, configurable in `.env`).
That way an alert is still recorded if the firmware misses one.

## ESP32 side (Arduino)

```cpp
#include <WiFi.h>
#include <HTTPClient.h>
#include <time.h>   // configTime(0, 0, "pool.ntp.org") in setup() -> UTC timestamps

void sendMeasure(int bpm, float angle, float acc, bool alerte) {
  struct tm ti; getLocalTime(&ti);
  char ts[25]; strftime(ts, sizeof ts, "%Y-%m-%dT%H:%M:%SZ", &ti);
  char body[160];
  snprintf(body, sizeof body,
    "{\"t\":\"%s\",\"bpm\":%d,\"angle\":%.1f,\"acc\":%.2f,\"alerte\":%s}",
    ts, bpm, angle, acc, alerte ? "true" : "false");

  HTTPClient http;
  http.begin("http://192.168.1.20:8000/api/v1/measures");   // PC's LAN IP; https:// once deployed
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-Id", "bracelet-01");
  http.addHeader("X-Device-Token", DEVICE_TOKEN);
  int code = http.POST(body);   // 201 = stored
  http.end();
}
```

### Bluetooth (the other group's app)

The firmware also speaks the other group's Bluetooth protocol (`MedAI-code/sketch/ble_app.h`):
it advertises as `MedAid-XXXX` with service `7d3a0001-…`, sends a 17-byte measurement packet
per second and a 10-byte event packet ("I'm OK" = either button during an alert), and shows the
alert their app writes on the OLED (red alert: the LED blinks).

- While a phone is connected over Bluetooth, the watch stops posting over Wi-Fi: the phone forwards
  the readings to `/mobile`, so nothing is stored twice. With neither Wi-Fi nor phone, the last
  60 s are kept and sent to the phone (with their age) when it subscribes.
- No SpO2, no temperature, no battery level: sent as "no value". Signal quality: 100 without a
  heart sensor, 90 with a finger on it, 20 without (their app then says "adjust your bracelet").
- **Arduino IDE: Tools > Partition Scheme > "Huge APP (3MB No OTA/1MB SPIFFS)"** — with Bluetooth
  the program is 1.9 MB and no longer fits the default scheme.

Sample motion at 50 Hz (P4), but **send about once per second**: max `acc` and mean `angle` over that second, plus the current BPM.
Send an extra POST immediately when an alert fires. 50 HTTPS requests/s would drain the battery and miss P7.

## Mobile app of the other group (`/mobile`)

`app/mobile.py` answers the requests of the other group's Android app (Flutter project
`medaid_gateway`, file `MedAid-app-ble-debug.apk`) with the same paths and JSON as their own
server, on top of our database. Their app has no server setting: it must be built with our address:

```bash
flutter build apk --debug --dart-define=MEDAID_API_URL=http://<PC IPv4>:8000/mobile
```

| Their app | Our backend |
|---|---|
| patient / caregiver / admin | `user` / `caregiver` / `admin` (same accounts as the website) |
| hospital staff, hospitals | not supported: empty lists, `501` when adding |
| sign-up (`/auth/register`) | open to patients and caregivers; `ALLOW_REGISTRATION=0` in `.env` closes it |
| bearer access token (1 h) + refresh token (30 days, works once) | stored hashed in `sessions` / `refresh_tokens` |
| invite code (patient) → follow (caregiver) | 8 characters, 24 h, one use → a row in `consents` |
| bracelet added in the app | a row in `devices` (`app-xxxxxx`); readings without a bracelet id go to `phone-<id>` |
| reading (`/measurements`, `/measurements/batch`) | a row in `measures` (+ `positions` if the phone sent its location) |
| alert with "Are you OK?" countdown | `alerts.status`: `countdown` (10 s) → `cancelled` (I'm OK) or `sent`; `escalated` after 5 min unacknowledged; history in `alert_events` |

- Alert rules for their readings: BPM > `BPM_HIGH` (unless `activity` = intense), BPM < `BPM_LOW`
  (unless asleep), SpO2 ≤ `SPO2_LOW` (91), `fall_suspected`, signal quality < 50, battery ≤ 15 / 5 %.
  The same code is not raised twice within 2 minutes (30 for battery and signal).
- Our watch's readings and alerts show in their app too. Values our watch does not measure
  (SpO2, temperature, and BPM with no finger on the sensor) are sent as `null`.
- Their alerts and readings show on our website (BPM charts and alert list).

## Site pages (`site/`)

| Page | For | Content |
|---|---|---|
| `login.html` | everyone | sign-in |
| `index.html` | user, caregiver | dashboard of the bracelets the account may see (polls `/latest` every 2 s -> P5) |
| `compte.html` | everyone | profile, password; who can see my data (user); people I follow (caregiver) |
| `admin.html` | admin | accounts, bracelets and tokens, caregiver access |

`common.js` holds what every page shares (API calls with the cookie, sign-in check, header).

## Next (January → March)

- **F17 AI**: read `measures` straight from MySQL with pandas (`pd.read_sql`). Run an IsolationForest per user and write the results back to `alerts` (type `ai`).
- **Deploy**: run it behind HTTPS (Nginx + Let's Encrypt, or Render/Railway) so the ESP32 posts to `https://`
  and the session cookie gets the `Secure` flag. Set `CORS_ORIGINS` in `.env` to the site's address.
- **Logs**: record sign-ins and admin actions (who changed what) for the RGPD / security part.
