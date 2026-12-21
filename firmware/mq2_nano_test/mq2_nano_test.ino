// mq2_nano_test.ino - check that the MQ-2 gas sensor works, with an Arduino Nano (5 V board).
//
// Wiring (no resistors needed: the Nano accepts 5 V on its pins):
//   MQ-2 VCC -> 5V     MQ-2 GND -> GND     MQ-2 AO -> A0     MQ-2 DO -> D2 (optional)
//
// Use: upload, open Tools > Serial Monitor at 9600 baud (or Tools > Serial Plotter to see a curve).
//   1. Wait 2-3 minutes: the reading goes DOWN while the heater warms up, then stays steady.
//   2. Press a lighter's button WITHOUT flame 1-2 cm from the sensor for 3-5 s.
//   3. A working MQ-2 jumps by several hundred mV, then slowly goes back down.
// The Nano's own LED (pin 13) lights when the reading is clearly above clean air.

const int PIN_AO  = A0;
const int PIN_DO  = 2;
const int PIN_LED = 13;

const unsigned long WARMUP_MS = 120000;   // 2 min before measuring clean air
float cleanAir = 0;                       // mV, measured after the warm-up
float smooth = 0;

int readMv() {                            // average of 20 readings, in mV (Nano: 0-1023 = 0-5000 mV)
  long sum = 0;
  for (int i = 0; i < 20; i++) sum += analogRead(PIN_AO);
  return (int)(sum / 20 * 5000L / 1023);
}

void setup() {
  Serial.begin(9600);
  pinMode(PIN_DO, INPUT);
  pinMode(PIN_LED, OUTPUT);
  Serial.println("MQ-2 test (Arduino Nano). Warming up 2 min, keep gas away...");
}

void loop() {
  int mv = readMv();
  smooth = smooth == 0 ? mv : smooth * 0.7 + mv * 0.3;
  unsigned long t = millis();

  if (cleanAir == 0 && t >= WARMUP_MS) {
    cleanAir = smooth;
    Serial.print(">>> clean air measured: ");
    Serial.print((int)cleanAir);
    Serial.println(" mV. Now try the lighter (no flame).");
  }

  bool gas = cleanAir > 0 && smooth > cleanAir * 1.5 && smooth > cleanAir + 200;
  digitalWrite(PIN_LED, gas);

  Serial.print("MQ-2: ");
  Serial.print(mv);
  Serial.print(" mV   raw ");
  Serial.print(analogRead(PIN_AO));
  Serial.print("/1023   DO ");
  Serial.print(digitalRead(PIN_DO) == LOW ? "GAS" : "-");     // DO goes LOW when gas > the blue knob's level
  if (cleanAir == 0) {
    Serial.print("   warming up, ");
    Serial.print((WARMUP_MS - t) / 1000);
    Serial.println(" s left");
  } else {
    Serial.print("   clean air ");
    Serial.print((int)cleanAir);
    Serial.print(" mV, change ");
    if (smooth >= cleanAir) Serial.print("+");
    Serial.print((int)(smooth - cleanAir));
    Serial.println(gas ? " mV   <<< GAS DETECTED" : " mV");
  }
  delay(500);
}
