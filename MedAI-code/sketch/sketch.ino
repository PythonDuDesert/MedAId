#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <Adafruit_MPU6050.h>
#include <Adafruit_Sensor.h>
#include <WiFi.h>
#include <WebServer.h>
#include "MAX30105.h"
#include "heartRate.h"

const char* ssid = "Trojan Horse";
const char* password = "";

// ---------- Broches et réglages ----------
#define PIN_SDA 21
#define PIN_SCL 22
#define BTN_LEFT 19 // page précédente
#define BTN_RIGHT 18 // page suivante
#define LED_PIN 2
#define OLED_ADDR 0x3C
#define SEUIL_DOIGT 50000 // entre ~500 (sans doigt) et ~105000 (avec doigt)
#define NB_PAGES 3
#define TAILLE 8 // moyenne glissante sur 8 battements

const unsigned long IMPULSION_MS = 100;

Adafruit_SSD1306 display(128, 64, &Wire, -1);
Adafruit_MPU6050 mpu;
MAX30105 pouls;
WebServer server(80);

// ---------- État ----------
byte page = 0;
bool mpuOk = false, poulsOk = false;

int bpm = 0;
float hist[TAILLE];
byte idx = 0, nbMesures = 0;
unsigned long dernierBattement = 0;

float ax = 0, ay = 0, az = 0;

bool ledAllumee = false;
unsigned long debutImpulsion = 0;
bool besoinAffichage = true;

// ---------- Page web ----------
const char PAGE[] PROGMEM = R"rawliteral(
<!DOCTYPE html><html><head><title>MedAId</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{font-family:Arial;text-align:center;margin-top:40px}
.card{padding:20px;border-radius:10px;box-shadow:0 4px 8px rgba(0,0,0,.15);display:inline-block}</style>
</head><body><div class="card">
<h1>MedAId Monitor</h1>
<h2>BPM : <span id="bpm" style="color:red">--</span></h2>
<p>X : <span id="x">0</span> m/s&sup2;</p>
<p>Y : <span id="y">0</span> m/s&sup2;</p>
<p>Z : <span id="z">0</span> m/s&sup2;</p>
</div><script>
const $ = id => document.getElementById(id);
setInterval(() => {
  fetch('/data').then(r => r.json()).then(d => {
    $('bpm').innerText = d.bpm > 0 ? d.bpm : '--';
    $('x').innerText = d.x.toFixed(2);
    $('y').innerText = d.y.toFixed(2);
    $('z').innerText = d.z.toFixed(2);
  }).catch(() => {});
}, 1000);
</script></body></html>
)rawliteral";

void handleRoot() { server.send_P(200, "text/html", PAGE); }

void handleData() {
  char json[96];
  snprintf(json, sizeof(json), "{\"bpm\":%d,\"x\":%.2f,\"y\":%.2f,\"z\":%.2f}", bpm, ax, ay, az);
  server.send(200, "application/json", json);
}

// ---------- Affichage OLED ----------
void pointsPage() {
  for (byte i = 0; i < NB_PAGES; i++) {
    int x = 112 + i * 6;
    if (i == page) {
      display.fillCircle(x, 61, 2, SSD1306_WHITE);
    }
    else {
      display.drawCircle(x, 61, 2, SSD1306_WHITE);
    }
  }
}

void pageAccueil() {
  display.setTextSize(2);
  display.setCursor(28, 8);
  display.print("MedAId");
  display.setTextSize(1);
  display.setCursor(0, 40);
  if (WiFi.status() == WL_CONNECTED) {
    display.print("IP :");
    display.setCursor(0, 50);
    display.print(WiFi.localIP());
  }
  else {
    display.print("Wi-Fi non connecte");
  }
}

void pageBpm() {
  display.setTextSize(1);
  display.setCursor(0, 0);
  display.print("Frequence cardiaque");

  display.setTextSize(4);
  display.setCursor(0, 18);
  if (bpm > 0) display.print(bpm); else display.print("--");

  display.setTextSize(1);
  display.setCursor(84, 46);
  display.print("BPM");

  if (ledAllumee) {
    display.fillCircle(108, 28, 8, SSD1306_WHITE);
  }
  else {
    display.drawCircle(108, 28, 8, SSD1306_WHITE);
  }

  if (!poulsOk) {
    display.setCursor(0, 56); display.print("Capteur absent");
  }
  else if (bpm == 0) {
    display.setCursor(0, 56); display.print("Posez le doigt");
  }
}

