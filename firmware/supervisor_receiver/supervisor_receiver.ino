// supervisor_receiver.ino - the SUPERVISOR's ESP32: receives the gate scans AND the helmet messages over ESP-NOW (no WiFi
// router needed) and passes them to dashboard.py on the supervisor's laptop through USB.
//
//   Laptop B: ESP32 #1 + RC522 (rfid_checkpoint.ino)  --ESP-NOW-->  ESP32 #2 (this sketch) --USB--> Laptop A: dashboard.py
//
// 1. Tools > USB CDC On Boot = Enabled. Upload this to the supervisor's ESP32, open the Serial Monitor (115200),
//    press RST. It prints on both USB-C connectors.
// 2. Copy the line  "uint8_t supervisorMAC[] = {...};"  it prints into rfid_checkpoint.ino and upload that
//    to the gate ESP32.
// 3. Close the Serial Monitor and run on this laptop:  python dashboard.py --supervisor COMx
//
// Output lines (same as the gate prints itself, so dashboard.py understands them):
//   @ZONE,<worker id>,<from>,<to>      @CARD,<uid>,<1 known / 0 unknown>      # ... = information

#include <WiFi.h>
#include <esp_now.h>
#include <esp_idf_version.h>

// Print on BOTH USB-C connectors of the ESP32-S3 (with Tools > USB CDC On Boot = Enabled):
// Serial = connector "USB", Serial0 = connector "COM". So it works whichever one the cable is in.
#if ARDUINO_USB_CDC_ON_BOOT
#define LOGF(...) do { Serial.printf(__VA_ARGS__); Serial0.printf(__VA_ARGS__); } while (0)
#else
#define LOGF(...) Serial.printf(__VA_ARGS__)
#endif

// SAME structure as in rfid_checkpoint.ino
typedef struct {
  char type[6];
  int workerID;
  char uid[16];
  char checkpoint[24];
  char fromZone[16];
  char toZone[16];
} GateMsg;

// messages are copied here by the radio callback and printed in loop() (printing inside the callback is unsafe)
const int QN = 16;
GateMsg inbox[QN];
volatile int qHead = 0, qTail = 0;
volatile uint32_t badSize = 0;

// helmet messages: text "H<topic> <json>" (see espnowSend() in tsyp_helmet.ino)
const int HQN = 16;
char hInbox[HQN][250];
volatile int hHead = 0, hTail = 0;

void store(const uint8_t* data, int len) {
  if (len >= 2 && data[0] == 'H') {               // from the helmet
    int next = (hHead + 1) % HQN;
    if (next == hTail) return;
    int n = min(len - 1, 249);
    memcpy(hInbox[hHead], data + 1, n);
    hInbox[hHead][n] = 0;
    hHead = next;
    return;
  }
  if (len != sizeof(GateMsg)) { badSize++; return; }
  int next = (qHead + 1) % QN;
  if (next == qTail) return;                      // full: drop (cannot happen at human scan speed)
  memcpy(&inbox[qHead], data, sizeof(GateMsg));
  qHead = next;
}

#if ESP_IDF_VERSION_MAJOR >= 5
void onReceive(const esp_now_recv_info_t* info, const uint8_t* data, int len) { store(data, len); }   // ESP32 core 3.x
#else
void onReceive(const uint8_t* mac, const uint8_t* data, int len) { store(data, len); }                // ESP32 core 2.x
#endif

void printMac() {
  uint8_t m[6];
  WiFi.macAddress(m);
  LOGF("# SUPERVISOR MAC: %02X:%02X:%02X:%02X:%02X:%02X\n", m[0], m[1], m[2], m[3], m[4], m[5]);
  LOGF("# paste into rfid_checkpoint.ino:  uint8_t supervisorMAC[] = {0x%02X, 0x%02X, 0x%02X, 0x%02X, 0x%02X, 0x%02X};\n",
                m[0], m[1], m[2], m[3], m[4], m[5]);
}

void setup() {
  Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
  Serial0.begin(115200);
#endif
  delay(1500);
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  delay(100);
  LOGF("# ===== SUPERVISOR RECEIVER (ESP-NOW) =====\n");
  printMac();
  if (esp_now_init() != ESP_OK) {
    LOGF("# ESP-NOW init FAILED\n");
    return;
  }
  esp_now_register_recv_cb(onReceive);
  LOGF("# waiting for the gate...\n");
}

uint32_t lastMac = 0, lastBad = 0;

void loop() {
  while (qTail != qHead) {
    GateMsg m = inbox[qTail];
    qTail = (qTail + 1) % QN;
    if (strncmp(m.type, "ZONE", 4) == 0) {
      LOGF("# gate '%s': worker %d %s -> %s\n", m.checkpoint, m.workerID, m.fromZone, m.toZone);
      LOGF("@CARD,%s,1\n", m.uid);
      LOGF("@ZONE,%d,%s,%s\n", m.workerID, m.fromZone, m.toZone);
    } else {
      LOGF("# gate '%s': UNKNOWN CARD %s refused\n", m.checkpoint, m.uid);
      LOGF("@CARD,%s,0\n", m.uid);
    }
  }
  while (hTail != hHead) {                          // helmet: same line as the helmet prints on its own USB
    LOGF("# %s\n", hInbox[hTail]);
    hTail = (hTail + 1) % HQN;
  }
  if (badSize != lastBad) {
    lastBad = badSize;
    LOGF("# received a message of the wrong size: is the gate running the SAME rfid_checkpoint.ino version?\n");
  }
  if (millis() - lastMac > 15000) {                 // repeat the MAC, in case the Serial Monitor was opened late
    lastMac = millis();
    printMac();
  }
  delay(10);
}
