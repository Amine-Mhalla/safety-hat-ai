// rfid_checkpoint.ino - RFID gate between two zones (ESP32-S3 + RC522).
//
// Every time a worker scans their card, they move to the other zone:
//   Entrance -> Tunnel A (entering), next scan Tunnel A -> Entrance (leaving).
// Lines starting with "@" are for the dashboard (dashboard.py) on the laptop.
// The Serial Monitor (115200) shows if the card was read, who it is, the zone change and
// who is in each zone. The change can also be sent to a supervisor ESP32 with ESP-NOW.
//
// Wiring RC522 -> ESP32-S3 (pins chosen so they do NOT clash with the hat: 4 = MQ-2, 5 = button,
// 6 = LED, 7 = buzzer, 8/9 = MPU6050):
//   3.3V -> 3V3 (NOT 5V)    GND -> GND
//   SDA (SS) -> GPIO5       SCK -> GPIO18     MOSI -> GPIO4      MISO -> GPIO40
//   RST -> GPIO42           IRQ -> not connected   (this gate ESP32 is NOT the hat, so 4/5 are free here)
// Library: "MFRC522" by GithubCommunity (Library Manager).

#include <WiFi.h>
#include <esp_now.h>
#include <SPI.h>
#include <MFRC522.h>

// ---------------- pins ----------------
const int PIN_SS   = 5;
const int PIN_SCK  = 18;
const int PIN_MOSI = 4;
const int PIN_MISO = 40;
const int PIN_RST  = 42;

MFRC522 rfid(PIN_SS, PIN_RST);

// ---------------- the two zones of this gate ----------------
// names must match the zones of the dashboard map (dashboard.py): Entrance, Tunnel A, Storage, Workshop
const char* ZONE_NAME[2] = {"Entrance", "Tunnel A"};
const char* CHECKPOINT = "Gate Entrance/Tunnel A";

// ---------------- workers: card UID -> ID, name, current zone ----------------
// Add a new card: scan it, copy the "UID" printed for the unknown card into this list.
struct Worker {
  const char* uid;
  int id;
  const char* name;
  int zone;            // 0 = Zone A, 1 = Zone B (everybody starts in Zone A)
};
Worker workers[] = {
  {"3941CE06", 1, "Worker 1", 0},   // our card (new, was D739D206)
  {"A3B72219", 2, "Worker 2", 0},
  {"84D16AC3", 3, "Worker 3", 0},
  {"57120F88", 4, "Worker 4", 0},
};
const int N_WORKERS = sizeof(workers) / sizeof(workers[0]);

// ---------------- ESP-NOW: send every scan to the supervisor ESP32 ----------------
// The supervisor ESP32 runs firmware/supervisor_receiver: it prints a ready-to-paste line
//   uint8_t supervisorMAC[] = {0x.., ...};   -> paste it here, replacing the line below.
const bool USE_ESPNOW = true;
uint8_t supervisorMAC[] = {0x7C, 0x4F, 0xAD, 0xB6, 0x20, 0x64};   // supervisor ESP32 (7C:4F:AD:B6:20:64, from its USB serial number). Helmet is 7C:4F:AD:B7:71:40, not used here

// SAME structure in supervisor_receiver.ino (do not change one without the other)
typedef struct {
  char type[6];          // "ZONE" = a worker passed the gate, "CARD" = unknown card refused
  int workerID;          // 0 for an unknown card
  char uid[16];
  char checkpoint[24];
  char fromZone[16];
  char toZone[16];
} GateMsg;

void sendToSupervisor(const char* type, int id, const String& uid, const char* from, const char* to) {
  if (!USE_ESPNOW) return;
  GateMsg msg = {};
  strncpy(msg.type, type, sizeof(msg.type) - 1);
  msg.workerID = id;
  strncpy(msg.uid, uid.c_str(), sizeof(msg.uid) - 1);
  strncpy(msg.checkpoint, CHECKPOINT, sizeof(msg.checkpoint) - 1);
  strncpy(msg.fromZone, from, sizeof(msg.fromZone) - 1);
  strncpy(msg.toZone, to, sizeof(msg.toZone) - 1);
  esp_now_send(supervisorMAC, (uint8_t*)&msg, sizeof(msg));
}

