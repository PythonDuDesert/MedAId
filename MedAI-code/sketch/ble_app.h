// ---------- Bluetooth : compatibilité avec l'appli de l'autre groupe ----------
// Leur appli Android (MedAid gateway) se connecte au bracelet en Bluetooth Low Energy,
// puis envoie les mesures au serveur depuis le téléphone. Ce fichier reprend exactement
// leur protocole (lib/services/bracelet_packet.dart de leur appli) :
//
//   nom annoncé      "MedAid-XXXX"
//   service          7d3a0001-5b2c-4e8f-9a61-3c0f8e2d4b17
//   mesures (notif)  7d3a0002-...  paquet de 17 octets, 1 par seconde
//   événements       7d3a0003-...  paquet de 10 octets ("je vais bien" = bouton)
//   commandes (écr.) 7d3a0004-...  [1, 1, couleur] allume l'alerte, [1, 2, 0] l'arrête
//
// Pas de caractéristique 7d3a0005 : le bracelet ne demande pas d'appairage par code.
// Tous les entiers sont en little-endian.
#pragma once
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLE2902.h>

#define APP_SERVICE   "7d3a0001-5b2c-4e8f-9a61-3c0f8e2d4b17"
#define APP_MESURE    "7d3a0002-5b2c-4e8f-9a61-3c0f8e2d4b17"
#define APP_EVENEMENT "7d3a0003-5b2c-4e8f-9a61-3c0f8e2d4b17"
#define APP_COMMANDE  "7d3a0004-5b2c-4e8f-9a61-3c0f8e2d4b17"

// Ce que l'appli demande d'afficher (même ordre que leur enum BoardAlert)
enum AlerteAppli : uint8_t { ALERTE_AUCUNE = 0, ALERTE_JAUNE = 1, ALERTE_ROUGE = 2, ALERTE_TECHNIQUE = 3 };

// Niveaux d'activité de leur protocole: still, rest, light, intense
enum Activite : uint8_t { ACT_IMMOBILE = 0, ACT_REPOS = 1, ACT_LEGERE = 2, ACT_INTENSE = 3 };

namespace appble {

BLECharacteristic *cMesure = nullptr, *cEvenement = nullptr, *cCommande = nullptr;
volatile bool connecte = false;
volatile uint8_t alerte = ALERTE_AUCUNE;     // écrit par l'appli, lu par loop()
volatile bool alerteChangee = false;
uint16_t seqMesure = 0, seqEvenement = 0;
char nom[16];

// Mesures gardées quand ni le téléphone ni le Wi-Fi ne peuvent les recevoir,
// envoyées (avec leur âge) dès que l'appli s'abonne aux mesures.
const int GARDE_MAX = 60;
struct Paquet { uint8_t o[17]; uint32_t creeMs; };
Paquet garde[GARDE_MAX];
int nbGarde = 0, debutGarde = 0;

void u16(uint8_t* p, uint16_t v) { p[0] = v & 0xFF; p[1] = v >> 8; }
void u32(uint8_t* p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (v >> (8 * i)) & 0xFF; }

bool abonne(BLECharacteristic* c) {
  if (!connecte || !c) return false;
  BLE2902* d = (BLE2902*)c->getDescriptorByUUID(BLEUUID((uint16_t)0x2902));
  return d && d->getNotifications();
}

class Serveur : public BLEServerCallbacks {
  void onConnect(BLEServer*) override { connecte = true; }
  void onDisconnect(BLEServer* s) override {
    connecte = false;
    s->getAdvertising()->start();             // se laisse retrouver par l'appli
  }
};

class Commandes : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic* c) override {
    String v = c->getValue();
    if (v.length() != 3 || (uint8_t)v[0] != 1) return;     // autre version: ignoré
    uint8_t type = v[1], valeur = v[2];
    if (type == 1 && valeur <= ALERTE_TECHNIQUE) alerte = valeur;
    else if (type == 2) alerte = ALERTE_AUCUNE;            // "arrêter l'alarme"
    else return;
    alerteChangee = true;
  }
};