void pageAccel() {
  display.setTextSize(1);
  display.setCursor(0, 0);
  display.print(mpuOk ? "Acceleration (m/s2)" : "MPU6050 absent");

  display.setTextSize(2);
  display.setCursor(0, 12); display.print("X:"); display.print(ax, 1);
  display.setCursor(0, 28); display.print("Y:"); display.print(ay, 1);
  display.setCursor(0, 44); display.print("Z:"); display.print(az, 1);
}

void afficher() {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  if (page == 0)      pageAccueil();
  else if (page == 1) pageBpm();
  else                pageAccel();
  pointsPage();
  display.display();
}

// ---------- Logique ----------
void gererBoutons() {
  static unsigned long dernierAppui = 0;
  if (millis() - dernierAppui < 200) return;   // anti-rebond
  if (digitalRead(BTN_RIGHT) == LOW) {
    page = (page + 1) % NB_PAGES;
    dernierAppui = millis(); besoinAffichage = true;
  } else if (digitalRead(BTN_LEFT) == LOW) {
    page = (page + NB_PAGES - 1) % NB_PAGES;
    dernierAppui = millis(); besoinAffichage = true;
  }
}

void battementLed(unsigned long now) {
  digitalWrite(LED_PIN, HIGH);
  ledAllumee = true;
  debutImpulsion = now;
  besoinAffichage = true;
}

void gererLed(unsigned long now) {
  if (ledAllumee && now - debutImpulsion >= IMPULSION_MS) {
    digitalWrite(LED_PIN, LOW);
    ledAllumee = false;
    besoinAffichage = true;
  }
}

void lirePouls(unsigned long now) {
  if (!poulsOk) return;
  long ir = pouls.getIR();

  if (ir < SEUIL_DOIGT) {                      // pas de doigt
    bpm = 0; nbMesures = 0; idx = 0; dernierBattement = 0;
    return;
  }

  if (checkForBeat(ir)) {
    if (dernierBattement > 0) {
      float b = 60000.0 / (now - dernierBattement);
      if (b > 30 && b < 220) {                 // rejette les valeurs aberrantes
        hist[idx] = b;
        idx = (idx + 1) % TAILLE;
        if (nbMesures < TAILLE) nbMesures++;
        float somme = 0;
        for (byte i = 0; i < nbMesures; i++) somme += hist[i];
        bpm = (int)(somme / nbMesures);
      }
    }
    dernierBattement = now;
    battementLed(now);
  }
}

void lireMPU(unsigned long now) {
  static unsigned long derniere = 0;
  if (!mpuOk || now - derniere < 50) return;   // 20 Hz
  derniere = now;
  sensors_event_t a, g, t;
  mpu.getEvent(&a, &g, &t);
  ax = a.acceleration.x; ay = a.acceleration.y; az = a.acceleration.z;
}

void rafraichirEcran(unsigned long now) {
  static unsigned long dernier = 0;
  if (besoinAffichage || now - dernier >= 300) {
    afficher();
    dernier = now;
    besoinAffichage = false;
  }
}

// ---------- Setup / loop ----------
void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  pinMode(BTN_LEFT, INPUT_PULLUP);
  pinMode(BTN_RIGHT, INPUT_PULLUP);
  Wire.begin(PIN_SDA, PIN_SCL);

  if (!display.begin(SSD1306_SWITCHCAPVCC, OLED_ADDR)) {
    Serial.println("OLED introuvable");
    while (true) delay(1000);
  }
  afficher();

  mpuOk = mpu.begin();
  Serial.println(mpuOk ? "MPU6050 OK" : "MPU6050 absent");

  poulsOk = pouls.begin(Wire, I2C_SPEED_FAST);
  if (poulsOk) {
    pouls.setup();                        // réglages par défaut
    pouls.setPulseAmplitudeRed(0x0A);
    pouls.setPulseAmplitudeGreen(0);
  }
  Serial.println(poulsOk ? "MAX30102 OK" : "MAX30102 absent");

  WiFi.begin(ssid, password);
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 15000) delay(250);
  Serial.println(WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString() : "Wi-Fi KO");

  server.on("/", handleRoot);
  server.on("/data", handleData);
  server.begin();
  besoinAffichage = true;
}

void loop() {
  unsigned long now = millis();
  server.handleClient();
  gererBoutons();
  lirePouls(now);
  lireMPU(now);
  gererLed(now);
  rafraichirEcran(now);

  static unsigned long dernierLog = 0;
  if (now - dernierLog >= 500) {
    dernierLog = now;
    Serial.printf("page=%d BPM=%d | X:%.2f Y:%.2f Z:%.2f\n", page, bpm, ax, ay, az);
  }
}