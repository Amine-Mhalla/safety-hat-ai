// wiring_check.ino - finds out WHICH ESP32-S3 pin each part is connected to (no need to trace wires).
//
// Board: ESP32-S3-DevKitC (N16R8). Arduino IDE: Tools > Board > "ESP32S3 Dev Module",
//        Flash Size 16MB, PSRAM "OPI PSRAM". Plug the USB cable into the port marked "COM"
//        (if you use the port marked "USB", set Tools > "USB CDC On Boot" = Enabled).
// Open the Serial Monitor at 115200 baud and follow the instructions.
//
// What it does:
//   1. tries every pin pair to find the MPU6050 (SDA, SCL) and reads it once
//   2. asks you to press the button and finds its pin
//   3. prints the voltage on every analog pin (the MQ-2 pin shows a steady value)
//   4. switches every other pin on, one at a time: write down the pin when the LED lights / buzzer beeps
// Copy everything it prints and send it back: the pins go into tsyp_helmet.ino.

#include <Wire.h>

// pins on the ESP32-S3 N16R8 header. Not tested on purpose: 0, 45 (boot), 19, 20 (USB),
// 35, 36, 37 (used by the PSRAM), 43, 44 (serial). 3 and 46 ARE tested, but they are boot pins:
// if a part is found on them, move that wire to a free pin (4, 5, 6, 7 ...).
const int PINS[] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 21, 38, 39, 40, 41, 42, 46, 47, 48};
const int NP = sizeof(PINS) / sizeof(PINS[0]);
int sdaPin = -1, sclPin = -1, mpuAddr = -1, buttonPin = -1;

bool used(int p) { return p == sdaPin || p == sclPin || p == buttonPin; }

void findMpu() {
  Serial.println("\n[1] Looking for the MPU6050 on every pin pair (takes ~30 s)...");
  for (int i = 0; i < NP && sdaPin < 0; i++) {
    for (int j = 0; j < NP && sdaPin < 0; j++) {
      if (i == j) continue;
      Wire.begin(PINS[i], PINS[j], 100000);
      Wire.setTimeOut(20);
      for (int a = 0x68; a <= 0x69; a++) {
        Wire.beginTransmission(a);
        if (Wire.endTransmission() == 0) { sdaPin = PINS[i]; sclPin = PINS[j]; mpuAddr = a; break; }
      }
      Wire.end();
    }
  }
  if (sdaPin < 0) {
    Serial.println("    MPU6050 NOT FOUND. Check: VCC -> 3V3, GND -> GND, SDA and SCL wires firmly in place.");
    return;
  }
  Serial.printf("    FOUND MPU6050: SDA = GPIO%d, SCL = GPIO%d, address 0x%02X\n", sdaPin, sclPin, mpuAddr);
  Wire.begin(sdaPin, sclPin, 400000);
  Wire.beginTransmission(mpuAddr); Wire.write(0x6B); Wire.write(0x00); Wire.endTransmission();   // wake up
  Wire.beginTransmission(mpuAddr); Wire.write(0x1C); Wire.write(0x10); Wire.endTransmission();   // +-8 g
  delay(100);
  for (int k = 0; k < 3; k++) {
    Wire.beginTransmission(mpuAddr); Wire.write(0x3B); Wire.endTransmission(false);
    Wire.requestFrom(mpuAddr, 6);
    int16_t v[3];
    for (int i = 0; i < 3; i++) v[i] = (Wire.read() << 8) | Wire.read();
    float ax = v[0] / 4096.0f, ay = v[1] / 4096.0f, az = v[2] / 4096.0f;
    Serial.printf("    reading: ax=%.2f ay=%.2f az=%.2f  total=%.2f g  (lying still it should be about 1.00)\n",
                  ax, ay, az, sqrtf(ax * ax + ay * ay + az * az));
    delay(300);
  }
}

void findButton() {
  Serial.println("\n[2] Press and HOLD the button now (you have 15 s)...");
  bool before[NP];
  for (int i = 0; i < NP; i++) if (!used(PINS[i])) pinMode(PINS[i], INPUT_PULLUP);
  delay(50);
  for (int i = 0; i < NP; i++) before[i] = used(PINS[i]) ? false : digitalRead(PINS[i]) == HIGH;
  uint32_t t0 = millis();
  while (millis() - t0 < 15000 && buttonPin < 0) {
    for (int i = 0; i < NP; i++)
      if (before[i] && digitalRead(PINS[i]) == LOW) { buttonPin = PINS[i]; break; }
    delay(5);
  }
  if (buttonPin >= 0) Serial.printf("    FOUND BUTTON: GPIO%d (button between this pin and GND)\n", buttonPin);
  else Serial.println("    no button press seen. The button must connect a GPIO pin to GND.");
  delay(1500);
}

void analogTable() {
  Serial.println("\n[3] Voltage on the analog pins (GPIO1-10). The MQ-2 'AO' pin shows a steady value");
  Serial.println("    (a few hundred mV in clean air, rising when gas is near); unused pins jump around.");
  for (int k = 0; k < 3; k++) {
    Serial.print("   ");
    for (int i = 0; i < NP; i++) {
      int p = PINS[i];
      if (p > 10 || used(p)) continue;          // analog (ADC1) only on GPIO1-10
      pinMode(p, INPUT);
      Serial.printf(" G%d=%4dmV", p, analogReadMilliVolts(p));
    }
    Serial.println();
    delay(700);
  }
}

void blinkOthers() {
  Serial.println("\n[4] Switching every other pin ON for 1.5 s, one at a time.");
  Serial.println("    WATCH the LED and LISTEN to the buzzer, and note the pin number when it reacts.");
  delay(3000);
  for (int i = 0; i < NP; i++) {
    int p = PINS[i];
    if (used(p)) continue;
    Serial.printf("    GPIO%-2d ON ...", p);
    pinMode(p, OUTPUT);
    digitalWrite(p, HIGH);
    delay(700);
    tone(p, 2000);            // a passive buzzer needs a tone, an active one already beeped on HIGH
    delay(800);
    noTone(p);
    digitalWrite(p, LOW);
    pinMode(p, INPUT);
    Serial.println(" off");
    delay(300);
  }
}

void warnBoot(const char* what, int p) {
  if (p == 3 || p == 46)
    Serial.printf("    WARNING: the %s is on GPIO%d, a boot pin. Move it to a free pin (e.g. 4, 5, 6, 7).\n", what, p);
}

void setup() {
  Serial.begin(115200);
  delay(2500);
  Serial.println("\n===== WIRING CHECK (ESP32-S3) =====");
  findMpu();
  findButton();
  analogTable();
  blinkOthers();
  warnBoot("MPU6050 SDA", sdaPin); warnBoot("MPU6050 SCL", sclPin); warnBoot("button", buttonPin);
  Serial.println("\n===== SUMMARY =====");
  Serial.printf("MPU6050: SDA=%d SCL=%d   BUTTON=%d   LED / BUZZER / MQ-2: see steps 3 and 4\n", sdaPin, sclPin, buttonPin);
  Serial.println("Press RST on the board to run the check again.");
}

void loop() {}
