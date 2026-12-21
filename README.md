# Smart Safety Helmet ⛑️

**An Edge-AI safety helmet for underground miners: fall, dropped-helmet, gas and SOS alerts, RFID zone tracking, and a live supervisor dashboard, all working without Wi-Fi or internet.**

🏆 **1st Place, TSYP14 Edge IoT Challenge** (IEEE CAS Tunisia Chapter), Yasmine Hammamet, December 2026.

**Author:** Amine Mhalla Dit Aounallah (AI: data, model, embedded inference, dashboard), with a teammate on the IoT side.
**Team:** IEEE ENISo Student Branch, National Engineering School of Sousse (ENISo), University of Sousse, Tunisia.

---

## Why

> *September 2026. A gold mine in Sudan collapses. The survivors' first words: "We don't know how many others are still inside."*

Underground, nobody knows who is inside, nobody gets an alert, and there is often no network. This helmet answers three questions for the supervisor: **who** is in the mine, **where** they are, and **the second** something happens to them.

---

## What it does

| Feature | How |
|---|---|
| **Fall detection (Edge AI)** | A Random Forest (100 trees) runs **on the ESP32-S3 inside the helmet**. It tells a real fall apart from a bump or a **dropped helmet**. |
| **10 s pre-alarm** | After a fall the helmet beeps for 10 s. One press on the button cancels a false alarm; otherwise the siren starts and the supervisor is alerted. |
| **Gas alarm** | MQ-2 sensor, self-calibrating (measures clean air at start-up, alarms when the reading rises well above it). |
| **SOS** | Hold the button 2 s. |
| **RFID zone tracking** | RC522 gates at each zone entrance: the supervisor always knows which zone each worker is in. |
| **No network needed** | Helmet and gates talk to the supervisor ESP32 by radio (**ESP-NOW**); the supervisor passes everything to the PC by USB. |
| **Supervisor dashboard** | `cave_monitor.py`: a top view of the mine, workers in their zones, alarms on the right worker, event log. |

```
 Helmet (ESP32-S3 + MPU6050 + MQ-2 + button/LED/buzzer) ──ESP-NOW──┐
                                                                   ├──> Supervisor ESP32-S3 ──USB──> cave_monitor.py (PC)
 RFID gate (ESP32-S3 + RC522) ─────────────────────────ESP-NOW────┘
```

---

## How the AI works

```
MPU6050 (100 Hz) → impact > 2 g? → keep 1 s before + 5 s after (600 samples) → 13 features → Random Forest → fall / normal / dropped
```

- **13 features** from the accelerometer only: 7 about the impact, 1 head-tilt change (angle between gravity before and after), and 5 about movement in the 5 s after the impact (a fallen person stays still).
- **3 classes:** fall, normal, not_worn (helmet dropped). Alarm if P(fall) ≥ 0.72.
- **Training data:** the public FallAllD and EdgeFall datasets, our phone recordings, and our own helmet recordings (falls on a mattress, lie-downs, sit-downs, helmet throws). Our helmet recordings count 5× more.
- The same feature code runs in Python (`hat_core.py`) and in C on the ESP32 (`firmware/tsyp_helmet/hat_ai.h`); the model is exported to C (`hat_model.h`, ~162 KB). C and Python give the same probabilities (difference below 1e-7).

### Results (always on data the AI never saw)

| Test | Falls caught | False alarms |
|---|---|---|
| FallAllD, 14 people, leave-one-person-out | 82.6% | 2.0% |
| EdgeFall (different sensor and people) | 94.8% | 4.3% |
| Our helmet: real falls on a mattress (leave-one-take-out) | 14 / 15 | 1 / 11 normal movements |
| Our helmet: thrown helmets recognised as **dropped**, not fall | 4 / 4 | |
| Simple threshold rule, no AI (FallAllD) | 62.7% | 15.6% |

The AI catches more falls than a threshold rule **and** has about 8× fewer false alarms. The helmet results come from one wearer, so they are optimistic; more wearers are a next step.

---

## Repository

