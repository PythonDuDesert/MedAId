# MedAId backend (FastAPI + MySQL)

```
ESP32 --(HTTPS POST JSON + device token)--> FastAPI --> MySQL <--(GET JSON)-- site web (Chart.js)
```

## Run

```bash
pip install -r requirements.txt
python register_device.py bracelet-01          # prints DEVICE_TOKEN (keep it)
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000   # site: http://localhost:8000/  API docs: /docs
python simulate_device.py --token <TOKEN> --backfill 60   # fake bracelet sending live data
python seed_test_data.py                       # or: 24 h of realistic test data (no token needed)
python seed_test_data.py --clear               # remove this bracelet's measures and alerts
```

`--host 0.0.0.0` lets the bracelet (and phones on the same Wi-Fi) reach the PC at `http://<PC IPv4>:8000`.
In the browser, open `http://localhost:8000/` (not `0.0.0.0`).

The website (`site/`) is served by the backend itself: live status, BPM / acceleration / wrist-angle
charts over 15 min to 7 days, alerts (mark as seen), data table and CSV export.

SQLite is used by default. For MySQL: create the DB (`schema.sql` or empty `CREATE DATABASE medaid`),
copy `.env.example` to `.env` and set `DATABASE_URL`. Tables are created on startup.

## Endpoints

| Method | Path | Who | Purpose |
|---|---|---|---|
| POST | `/api/v1/measures` | bracelet (headers `X-Device-Id`, `X-Device-Token`) | one measure or a batch (≤500) |
| GET | `/api/v1/devices/{uid}/measures?since=&until=&limit=` | site | time series for charts (default last 1 h) |
| GET | `/api/v1/devices/{uid}/latest` | site | live value |
| GET | `/api/v1/devices/{uid}/series?since=&until=&points=900` | site | charts: data grouped in time buckets (BPM avg/min/max, peak acc, mean angle) |
| GET | `/api/v1/devices/{uid}/stats?hours=24` | site | avg/min/max BPM, max acc, alert count |
| GET | `/api/v1/devices/{uid}/alerts?only_open=true&since=` | site | alerts (F13) |
| POST | `/api/v1/alerts/{id}/ack` | site | mark alert as seen |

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

Sample motion at 50 Hz (P4), but **send about once per second**: max `acc` and mean `angle` over that second, plus the current BPM.
Send an extra POST immediately when an alert fires. 50 HTTPS requests/s would drain the battery and miss P7.

## Site side (Chart.js)

```js
const API = "http://localhost:8000/api/v1/devices/bracelet-01";
async function draw() {
  const data = await (await fetch(`${API}/measures`)).json();
  new Chart(document.getElementById("bpm"), {
    type: "line",
    data: { labels: data.map(m => m.t.slice(11, 19)),
            datasets: [{ label: "BPM", data: data.map(m => m.bpm), pointRadius: 0 }] },
  });
}
draw(); setInterval(async () => {
  const m = await (await fetch(`${API}/latest`)).json();   // poll every 2 s -> P5 (≤ 5 s)
  document.getElementById("live").textContent = `${m.bpm} BPM`;
}, 2000);
```

## Next (January → March)

- **F11/F12 login**: `users` table is ready. Add `/auth/register` and `/auth/login` with bcrypt and a JWT, then protect the GET routes.
- **F14/F16 caregiver**: check the `consents` table before returning another user's data (test T8).
- **F17 AI**: read `measures` straight from MySQL with pandas (`pd.read_sql`). Run an IsolationForest per user and write the results back to `alerts` (type `ai`).
- **Deploy**: run it behind HTTPS (Nginx + Let's Encrypt, or Render/Railway) so the ESP32 posts to `https://`.