#include <esp_idf_version.h>
#if ESP_IDF_VERSION_MAJOR > 5 || (ESP_IDF_VERSION_MAJOR == 5 && ESP_IDF_VERSION_MINOR >= 5)
void onDataSent(const esp_now_send_info_t* info, esp_now_send_status_t status) {    // ESP32 core 3.3+
#else
void onDataSent(const uint8_t* mac, esp_now_send_status_t status) {                 // older cores
#endif
  Serial.println(status == ESP_NOW_SEND_SUCCESS ? "  ESP-NOW: sent to supervisor"
                                                : "  ESP-NOW: send FAILED (supervisor off or wrong MAC)");
}

void setupEspNow() {
  WiFi.mode(WIFI_STA);
  Serial.print("This checkpoint's MAC: ");
  Serial.println(WiFi.macAddress());
  if (!USE_ESPNOW) return;
  if (esp_now_init() != ESP_OK) { Serial.println("ESP-NOW init FAILED"); return; }
  esp_now_register_send_cb(onDataSent);
  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, supervisorMAC, 6);
  peer.channel = 0;
  peer.encrypt = false;
  if (esp_now_add_peer(&peer) != ESP_OK) Serial.println("Failed to add the supervisor as peer");
}

// ---------------- helpers ----------------
String readUid() {
  String uid = "";
  for (byte i = 0; i < rfid.uid.size; i++) {
    if (rfid.uid.uidByte[i] < 0x10) uid += "0";
    uid += String(rfid.uid.uidByte[i], HEX);
  }
  uid.toUpperCase();
  return uid;
}

Worker* findWorker(const String& uid) {
  for (int i = 0; i < N_WORKERS; i++)
    if (uid == workers[i].uid) return &workers[i];
  return nullptr;
}

void printZones() {
  for (int z = 0; z < 2; z++) {
    Serial.print("  ");
    Serial.print(ZONE_NAME[z]);
    Serial.print(": ");
    int n = 0;
    for (int i = 0; i < N_WORKERS; i++)
      if (workers[i].zone == z) { if (n++) Serial.print(", "); Serial.print(workers[i].name); }
    if (n == 0) Serial.print("(empty)");
    Serial.println();
  }
}

// ---------------- setup / loop ----------------
void setup() {
  Serial.begin(115200);
  delay(1500);
  SPI.begin(PIN_SCK, PIN_MISO, PIN_MOSI, PIN_SS);
  rfid.PCD_Init();
  delay(50);

  Serial.println("\n========================");
  Serial.println("RFID CHECKPOINT");
  Serial.println("========================");
  byte v = rfid.PCD_ReadRegister(MFRC522::VersionReg);
  if (v == 0x00 || v == 0xFF) {
    Serial.println("RC522 NOT FOUND: check 3.3V, GND, SDA=5, SCK=18, MOSI=4, MISO=40, RST=42");
  } else {
    Serial.print("RC522 found (version 0x");
    Serial.print(v, HEX);
    Serial.println(")");
  }
  setupEspNow();
  Serial.print("Checkpoint: ");
  Serial.println(CHECKPOINT);
  printZones();
  for (int i = 0; i < N_WORKERS; i++)                                             // starting zones for dashboard.py
    Serial.printf("@ZONE,%d,%s,%s\n", workers[i].id, ZONE_NAME[workers[i].zone], ZONE_NAME[workers[i].zone]);
  Serial.println("Waiting for a card...");
}

void loop() {
  if (!rfid.PICC_IsNewCardPresent()) { delay(50); return; }
  if (!rfid.PICC_ReadCardSerial()) return;

  String uid = readUid();
  Serial.println("\n-----------------------");
  Serial.print("CARD READ  UID: ");
  Serial.println(uid);
  Serial.printf("@CARD,%s,%d\n", uid.c_str(), findWorker(uid) ? 1 : 0);   // line for dashboard.py

  Worker* w = findWorker(uid);
  if (w == nullptr) {
    Serial.println("UNKNOWN CARD -> access refused");
    Serial.println("To add it, copy this UID into the workers[] list.");
    sendToSupervisor("CARD", 0, uid, "", "");
  } else {
    int from = w->zone, to = 1 - w->zone;
    w->zone = to;
    Serial.print(w->name);
    Serial.print(" (ID ");
    Serial.print(w->id);
    Serial.print("): ");
    Serial.print(ZONE_NAME[from]);
    Serial.print(" -> ");
    Serial.println(ZONE_NAME[to]);
    printZones();
    Serial.printf("@ZONE,%d,%s,%s\n", w->id, ZONE_NAME[from], ZONE_NAME[to]);   // line for dashboard.py

    sendToSupervisor("ZONE", w->id, uid, ZONE_NAME[from], ZONE_NAME[to]);
  }

  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
  delay(1500);      // one scan = one move (avoids double moves if the card stays on the reader)
}
