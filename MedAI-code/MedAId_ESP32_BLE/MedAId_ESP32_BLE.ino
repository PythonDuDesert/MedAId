#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <Adafruit_MPU6050.h>
#include <Adafruit_Sensor.h>
#include <WiFi.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>
#include <WebServer.h>
#include <HTTPClient.h>
#include <time.h>
#include <math.h>
#include "MAX30105.h"
#include "heartRate.h"

// ---------- Bluetooth Low Energy (ESP32 DevKit V1 / ESP32 classique) ----------
// Compatible avec le dashboard Web MedAId et son protocole JSON v1.
// Ces UUID doivent rester identiques dans MedAId-backend/site/app.js.
#define BLE_DEVICE_NAME  "MedAId"
#define BLE_SERVICE_UUID "7b6e0001-7f2a-4b9d-9c3e-6a1d5e4f0001"
#define BLE_DATA_UUID    "7b6e0002-7f2a-4b9d-9c3e-6a1d5e4f0001"
const unsigned long PERIODE_BLE_MS = 1000;  // une notification JSON par seconde

BLEServer* bleServer = nullptr;
BLECharacteristic* bleDataCharacteristic = nullptr;
volatile bool bleClientConnected = false;
volatile bool bleAlertPending = false;
float bleAccG = 1.0f;
float bleAngleDeg = 0.0f;
unsigned long dernierEnvoiBle = 0;

const char* ssid = "Trojan Horse";
const char* password = "";

// ---------- Backend (voir MedAId-backend/README.md) ----------
// Adresse IP du PC qui fait tourner l'API (ipconfig -> "Adresse IPv4"), pas localhost.
const char* SERVER_URL = "http://10.174.118.240:8000/api/v1/measures";
const char* DEVICE_ID = "bracelet-01";
const char* DEVICE_TOKEN = "zdB5jMA839nRTNsNZ159jJF1Tzckg3GN";   // affiché par: python register_device.py bracelet-01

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

// Envoi au backend
const unsigned long PERIODE_MPU_MS = 20;      // 50 Hz (P4)
const unsigned long FENETRE_MS     = 1000;    // une mesure envoyée par seconde
const unsigned long PAUSE_ALERTE_MS = 2000;   // pas plus d'un envoi immédiat toutes les 2 s
const float ACC_ALERTE_G = 2.5;               // même seuil que le backend (ACC_ALERT_G)
const float G_TERRE = 9.80665;
#define TAILLE_FILE 30      // mesures en attente entre loop() et la tâche d'envoi
#define MAX_ATTENTE 60      // mesures gardées si le Wi-Fi ou le serveur tombe (~1 min)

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

// Une mesure envoyée au backend (champ NAN ou bpm 0 -> null dans le JSON)
struct Mesure {
  uint32_t t;      // secondes UTC (NTP)
  int16_t bpm;
  float angle;     // degrés
  float acc;       // g, pic de la seconde
  bool alerte;
};

QueueHandle_t fileMesures;
volatile int dernierCodeHttp = 0;   // 201 = OK, <0 = erreur réseau

// Fenêtre d'une seconde en cours
float fenMaxG = 0, fenSin = 0, fenCos = 0;
int fenN = 0;
bool fenAlerte = false;
unsigned long fenDebut = 0, dernierAlerteImm = 0;

// ---------- Serveur BLE ----------
class MedAIdBleServerCallbacks : public BLEServerCallbacks {
  void onConnect(BLEServer* server) override {
    bleClientConnected = true;
    Serial.println("BLE : client connecte");
  }

  void onDisconnect(BLEServer* server) override {
    bleClientConnected = false;
    Serial.println("BLE : client deconnecte, reprise advertising");
    BLEDevice::startAdvertising();
  }
};

void initialiserBluetooth() {
  BLEDevice::init(BLE_DEVICE_NAME);
  BLEDevice::setMTU(185);  // autorise un paquet JSON complet en notification

  bleServer = BLEDevice::createServer();
  bleServer->setCallbacks(new MedAIdBleServerCallbacks());

  BLEService* service = bleServer->createService(BLE_SERVICE_UUID);
  bleDataCharacteristic = service->createCharacteristic(
    BLE_DATA_UUID,
    BLECharacteristic::PROPERTY_READ | BLECharacteristic::PROPERTY_NOTIFY
  );
  bleDataCharacteristic->addDescriptor(new BLE2902());
  bleDataCharacteristic->setValue("{\"state\":\"INITIALISATION\"}");
  service->start();

  BLEAdvertising* advertising = BLEDevice::getAdvertising();
  advertising->addServiceUUID(BLE_SERVICE_UUID);
  advertising->setScanResponse(true);
  BLEDevice::startAdvertising();

  Serial.println("BLE MedAId pret : service GATT en advertising");
}