void demarrer() {
  uint64_t mac = ESP.getEfuseMac();
  snprintf(nom, sizeof nom, "MedAid-%02X%02X", (uint8_t)(mac >> 32), (uint8_t)(mac >> 40));
  BLEDevice::init(nom);
  BLEServer* serveur = BLEDevice::createServer();
  serveur->setCallbacks(new Serveur());
  BLEService* svc = serveur->createService(APP_SERVICE);

  cMesure = svc->createCharacteristic(APP_MESURE, BLECharacteristic::PROPERTY_NOTIFY | BLECharacteristic::PROPERTY_READ);
  cMesure->addDescriptor(new BLE2902());
  cEvenement = svc->createCharacteristic(APP_EVENEMENT, BLECharacteristic::PROPERTY_NOTIFY | BLECharacteristic::PROPERTY_READ);
  cEvenement->addDescriptor(new BLE2902());
  cCommande = svc->createCharacteristic(APP_COMMANDE, BLECharacteristic::PROPERTY_WRITE | BLECharacteristic::PROPERTY_WRITE_NR);
  cCommande->setCallbacks(new Commandes());
  svc->start();

  // L'UUID du service dans l'annonce (l'appli filtre dessus), le nom dans la réponse
  // au scan (les deux ensemble dépassent les 31 octets d'une annonce).
  BLEAdvertising* pub = BLEDevice::getAdvertising();
  BLEAdvertisementData annonce, reponse;
  annonce.setFlags(0x06);                     // LE General Discoverable, pas de BR/EDR
  annonce.setCompleteServices(BLEUUID(APP_SERVICE));
  reponse.setName(nom);
  pub->setAdvertisementData(annonce);
  pub->setScanResponseData(reponse);
  pub->start();
  Serial.printf("Bluetooth: annonce sous le nom %s\n", nom);
}

// Paquet de mesure de 17 octets (voir MeasurementPacket.decode dans leur appli)
void construireMesure(uint8_t* o, int bpm, bool chute, Activite act, uint8_t qualite) {
  o[0] = 1;                                   // version du protocole
  u16(o + 1, seqMesure++);
  u32(o + 3, millis());                       // horloge du bracelet (le téléphone date la mesure)
  o[7] = chute ? 0x01 : 0x00;                 // bit 0 chute, bit 2 sommeil, bit 3 coeur simulé
  o[8] = bpm > 0 && bpm < 256 ? bpm : 0;      // 0 = pas de valeur
  o[9] = 0;                                   // SpO2 : pas mesurée par notre montre
  o[10] = 0xFF; o[11] = 0x7F;                 // 0x7FFF = pas de température
  o[12] = act;
  o[13] = qualite;                            // 0..100
  o[14] = 0xFF;                               // > 100 = batterie inconnue
  u16(o + 15, 0);                             // âge en secondes (0 = mesure en direct)
}

void garder(const uint8_t* o) {
  int i = (debutGarde + nbGarde) % GARDE_MAX;
  if (nbGarde == GARDE_MAX) debutGarde = (debutGarde + 1) % GARDE_MAX; else nbGarde++;
  memcpy(garde[i].o, o, 17);
  garde[i].creeMs = millis();
}

// Envoie au téléphone, sinon garde la mesure si elle n'a pas pu partir autrement.
void envoyerMesure(uint8_t* o, bool partieParWifi) {
  if (abonne(cMesure)) {
    cMesure->setValue(o, 17);
    cMesure->notify();
  } else if (!partieParWifi) {
    garder(o);
  }
}

// Vide les mesures gardées dès que l'appli s'abonne (leur âge dit quand elles ont été prises).
void viderGarde() {
  static bool etaitAbonne = false;
  bool a = abonne(cMesure);
  if (a && !etaitAbonne) {
    while (nbGarde > 0) {
      Paquet& p = garde[debutGarde];
      uint32_t age = (millis() - p.creeMs) / 1000;
      u16(p.o + 15, age > 0xFFFF ? 0xFFFF : age);
      cMesure->setValue(p.o, 17);
      cMesure->notify();
      debutGarde = (debutGarde + 1) % GARDE_MAX;
      nbGarde--;
      delay(15);                              // laisse passer chaque notification
    }
  }
  etaitAbonne = a;
}

// Paquet d'événement de 10 octets: 1 = "je vais bien", 2 = chute, 3 = pong
void envoyerEvenement(uint8_t type) {
  if (!abonne(cEvenement)) return;
  uint8_t o[10];
  o[0] = 1; o[1] = type;
  u16(o + 2, seqEvenement++);
  u32(o + 4, millis());
  u16(o + 8, 0);
  cEvenement->setValue(o, 10);
  cEvenement->notify();
}

}  // namespace appble
