# Wiring: ESP32-S3-DevKitC (N16R8), no resistors, no battery

The board is powered by the USB-C cable plugged into the port marked **COM**.
These pins are already set in `tsyp_helmet.ino` and `hat_stream.ino`.

| Part | Part pin | ESP32-S3 pin |
|---|---|---|
| **MPU6050** | VCC | **3V3** |
| | GND | **GND** |
| | SCL | **GPIO9** |
| | SDA | **GPIO8** |
| | XDA, XCL, AD0, INT | not connected |
| **MQ-2 (FC-22)** | VCC | **3V3** (not 5V, see note) |
| | GND | **GND** |
| | AO | **GPIO4** |
| | DO | not connected |
| **Button** | one leg | **GPIO5** |
| | the leg on the other side | **GND** |
| **LED** | long leg (+) | **GPIO6** |
| | short leg (−) | **GND** |
| **Buzzer** | + (longer leg / marked +) | **GPIO7** |
| | − | **GND** |

```
                 ESP32-S3 top header:  ... 9  46  3  8  18 17 16 15  7  6  5  4  RST 3V3 3V3
                                          |         |               |  |  |  |       |   |
 MPU6050 SCL ─────────────────────────────┘         |               |  |  |  |       |   |
 MPU6050 SDA ───────────────────────────────────────┘               |  |  |  |       |   |
 Buzzer +    ───────────────────────────────────────────────────────┘  |  |  |       |   |
 LED +       ──────────────────────────────────────────────────────────┘  |  |       |   |
 Button      ─────────────────────────────────────────────────────────────┘  |       |   |
 MQ-2 AO     ────────────────────────────────────────────────────────────────┘       |   |
 MPU6050 VCC ────────────────────────────────────────────────────────────────────────┘   |
 MQ-2 VCC    ────────────────────────────────────────────────────────────────────────────┘
 All the GND / − wires -> a GND pin (GND next to 5Vin on the top header, or GND at the bottom)
```

Tip: put 3V3 on the breadboard's **red (+)** rail and GND on the **blue (−)** rail, then connect every VCC and GND to those rails.

## Why no resistors still works
- **MPU6050:** the module already has its own resistors.
- **Button:** the ESP32's internal pull-up is used (`INPUT_PULLUP`).
- **LED:** the code limits the GPIO6 current to about 5 mA (`gpio_set_drive_capability`), so it is safe without a resistor. It is a bit dimmer.
- **MQ-2:** it normally needs 5 V, but then its AO can go above 3.3 V and damage the ESP32 without a divider. Powered from **3V3**, its AO stays under 3.3 V (less sensitive, fine for the demo). Nothing to tune: after 1 min of warm-up the hat measures the clean-air level for 10 s (keep gas away), then alarms when the reading rises 60 % above it. The Serial Monitor shows `# MQ-2: ... mV` every 2 s. Test with a lighter's gas (no flame) 2-3 cm away.

## Pins never to use on this board
0, 3, 45, 46 (boot), 19, 20 (USB), 35, 36, 37 (memory/PSRAM), 43, 44 (serial). Analog readings only on GPIO1–10.

## Check
Upload `firmware/wiring_check/wiring_check.ino`. It should find SDA = 8, SCL = 9, the button on 5, the LED lighting on GPIO6 and the buzzer on GPIO7.