void envoyerNotificationBle(unsigned long now) {
  if (!bleClientConnected || bleDataCharacteristic == nullptr) return;
  if (now - dernierEnvoiBle < PERIODE_BLE_MS) return;
  dernierEnvoiBle = now;

  // JSON attendu par le dashboard : bpm, acc (g), angle (degres),
  // alerte, state et axes x/y/z (m/s2).
  char json[192];
  bool alerte = bleAlertPending;
  snprintf(json, sizeof(json),
    "{\"device_id\":\"%s\",\"bpm\":%d,\"acc\":%.2f,\"angle\":%.1f,\"alerte\":%s,\"state\":\"%s\",\"x\":%.2f,\"y\":%.2f,\"z\":%.2f}",
    DEVICE_ID, bpm, bleAccG, bleAngleDeg,
    alerte ? "true" : "false",
    alerte ? "ALERTE" : "NORMAL",
    ax, ay, az
  );

  bleDataCharacteristic->setValue((uint8_t*)json, strlen(json));
  bleDataCharacteristic->notify();
  if (alerte) bleAlertPending = false;
  Serial.printf("BLE NOTIFY : %s\n", json);
}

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

bool heureValide() {
  return time(nullptr) > 1700000000;   // NTP synchronisé (sinon on est en 1970)
}

// Ferme la fenêtre d'une seconde et la passe à la tâche d'envoi
void cloturerFenetre(unsigned long now) {
  if (heureValide()) {
    Mesure m;
    m.t = (uint32_t)time(nullptr);
    m.bpm = bpm;                                       // 0 = pas de doigt -> null
    m.acc = fenN ? fminf(fenMaxG, 16.0f) : NAN;        // le backend refuse > 16 g
    m.angle = fenN ? atan2f(fenSin, fenCos) * 180.0f / PI : NAN;
    m.alerte = fenAlerte;
    if (xQueueSend(fileMesures, &m, 0) != pdTRUE) {    // file pleine: on jette la plus ancienne
      Mesure vieille;
      xQueueReceive(fileMesures, &vieille, 0);
      xQueueSend(fileMesures, &m, 0);
    }
  }
  fenMaxG = 0; fenSin = 0; fenCos = 0; fenN = 0; fenAlerte = false;
  fenDebut = now;
}

void lireMPU(unsigned long now) {
  static unsigned long derniere = 0;
  if (!mpuOk || now - derniere < PERIODE_MPU_MS) return;
  derniere = now;
  sensors_event_t a, g, t;
  mpu.getEvent(&a, &g, &t);
  ax = a.acceleration.x; ay = a.acceleration.y; az = a.acceleration.z;

  // Norme en g (≈1 au repos) et inclinaison du poignet (roulis)
  float normeG = sqrtf(ax * ax + ay * ay + az * az) / G_TERRE;
  float angle = atan2f(ay, az);
  bleAccG = normeG;
  bleAngleDeg = angle * 180.0f / PI;
  fenSin += sinf(angle); fenCos += cosf(angle);       // moyenne circulaire (pas de saut à ±180°)
  fenN++;
  if (normeG > fenMaxG) fenMaxG = normeG;

  if (normeG >= ACC_ALERTE_G) {
    fenAlerte = true;
    bleAlertPending = true;
    if (now - dernierAlerteImm >= PAUSE_ALERTE_MS) {  // envoi immédiat, sans attendre la fin de la seconde
      dernierAlerteImm = now;
      cloturerFenetre(now);
    }
  }
}

// ---------- Envoi au backend (tâche séparée, sur le cœur 0) ----------
// loop() tourne sur le cœur 1 : un serveur lent ne fait jamais rater de battement.

int ecrireMesure(char* buf, size_t n, const Mesure& m) {
  char ts[24], sBpm[8], sAngle[12], sAcc[12];
  time_t tt = m.t;
  struct tm tmv;
  gmtime_r(&tt, &tmv);
  strftime(ts, sizeof ts, "%Y-%m-%dT%H:%M:%SZ", &tmv);
  if (m.bpm > 0) snprintf(sBpm, sizeof sBpm, "%d", m.bpm); else strcpy(sBpm, "null");
  if (isnan(m.angle)) strcpy(sAngle, "null"); else snprintf(sAngle, sizeof sAngle, "%.1f", m.angle);
  if (isnan(m.acc)) strcpy(sAcc, "null"); else snprintf(sAcc, sizeof sAcc, "%.2f", m.acc);
  return snprintf(buf, n, "{\"t\":\"%s\",\"bpm\":%s,\"angle\":%s,\"acc\":%s,\"alerte\":%s}",
                  ts, sBpm, sAngle, sAcc, m.alerte ? "true" : "false");
}