| Path | What it is |
|---|---|
| `cave_monitor.py` | **Supervisor app** (tkinter): mine map, workers, alarms, event log, demo mode. |
| `start_cave_monitor.py`, `Cave Monitor.bat` | One-click start: finds the supervisor ESP32 on either USB connector by itself. |
| `workers.json` | Workers: name, RFID card, helmet ID. Editable in the app (Workers › Edit). |
| `dashboard.py` | First, simpler dashboard. |
| `firmware/tsyp_helmet/` | **Helmet** firmware: AI, alarms, gas, SOS, ESP-NOW. |
| `firmware/rfid_checkpoint/` | **RFID gate** firmware (RC522). |
| `firmware/supervisor_receiver/` | **Supervisor** ESP32 firmware (ESP-NOW → USB). |
| `firmware/WIRING.md`, `wiring_esp32s3.png` | Wiring of the helmet. |
| `firmware/wiring_check`, `buzzer_test`, `led_test`, `hat_stream`, `mq2_nano_test` | Test sketches. |
| `hat_core.py` | Shared detector + features (Python). |
| `train_all.py` | Trains the deployed model on all data (`--own-weight 5 --threshold 0.72`). |
| `export_model_c.py` | Exports the model to `hat_model.h` for the ESP32. |
| `capture_mpu.py` | Records labelled takes from the helmet into `hat_data/`. |
| `hat_live.py` | Watches the AI decide live, or replays recordings. |
| `train_fallalld.py`, `fallalld_windows.py`, `edgefall_prepare.py`, `train_hat.py` | Dataset preparation and experiments. |
| `hat_model.joblib` | The trained model (Python). |
| `hat_data/`, `phone_data/` | Our own recordings. `fall_p1_throwcatch_*` are demo throws, **not** used in the deployed model. |
| `report/` | Project report (LaTeX + PDF). |

---

## Quick start

### What to install first
- **Python 3.11 or newer** (python.org, tick "Add Python to PATH")
- **Arduino IDE 2** with **esp32 by Espressif** (Boards Manager) and the **MFRC522** library by GithubCommunity (Library Manager); **PubSubClient** only if you use the Wi-Fi/MQTT option
- On Windows, the **WCH CH343** USB driver if the ESP32's "COM" connector shows no port

```bash
python -m pip install -r requirements.txt
```

### Run the dashboard
```bash
python cave_monitor.py --demo                  # no hardware: a simulated scenario
python cave_monitor.py --gate COM9 --no-mqtt   # real system: the supervisor ESP32's port
```
Or double-click `Cave Monitor.bat`.

### Flash the boards (Arduino IDE, board "ESP32S3 Dev Module")
1. **Supervisor:** `firmware/supervisor_receiver` (USB CDC On Boot = Enabled). It prints its MAC address.
2. **Gate:** put that MAC in `supervisorMAC[]` and your card UIDs in `workers[]` in `firmware/rfid_checkpoint/rfid_checkpoint.ino`, then upload.
3. **Helmet:** put the same MAC in `firmware/tsyp_helmet/tsyp_helmet.ino`, then upload.

### Settings in `tsyp_helmet.ino`
| Setting | Meaning |
|---|---|
| `DEMO_THROW_IS_FALL` | **Demo only.** Treats a dropped helmet or any movement above 5 g as a fall, so a throw can show the alarm safely on stage. This is a rule, not the AI. Set to `false` for real use. |
| `GAS_ALARM_ENABLED` | `false` keeps the MQ-2 reading on the dashboard but never raises the gas alarm. |
| `STREAM_SAMPLES` | `true` streams 100 sensor lines/s for `capture_mpu.py` / `hat_live.py`; `false` for a quiet serial monitor. |
| `USE_ESPNOW` / `USE_WIFI_MQTT` | Radio link to the supervisor (default) or Wi-Fi + MQTT. |

Battery level is not measured yet (it needs a resistor divider on the battery); the helmet reports 100%.

---

## Rebuild the training data (not stored in git)

1. **FallAllD** (IEEE DataPort): <https://ieee-dataport.org/open-access/fallalld-comprehensive-dataset-human-falls-and-activities-daily-living>
   ```bash
   python fallalld_windows.py --root <folder containing FallAllD/> --device neck --post 8 --out data/fallalld_neck_windows_ext.npz
   ```
2. **EdgeFall** (IEEE DataPort): <https://ieee-dataport.org/documents/edgefall-neck-mounted-imu-dataset-edge-based-fall-detection>
   ```bash
   python edgefall_prepare.py --csv <path>/Fall_Dataset.csv     # then move edgefall_trials.npz into data/
   ```
3. Train and export:
   ```bash
   python train_all.py --own-weight 5 --threshold 0.72
   python export_model_c.py --model hat_model.joblib --out firmware/tsyp_helmet/hat_model.h
   ```

Both datasets are CC BY 4.0:
- FallAllD: Saleh et al., *IEEE Sensors Journal*, 2021, doi:10.1109/JSEN.2020.3018335
- EdgeFall: IEEE DataPort, doi:10.21227/gxw2-zn52

---

## Next steps

- **Relay gates:** gates pass helmet alerts on, gate by gate, for mines larger than one radio hop (today the helmet talks directly to the supervisor).
- **LoRa** for kilometre-range links to the surface.
- **Voice alerts** at the supervisor station; Morse SOS to nearby helmets.
- **Battery measurement** and a full shift on battery.
- **Field tests** with more wearers in a real tunnel.

---

*Smart Safety Helmet, by Amine Mhalla Dit Aounallah and team, IEEE ENISo Student Branch, ENISo, University of Sousse, Tunisia.*
