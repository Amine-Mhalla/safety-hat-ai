// buzzer_test.ino - checks the buzzer on GPIO7 (ESP32-S3). Open the Serial Monitor at 115200.
// Wiring: buzzer + -> GPIO7, buzzer - -> GND.
// Test 1 (pin HIGH) makes an ACTIVE buzzer beep. Test 2 (tone) makes a PASSIVE buzzer beep.

const int PIN_BUZZER = 7;

void setup() {
  Serial.begin(115200);
  delay(1500);
  pinMode(PIN_BUZZER, OUTPUT);
  Serial.println("Buzzer test on GPIO7");
}

void loop() {
  Serial.println("Test 1: pin HIGH for 1 s  (active buzzer should beep)");
  digitalWrite(PIN_BUZZER, HIGH);
  delay(1000);
  digitalWrite(PIN_BUZZER, LOW);
  delay(1000);

  Serial.println("Test 2: tone 1000 Hz then 2000 Hz  (passive buzzer should beep)");
  tone(PIN_BUZZER, 1000);
  delay(700);
  tone(PIN_BUZZER, 2000);
  delay(700);
  noTone(PIN_BUZZER);
  digitalWrite(PIN_BUZZER, LOW);
  delay(2000);
}