int envoyerLot(const Mesure* lot, int nb) {
  String corps;
  corps.reserve(nb * 96 + 2);
  corps += '[';
  char item[128];
  for (int i = 0; i < nb; i++) {
    if (i) corps += ',';
    ecrireMesure(item, sizeof item, lot[i]);
    corps += item;
  }
  corps += ']';

  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(3000);
  if (!http.begin(SERVER_URL)) return -1;
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-Id", DEVICE_ID);
  http.addHeader("X-Device-Token", DEVICE_TOKEN);
  int code = http.POST(corps);
  http.end();
  return code;
}

void tacheEnvoi(void*) {
  static Mesure attente[MAX_ATTENTE];
  int nb = 0;
  Mesure m;
  for (;;) {
    // Attend une nouvelle mesure (ou 2 s pour réessayer ce qui est en attente)
    TickType_t delai = nb ? pdMS_TO_TICKS(2000) : portMAX_DELAY;
    while (xQueueReceive(fileMesures, &m, delai) == pdTRUE) {
      if (nb == MAX_ATTENTE) {                          // tampon plein: on jette la plus ancienne
        memmove(attente, attente + 1, (MAX_ATTENTE - 1) * sizeof(Mesure));
        nb--;
      }
      attente[nb++] = m;
      delai = 0;                                        // vide la file sans attendre
    }
    if (nb == 0 || WiFi.status() != WL_CONNECTED) continue;

    int code = envoyerLot(attente, nb);
    dernierCodeHttp = code;
    if (code == 201) {
      nb = 0;
    } else if (code >= 400 && code < 500) {             // refusé (token, format): réessayer ne sert à rien
      Serial.printf("Backend a refusé %d mesure(s), code %d%s\n", nb, code,
                    code == 401 ? " (DEVICE_ID / DEVICE_TOKEN ?)" : "");
      nb = 0;
    } else {                                            // réseau ou serveur: on garde et on réessaie
      Serial.printf("Envoi échoué (%d), %d mesure(s) en attente\n", code, nb);
      vTaskDelay(pdMS_TO_TICKS(2000));
    }
  }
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
  if (mpuOk) mpu.setAccelerometerRange(MPU6050_RANGE_16_G);   // sinon ±2 g: le seuil 2,5 g n'est jamais atteint
  Serial.println(mpuOk ? "MPU6050 OK" : "MPU6050 absent");

  poulsOk = pouls.begin(Wire, I2C_SPEED_FAST);
  if (poulsOk) {
    pouls.setup();                        // réglages par défaut
    pouls.setPulseAmplitudeRed(0x0A);
    pouls.setPulseAmplitudeGreen(0);
  }
  Serial.println(poulsOk ? "MAX30102 OK" : "MAX30102 absent");

  // BLE reste disponible meme si le Wi-Fi ou le backend est indisponible.
  initialiserBluetooth();

  WiFi.begin(ssid, password);
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 15000) delay(250);
  Serial.println(WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString() : "Wi-Fi KO");

  // Heure UTC par NTP (se synchronise aussi plus tard si le Wi-Fi arrive après)
  configTime(0, 0, "pool.ntp.org", "time.google.com");

  server.on("/", handleRoot);
  server.on("/data", handleData);
  server.begin();

  fileMesures = xQueueCreate(TAILLE_FILE, sizeof(Mesure));
  xTaskCreatePinnedToCore(tacheEnvoi, "envoi", 8192, nullptr, 1, nullptr, 0);
  fenDebut = millis();
  besoinAffichage = true;
}

void loop() {
  unsigned long now = millis();
  server.handleClient();
  gererBoutons();
  lirePouls(now);
  lireMPU(now);
  envoyerNotificationBle(now);
  gererLed(now);
  rafraichirEcran(now);
  if (now - fenDebut >= FENETRE_MS) cloturerFenetre(now);

  static unsigned long dernierLog = 0;
  if (now - dernierLog >= 500) {
    dernierLog = now;
    Serial.printf("page=%d BPM=%d | X:%.2f Y:%.2f Z:%.2f | heure %s | envoi %d\n",
                  page, bpm, ax, ay, az, heureValide() ? "OK" : "en attente NTP", dernierCodeHttp);
  }
}