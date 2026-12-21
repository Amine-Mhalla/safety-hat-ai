// led_test.ino - checks the LED on GPIO6 (ESP32-S3). Open the Serial Monitor at 115200.
// Wiring: GPIO6 -> LED long leg (+), LED short leg (-) -> GND. No resistor: the pin current is limited below.
#include "driver/gpio.h"

const int PIN_LED = 6;

void setup() {
  Serial.begin(115200);
  delay(1500);
  pinMode(PIN_LED, OUTPUT);
  gpio_set_drive_capability((gpio_num_t)PIN_LED, GPIO_DRIVE_CAP_1);   // ~10 mA: visible, safe without resistor
  Serial.println("LED test on GPIO6: 1 s ON, 1 s OFF");
}

void loop() {
  digitalWrite(PIN_LED, HIGH);
  Serial.println("LED ON");
  delay(1000);
  digitalWrite(PIN_LED, LOW);
  Serial.println("LED OFF");
  delay(1000);
}
