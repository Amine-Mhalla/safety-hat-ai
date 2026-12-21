// hat_stream.ino - ESP32 + MPU6050: send 100 samples per second over USB for capture_mpu.py / hat_live.py
//
// Wiring (MPU6050 -> ESP32):  VCC -> 3V3   GND -> GND   SDA/SCL -> see PIN_SDA / PIN_SCL below
// (you can also record with tsyp_helmet.ino: STREAM_SAMPLES = true sends the same lines)
// Output: one line per sample, "ax,ay,az,gx,gy,gz"  (g and deg/s), 115200 baud, exactly 100 lines/s.
// Settings that MUST match the AI: accelerometer +-8 g, gyroscope +-2000 deg/s, 100 Hz.
// No library needed (talks to the sensor registers directly).

#include <Wire.h>

#if CONFIG_IDF_TARGET_ESP32S3
const int PIN_SDA = 8, PIN_SCL = 9;      // ESP32-S3: SAME pins as in tsyp_helmet.ino (from wiring_check)
#else
const int PIN_SDA = 21, PIN_SCL = 22;    // classic ESP32
#endif
const uint8_t MPU = 0x68;            // 0x69 if the AD0 pin is connected to 3V3
const uint32_t PERIOD_US = 10000;    // 10 ms = 100 samples per second
uint32_t nextSample;

void writeReg(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(MPU);
  Wire.write(reg);
  Wire.write(val);
  Wire.endTransmission();
}

void setup() {
  Serial.begin(115200);
  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setClock(400000);
  writeReg(0x6B, 0x00);   // wake up (leave sleep mode)
  writeReg(0x1A, 0x03);   // internal low-pass filter ~44 Hz (removes vibration noise)
  writeReg(0x1B, 0x18);   // gyroscope range +-2000 deg/s
  writeReg(0x1C, 0x10);   // accelerometer range +-8 g
  delay(100);
  Wire.beginTransmission(MPU);
  Wire.write(0x75);       // WHO_AM_I register
  Wire.endTransmission(false);
  Wire.requestFrom(MPU, (uint8_t)1);
  if (!Wire.available()) {
    Serial.println("# MPU6050 not found: check the wiring");
  }
  nextSample = micros();
}

void loop() {
  if ((int32_t)(micros() - nextSample) < 0) return;   // wait for the next 10 ms tick
  nextSample += PERIOD_US;

  Wire.beginTransmission(MPU);
  Wire.write(0x3B);                                   // first data register
  Wire.endTransmission(false);
  Wire.requestFrom(MPU, (uint8_t)14);
  if (Wire.available() < 14) return;
  int16_t v[7];
  for (int i = 0; i < 7; i++) v[i] = (Wire.read() << 8) | Wire.read();

  // +-8 g -> 4096 counts per g ; +-2000 deg/s -> 16.4 counts per deg/s ; v[3] is temperature (not used)
  Serial.printf("%.4f,%.4f,%.4f,%.2f,%.2f,%.2f\n",
                v[0] / 4096.0, v[1] / 4096.0, v[2] / 4096.0,
                v[4] / 16.4, v[5] / 16.4, v[6] / 16.4);
}
