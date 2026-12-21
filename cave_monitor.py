"""
cave_monitor.py - SUPERVISOR SCREEN for the smart safety helmet (mines and tunnels).

A top-down map of the underground site, seen from above: every worker, the RFID gate and the
helmet alarms (fall, hat dropped, SOS, gas, no signal), live.

DATA SOURCES (each one is optional, the app works with any of them missing)
  1. RFID gate -> supervisor ESP32 on a USB serial port (firmware/supervisor_receiver), 115200 baud
       @ZONE,<workerId>,<fromZone>,<toZone>     a worker crossed the gate
       @CARD,<uid>,<1 known / 0 unknown>        a card was scanned (0 = unknown card, refused)
       # ...                                    information, shown in the log only
  2. Helmet -> MQTT, broker.hivemq.com:1883, topics tsyp14/helmet/<id>/status | alert | event (JSON)
  3. Helmet -> USB serial port (optional), lines "# tsyp14/helmet/<id>/<topic> {json}"
               and "# impact checked: P(fall) = ... -> FALL". Plain number lines are ignored.

HOW TO RUN
  python cave_monitor.py --demo                        no hardware: simulated scenario (4 workers)
  python cave_monitor.py --gate COM7                   gate (supervisor ESP32) + helmet over MQTT
  python cave_monitor.py --gate COM7 --helmet COM6     + helmet on USB as well
  python cave_monitor.py --gate COM7 --no-mqtt         no internet
  python cave_monitor.py                               MQTT only; pick the ports in the "Ports" menu

WORKERS TABLE: menu Workers > Edit, saved in workers.json next to this file (ID, name, colour,
card UID, helmet ID, helmet MAC). @ZONE uses the ID, @CARD the card UID, helmet messages the helmet ID.

Needs:  python -m pip install pyserial paho-mqtt     (tkinter comes with Python on Windows)
"""

import argparse
import csv
import datetime
import json
import math
import os
import queue
import random
import re
import threading
import time
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

try:                                    # serial ports (optional: the app still opens without it)
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None

try:                                    # MQTT (optional)
    import paho.mqtt.client as mqtt
except ImportError:
    mqtt = None

try:                                    # sounds (Windows only)
    import winsound
except ImportError:
    winsound = None


# =====================================================================================
# SETTINGS - change these to match your site
# =====================================================================================

# The workers table is edited in the app (menu Workers > Edit) and saved in workers.json,
# next to this file. These are only the contents used the first time (when workers.json is missing):
# the card UIDs come from the workers[] list of firmware/rfid_checkpoint/rfid_checkpoint.ino.
WORKERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workers.json")
DEFAULT_WORKERS = [
    {"id": 1, "name": "Worker 1", "color": "#4fc3f7", "card_uid": "D739D206",
     "helmet_id": "helmet-01", "helmet_mac": "7C:4F:AD:B7:71:40"},
    {"id": 2, "name": "Worker 2", "color": "#81c784", "card_uid": "A3B72219", "helmet_id": "", "helmet_mac": ""},
    {"id": 3, "name": "Worker 3", "color": "#4db6ac", "card_uid": "84D16AC3", "helmet_id": "", "helmet_mac": ""},
    {"id": 4, "name": "Worker 4", "color": "#bcaaa4", "card_uid": "57120F88", "helmet_id": "", "helmet_mac": ""},
]

# Zone names: must match the firmware EXACTLY (ZONE_NAME[] in rfid_checkpoint.ino)
ZONES = ["Entrance", "Tunnel A", "Storage", "Workshop"]
START_ZONE = "Entrance"                 # the gate firmware starts everybody here

BAUD = 115200
RECONNECT_S = 3                         # retry a lost serial port every 3 s
NO_SIGNAL_S = 7                         # helmet heartbeat every 2 s; nothing for 7 s = NO SIGNAL
PRE_ALARM_S = 10                        # time the worker has to cancel (PREALARM_MS in the helmet)

MQTT_HOST = "broker.hivemq.com"
MQTT_PORT = 1883
MQTT_TOPIC = "tsyp14/helmet/+/+"        # status, alert and event of every helmet

# colours
ROCK = "#1b1815"                        # solid rock (background)
ROCK_DOTS = ["#26221d", "#2e2923", "#141210", "#332d26"]
WALL = "#3e352c"                        # rim of the cave walls
FLOOR_CHAMBER = "#7c6f5e"
FLOOR_TUNNEL = "#978871"                # tunnels: lighter passages
FLOOR_OLD = "#4d443a"                   # old closed drifts (decoration, not a zone)
# worker colours: no orange / red / yellow / grey (those mean alarms) and no violet
WORKER_COLOURS = ["#4fc3f7", "#81c784", "#4db6ac", "#bcaaa4", "#aed581", "#64b5f6", "#80cbc4", "#e0e0e0"]
ORANGE, RED, GREEN, YELLOW, GREY = "#ff9800", "#f44336", "#00e676", "#ffd600", "#7a7a7a"

# label shown for each alarm type of the helmet
ALARM_LABEL = {"FALL": "FALL", "HAT_DROPPED": "HAT DROPPED", "SOS": "SOS", "GAS": "GAS", "ALARM": "ALARM"}
RED_ALARMS = ("FALL", "HAT_DROPPED", "SOS", "ALARM")


# =====================================================================================
# MAP GEOMETRY (canvas pixels, 860 x 600). Everything the map draws comes from here.
# =====================================================================================
MAP_W, MAP_H = 860, 600
WORKER_R = 13                           # radius of a worker circle
ARRIVE_S = 1.5                          # highlight after a worker changes zone (seconds)
SCALE = 1.0                             # screen scaling (125 % Windows display = 1.25), set in main()

# chambers: centre, half width, half height
CHAMBERS = {
    "Entrance": ((115, 360), 80, 70),
    "Storage": ((715, 165), 88, 62),
    "Workshop": ((690, 470), 105, 72),
}
TUNNEL_W = 60
# centre line of Tunnel A, from the Entrance chamber to the far junction
TUNNEL_LINE = [(185, 360), (250, 350), (315, 318), (390, 332), (465, 290), (540, 306), (615, 290)]
TUNNEL_SLOT_LINE = [(255, 349)] + TUNNEL_LINE[2:]     # part of the tunnel where workers are placed
SURFACE_PASSAGE = [(0, 356), (70, 360)]               # adit from the Entrance to the surface (map edge)
OLD_DRIFTS = [[(390, 332), (372, 420), (318, 468), (268, 488)],   # decoration only
              [(315, 318), (338, 235), (292, 165), (248, 142)]]

# the RFID gate between Entrance and Tunnel A
GATE_X, GATE_Y1, GATE_Y2 = 210, 322, 392

# how the zones connect (drawn as passages; also tells if a zone change goes through the RFID gate)
ZONE_LINKS = {
    ("Entrance", "Tunnel A"): [(160, 360), (GATE_X, 356), (255, 349)],    # through the gate
    ("Tunnel A", "Storage"): [(615, 290), (655, 240), (690, 208)],
    ("Tunnel A", "Workshop"): [(560, 304), (595, 385), (645, 438)],
}

ZONE_LABEL_POS = {"Entrance": (115, 258), "Tunnel A": (470, 234), "Storage": (715, 70), "Workshop": (690, 582)}
OTHER_ZONE_POS = (450, 560)             # where workers in a zone name the map does not know are shown


# =====================================================================================
# SMALL GEOMETRY HELPERS
# =====================================================================================
def cumulative_lengths(line):
    """Distance along the polyline at each of its points."""
    out = [0.0]
    for (x1, y1), (x2, y2) in zip(line, line[1:]):
        out.append(out[-1] + math.hypot(x2 - x1, y2 - y1))
    return out


def point_on_line(line, s):
    """Point at distance s along the polyline, plus the unit direction there."""
    cum = cumulative_lengths(line)
    s = max(0.0, min(s, cum[-1]))
    for i in range(len(line) - 1):
        if s <= cum[i + 1] or i == len(line) - 2:
            (x1, y1), (x2, y2) = line[i], line[i + 1]
            seg = max(cum[i + 1] - cum[i], 1e-6)
            k = (s - cum[i]) / seg
            return x1 + (x2 - x1) * k, y1 + (y2 - y1) * k, (x2 - x1) / seg, (y2 - y1) / seg
    return line[-1][0], line[-1][1], 1.0, 0.0


def zone_chain(a, b):
    """Zones to go through from a to b (breadth-first search on ZONE_LINKS), or None."""
    if a == b:
        return [a]
    seen, todo = {a: None}, [a]
    while todo:
        z = todo.pop(0)
        for (z1, z2) in ZONE_LINKS:
            for x, y in ((z1, z2), (z2, z1)):
                if x == z and y not in seen:
                    seen[y] = z
                    todo.append(y)
    if b not in seen:
        return None
    chain = [b]
    while chain[-1] != a:
        chain.append(seen[chain[-1]])
    return chain[::-1]


def passes_gate(a, b):
    """True if a change from zone a to zone b goes through the RFID gate."""
    chain = zone_chain(a, b) or []
    return any({x, y} == {"Entrance", "Tunnel A"} for x, y in zip(chain, chain[1:]))


def chamber_slots(center, dx=34, dy=34):
    """9 fixed places in a 3 x 3 grid, centre first, so a few workers look tidy."""
    order = [(0, 0), (-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)]
    return [(center[0] + c * dx, center[1] + r * dy) for c, r in order]


def tunnel_slots(n=8):
    """n fixed places spread along Tunnel A, alternately left / right of the centre line."""
    total = cumulative_lengths(TUNNEL_SLOT_LINE)[-1]
    places = []
    for i in range(n):
        x, y, ux, uy = point_on_line(TUNNEL_SLOT_LINE, total * (i + 1) / (n + 1))
        side = 9 if i % 2 == 0 else -9
        places.append((x - uy * side, y + ux * side))
    order = [1, 4, 6, 2, 5, 3, 0, 7]             # fill order: spread out, not all next to the gate
    return [places[i] for i in order]


ZONE_SLOTS = {zone: chamber_slots(center) for zone, (center, _, _) in CHAMBERS.items()}
ZONE_SLOTS["Tunnel A"] = tunnel_slots()
OTHER_SLOTS = [(OTHER_ZONE_POS[0] + (i - 2.5) * 32, OTHER_ZONE_POS[1]) for i in range(6)]


def slot_position(zone, index):
    """Fixed place number 'index' in a zone. More workers than places: a second layer, shifted."""
    slots = ZONE_SLOTS.get(zone, OTHER_SLOTS)
    layer, i = divmod(index, len(slots))
    x, y = slots[i]
    return x + 9 * layer, y + 9 * layer


# =====================================================================================
# WORKERS TABLE (workers.json): load, check, save
# =====================================================================================
UID_RE = re.compile(r"^[0-9A-F]{4,20}$")
MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")
COLOUR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def clean_record(rec):
    """Same spelling everywhere: UID and MAC in capitals, no spaces."""
    uid = str(rec.get("card_uid", "")).upper().replace(" ", "").replace(":", "").replace("-", "")
    mac = str(rec.get("helmet_mac", "")).upper().strip().replace("-", ":")
    try:
        wid = int(rec.get("id"))
    except (TypeError, ValueError):
        wid = rec.get("id")
    colour = str(rec.get("color", "")).strip() or WORKER_COLOURS[0]
    return {"id": wid, "name": str(rec.get("name", "")).strip(), "color": colour, "card_uid": uid,
            "helmet_id": str(rec.get("helmet_id", "")).strip(), "helmet_mac": mac}


def record_errors(rec, others):
    """Problems of one worker, each with how to fix it. 'others' = the other workers of the table."""
    errors = {}
    if not isinstance(rec["id"], int) or not 1 <= rec["id"] <= 9999:
        errors["id"] = "ID must be a whole number from 1 to 9999 (the number the gate sends)."
    elif any(o["id"] == rec["id"] for o in others):
        errors["id"] = f"ID {rec['id']} is already used by another worker."
    if not rec["name"]:
        errors["name"] = "Give the worker a name, e.g. Worker 5."
    elif len(rec["name"]) > 30:
        errors["name"] = "Keep the name under 30 characters."
    if rec["card_uid"]:
        if not UID_RE.match(rec["card_uid"]):
            errors["card_uid"] = "Card UID: 4 to 20 hex characters (0-9, A-F), e.g. D739D206."
        elif any(o["card_uid"] == rec["card_uid"] for o in others):
            errors["card_uid"] = "This card is already given to another worker."
    if rec["helmet_id"]:
        if any(ch in rec["helmet_id"] for ch in " /+#"):
            errors["helmet_id"] = "Helmet ID: no spaces and no / + # (it is part of the MQTT topic)."
        elif any(o["helmet_id"] == rec["helmet_id"] for o in others):
            errors["helmet_id"] = "This helmet is already worn by another worker."
    if rec["helmet_mac"] and not MAC_RE.match(rec["helmet_mac"]):
        errors["helmet_mac"] = "MAC: six pairs separated by colons, e.g. 7C:4F:AD:B7:71:40."
    if not COLOUR_RE.match(rec["color"]):
        errors["color"] = "Pick a colour with the Colour button."
    return errors


def table_errors(records):
    """All problems of a whole table, as text lines."""
    lines = []
    for i, rec in enumerate(records):
        for msg in record_errors(rec, records[:i] + records[i + 1:]).values():
            lines.append(f"{rec.get('name') or rec.get('id')}: {msg}")
    return lines


def load_workers():
    """(records, problem). A missing file is created with DEFAULT_WORKERS. A broken file is NOT
    overwritten: the defaults are used and the problem is reported in the log."""
    if not os.path.exists(WORKERS_FILE):
        records = [clean_record(r) for r in DEFAULT_WORKERS]
        try:
            save_workers(records)
            return records, None
        except OSError as e:
            return records, f"could not create {WORKERS_FILE}: {e}"
    try:
        with open(WORKERS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        records = [clean_record(r) for r in data.get("workers", [])]
    except (OSError, ValueError, AttributeError) as e:
        return [clean_record(r) for r in DEFAULT_WORKERS], f"workers.json is not valid ({e}), using the defaults"
    problems = table_errors(records)
    if problems:
        return records, "workers.json: " + " | ".join(problems)
    return records, None


def save_workers(records):
    tmp = WORKERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:            # write a copy first: a crash never leaves half a file
        json.dump({"workers": records}, f, indent=2)
    os.replace(tmp, WORKERS_FILE)


def clock():
    return datetime.datetime.now().strftime("%H:%M:%S")


# =====================================================================================
# ONE WORKER (what the map and the table show)
# =====================================================================================
class Worker:
    def __init__(self, rec, in_table=True):
        self.id = rec["id"]
        self.in_table = in_table        # False = an ID the gate sent that is not in workers.json
        self.set_record(rec)
        self.zone = START_ZONE
        self.last_scan = "-"            # time of the last RFID scan that moved this worker
        self.slot = 0                   # fixed place number inside its zone
        self.pos = None                 # (x, y) of that place on the map
        self.arrive_t = -1e9            # when it last changed zone (short highlight)
        self.ghost = None               # where it was before (fades out)
        self.alarm = None               # None, "PRE_ALARM", "FALL", "HAT_DROPPED", "SOS", "GAS", "ALARM"
        self.pre_cause = ""
        self.pre_start = 0.0
        self.gas = None                 # mV
        self.battery = None             # %
        self.helmet_state = ""          # NORMAL / PRE_ALARM / ALARM as the helmet reports it
        self.last_status = None         # time.monotonic() of the last status message
        self.no_signal = False
        self.last_update = "-"

    def set_record(self, rec):
        """Name, colour, card and helmet from the workers table."""
        self.name = rec["name"]
        self.color = rec["color"]
        self.card_uid = rec["card_uid"]
        self.helmet = rec["helmet_id"] or None
        self.helmet_mac = rec["helmet_mac"]

    def reset_helmet(self):
        """Forget the helmet data (the worker got another helmet, or none)."""
        self.alarm, self.gas, self.battery, self.helmet_state = None, None, None, ""
        self.last_status, self.no_signal = None, False


# =====================================================================================
# BACKGROUND THREADS. They never touch the window: they only put messages in a queue.
# The window reads the queue every 50 ms (root.after).
# =====================================================================================
def classify_port_error(e, port):
    """Turn a serial error into 'busy' / 'not found' / other, for the status bar."""
    text = f"{type(e).__name__} {e}"
    low = text.lower()
    if "permissionerror" in low or "access is denied" in low or "denied" in low:
        return "busy (close the Arduino Serial Monitor)", "warn"
    if "filenotfounderror" in low or "cannot find" in low or "no such file" in low:
        return "not found (check the USB cable and the COM number in the Ports menu)", "error"
    if list_ports is not None and port not in [p.device for p in list_ports.comports()]:
        return "not found (check the USB cable and the COM number in the Ports menu)", "error"
    return "error: " + str(e)[:50], "error"


class SerialSource(threading.Thread):
    """Reads one serial port line by line. Reconnects every RECONNECT_S seconds if it disappears."""

    def __init__(self, role, port, q):
        super().__init__(daemon=True)
        self.role, self.port, self.q = role, port, q        # role = "gate" or "helmet"
        self.stop_event = threading.Event()

    def stop(self):
        self.stop_event.set()

    def status(self, text, level):
        self.q.put(("port", self.role, self, text, level))

    def run(self):
        if serial is None:
            self.status("pyserial missing: python -m pip install pyserial", "error")
            return
        self.status("connecting\u2026", "warn")
        while not self.stop_event.is_set():
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = self.port, BAUD, 0.3
            ser.dtr = False             # do NOT reset the ESP32 / put it in boot mode when opening
            ser.rts = False
            try:
                ser.open()
            except Exception as e:      # busy, unplugged, wrong COM number...
                self.status(*classify_port_error(e, self.port))
                self.stop_event.wait(RECONNECT_S)
                continue
            self.status("connected", "ok")
            buf = b""
            try:
                while not self.stop_event.is_set():
                    chunk = ser.read(ser.in_waiting or 1)
                    if not chunk:
                        continue
                    buf += chunk
                    while b"\n" in buf:
                        raw, buf = buf.split(b"\n", 1)
                        line = raw.decode("utf-8", errors="ignore").strip()
                        if line:
                            self.q.put((self.role + "_line", line))
                    if len(buf) > 4096:             # garbage without new lines: drop it
                        buf = b""
            except Exception:
                self.status("lost (unplugged?), retrying", "error")
            finally:
                try:
                    ser.close()
                except Exception:
                    pass
            self.stop_event.wait(RECONNECT_S)
        self.status("off", "off")


class MqttSource:
    """Subscribes to the helmet topics. paho-mqtt reconnects by itself in its own thread."""

    def __init__(self, q):
        self.q = q
        self.client = None

    def status(self, text, level):
        self.q.put(("mqtt_status", self, text, level))

    def start(self):
        if mqtt is None:
            self.status("paho-mqtt missing: python -m pip install paho-mqtt", "error")
            return
        cid = f"cave-monitor-{random.randint(0, 0xFFFFFF):06x}"
        try:                                                    # paho-mqtt 2.x
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid)
        except AttributeError:                                  # paho-mqtt 1.x
            self.client = mqtt.Client(client_id=cid)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=10)
        self.status("connecting\u2026", "warn")
        try:
            self.client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=30)
            self.client.loop_start()
        except Exception as e:
            self.status(f"error: {e}", "error")

    def stop(self):
        if self.client is not None:
            try:
                self.client.disconnect()
                self.client.loop_stop()
            except Exception:
                pass
        self.status("off", "off")

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        failed = rc.is_failure if hasattr(rc, "is_failure") else rc != 0
        if failed:
            self.status(f"refused ({rc}), check the internet connection", "error")
            return
        client.subscribe(MQTT_TOPIC)
        self.status(f"connected to {MQTT_HOST}", "ok")

    def _on_disconnect(self, client, userdata, *args):
        self.status("disconnected, retrying\u2026", "warn")

    def _on_message(self, client, userdata, msg):
        self.q.put(("mqtt", msg.topic, msg.payload.decode("utf-8", errors="ignore")))


class SoundPlayer:
    """Beeps in its own thread so the window never freezes. Extra requests are dropped while busy."""

    PATTERNS = {
        "alarm": [(2200, 220), (1400, 220)] * 3,          # fall, hat dropped, SOS
        "gas": [(1000, 450), (0, 120)] * 3,
        "card": [(500, 250), (0, 80), (500, 250)],          # unknown card
    }

    def __init__(self):
        self.enabled = True
        self.q = queue.Queue(maxsize=2)
        if winsound is not None:
            threading.Thread(target=self._run, daemon=True).start()

    def play(self, name):
        if not self.enabled or winsound is None:
            return
        try:
            self.q.put_nowait(name)
        except queue.Full:
            pass

    def _run(self):
        while True:
            name = self.q.get()
            for freq, ms in self.PATTERNS.get(name, []):
                try:
                    if freq:
                        winsound.Beep(freq, ms)
                    else:
                        time.sleep(ms / 1000)
                except RuntimeError:                         # no sound device
                    time.sleep(ms / 1000)


# =====================================================================================
# DEMO: a full scenario without any hardware. It sends EXACTLY the same lines / MQTT messages
# as the real boards, through the same queue, so it also tests the real message parsing.
# =====================================================================================
class DemoRunner(threading.Thread):
    def __init__(self, q, records, speed=1.0):
        super().__init__(daemon=True)
        self.q, self.speed = q, speed
        self.stop_event = threading.Event()
        self.el = 0.0
        # the cast comes from the workers table: the alarms happen to the first worker with a helmet,
        # the others only cross the gate (they show "no helmet" if they have none)
        records = sorted(records, key=lambda r: r["id"])
        self.cards = {r["id"]: r["card_uid"] or f"DE{r['id']:06d}" for r in records}
        self.helmets = [r["helmet_id"] for r in records if r["helmet_id"]]
        hero = next((r for r in records if r["helmet_id"]), None)
        self.helmet = hero["helmet_id"] if hero else None
        others = [r["id"] for r in records if r is not hero]
        self.cast = ([hero["id"]] if hero else []) + others   # cast[0] wears the demo helmet
        n = 99
        while f"helmet-{n}" in self.helmets:
            n += 1
        self.stray = f"helmet-{n}"                          # a helmet that is in nobody's table row

    def stop(self):
        self.stop_event.set()

    # ---- what the boards would send ----
    def gate(self, line):
        self.q.put(("gate_line", line))

    def publish(self, helmet, topic, data):
        self.q.put(("mqtt", f"tsyp14/helmet/{helmet}/{topic}", json.dumps(data, separators=(",", ":"))))

    def base(self, helmet, typ, **extra):                   # same fields as baseJson() in the helmet
        h = self.h[helmet]
        d = {"id": helmet, "type": typ, "gas": h["gas"], "battery": h["battery"],
             "p_fall": h["p_fall"], "uptime": int(self.el) + h["boot"]}
        d.update(extra)
        return d

    def cross(self, wid, frm, to):                          # a card at the gate (supervisor ESP32 output)
        self.gate(f"# gate 'Gate Entrance/Tunnel A': worker {wid} {frm} -> {to}")
        self.gate(f"@CARD,{self.cards[wid]},1")
        self.gate(f"@ZONE,{wid},{frm},{to}")

    def unknown_card(self, uid):
        self.gate(f"# gate 'Gate Entrance/Tunnel A': UNKNOWN CARD {uid} refused")
        self.gate(f"@CARD,{uid},0")

    def pre_alarm(self, helmet, cause, p):
        self.h[helmet].update(state="PRE_ALARM", p_fall=p)
        if helmet == self.helmets[0]:   # also show the USB form of the message (tests that parser)
            self.q.put(("helmet_line", f"# impact checked: P(fall) = {p:.2f}  -> FALL  (P(drop) = 0.02)"))
        self.publish(helmet, "event", self.base(helmet, "PRE_ALARM", cause=cause))

    def alarm(self, helmet, typ):
        self.h[helmet]["state"] = "ALARM"
        self.h[helmet]["cause"] = typ
        self.publish(helmet, "alert", self.base(helmet, typ))

    def back_normal(self, helmet, why, cause):
        self.h[helmet]["state"] = "NORMAL"
        self.publish(helmet, "event", self.base(helmet, why, cause=cause))

    def set(self, helmet, **kw):
        self.h[helmet].update(kw)

    def low_battery(self, helmet):
        self.h[helmet]["battery"] = 14                      # (the real helmet sends this below 15 %)
        self.publish(helmet, "event", self.base(helmet, "LOW_BATTERY", volts=3.42))

    def go_silent(self, helmet):
        self.h[helmet]["online"] = False                    # helmet stops sending (dead battery...)

    def last_will(self, helmet):                            # the broker publishes the helmet's last will
        self.publish(helmet, "status", {"id": helmet, "online": False})

    def come_back(self, helmet):
        self.h[helmet]["online"] = True
        self.publish(helmet, "status", {"id": helmet, "online": True})

    def heartbeats(self):
        for helmet, h in self.h.items():
            if h["online"]:
                h["gas"] = max(150, h["gas"] + random.randint(-12, 12)) if h["gas"] < 1000 else h["gas"]
                self.publish(helmet, "status", {"id": helmet, "online": True, "state": h["state"],
                                                "gas": h["gas"], "battery": h["battery"],
                                                "rssi": random.randint(-72, -55),
                                                "uptime": int(self.el) + h["boot"]})

    def stray_helmet(self):                                 # a helmet nobody is assigned to
        self.publish(self.stray, "status", {"id": self.stray, "online": True, "state": "NORMAL",
                                            "gas": 395, "battery": 77, "rssi": -66, "uptime": 42})

    def reset(self):
        self.h = {h: {"state": "NORMAL", "gas": random.randint(380, 430), "battery": random.randint(70, 98),
                      "p_fall": 0.0, "online": True, "boot": random.randint(100, 900)} for h in self.helmets}
        self.gate("# ===== SUPERVISOR RECEIVER (ESP-NOW) =====")
        self.gate("# DEMO MODE: simulated gate and helmets, no hardware")
        if not self.helmet:
            self.gate("# DEMO: no helmet in the workers table (Workers > Edit), so no helmet alarms")
        for wid in self.cast:
            self.gate(f"@ZONE,{wid},Entrance,Entrance")     # the gate prints the start zones at boot

    def scenario(self):
        """(seconds from start, action). Workers change zone ONLY at a gate scan (the real gate is
        between Entrance and Tunnel A). About 2 minutes, then it starts again. A = the worker with
        the helmet, B C D = the other workers (steps for missing workers / helmet are skipped)."""
        c = self.cast + [None] * 4
        a, b, cc, d = c[0], c[1], c[2], c[3]
        h = self.helmet
        steps = [
            (0, self.reset),
            (3, a and (lambda: self.cross(a, "Entrance", "Tunnel A"))),
            (6, b and (lambda: self.cross(b, "Entrance", "Tunnel A"))),
            (9, cc and (lambda: self.cross(cc, "Entrance", "Tunnel A"))),
            (13, lambda: self.unknown_card("5A7F11C2")),                 # visitor without access
            (17, d and (lambda: self.cross(d, "Entrance", "Tunnel A"))),
            (22, h and (lambda: self.pre_alarm(h, "FALL", 0.81))),       # A trips ...
            (27, h and (lambda: self.back_normal(h, "CANCELLED", "FALL"))),   # ... and cancels: OK
            (31, d and (lambda: self.cross(d, "Tunnel A", "Entrance"))),  # D goes back out
            (35, h and (lambda: self.pre_alarm(h, "FALL", 0.93))),       # A falls for real
            (45, h and (lambda: self.alarm(h, "FALL"))),                 # no cancel in 10 s -> ALARM
            (55, h and (lambda: self.back_normal(h, "ACKNOWLEDGED", "FALL"))),   # rescue reached A
            (58, self.stray_helmet),                                     # helmet not in the table
            (60, h and (lambda: self.set(h, gas=1450))),                 # gas rising in Tunnel A
            (62, h and (lambda: self.set(h, gas=2380))),
            (63, h and (lambda: self.alarm(h, "GAS"))),
            (72, h and (lambda: self.set(h, gas=520))),
            (73, h and (lambda: self.back_normal(h, "ACKNOWLEDGED", "GAS"))),
            (76, h and (lambda: self.low_battery(h))),
            (79, h and (lambda: self.go_silent(h))),                     # helmet stops sending
            (87, h and (lambda: self.last_will(h))),
            (97, h and (lambda: self.come_back(h))),
            (100, a and (lambda: self.cross(a, "Tunnel A", "Entrance"))),     # everybody leaves
            (103, cc and (lambda: self.cross(cc, "Tunnel A", "Entrance"))),
            (106, b and (lambda: self.cross(b, "Tunnel A", "Entrance"))),
            (112, lambda: None),                                         # short pause, then again
        ]
        return [(t, f) for t, f in steps if f]

    def run(self):
        self.q.put(("demo_status", self, "running", "ok"))
        while not self.stop_event.is_set():
            steps = self.scenario()
            t0, i, next_beat = time.monotonic(), 0, 1.0
            while not self.stop_event.is_set() and i < len(steps):
                self.el = (time.monotonic() - t0) * self.speed
                while i < len(steps) and steps[i][0] <= self.el:
                    steps[i][1]()
                    i += 1
                if self.el >= next_beat:                    # heartbeat every 2 s, like the helmets
                    self.heartbeats()
                    next_beat += 2
                self.stop_event.wait(0.05)
        self.q.put(("demo_status", self, "off", "off"))


# =====================================================================================
# THE WINDOW
# =====================================================================================
TOPIC_RE = re.compile(r"tsyp14/helmet/([^/\s]+)/(status|alert|event)\s+(\{.*\})")
IMPACT_RE = re.compile(r"impact checked:.*?P\(fall\)\s*=\s*([0-9.]+).*?->\s*(FALL|HAT DROPPED|normal)")
HELMET_QUIET = ("motion:", "MQ-2:")         # periodic helmet lines (every 2 s): not written to the log


class App:
    def __init__(self, root, args):
        self.root = root
        self.args = args
        self.q = queue.Queue()
        self.workers = {}
        self.log_rows = []              # (datetime, source, level, message) for the CSV file
        self.banner = None              # big red banner: {"text": ...}
        self.gate_flash = None          # (colour, until)
        self.toast = None               # (text, until): message next to the gate
        self.sources = {"gate": None, "helmet": None}
        self.mqtt = None
        self.demo = None
        self.seen = {}                  # duplicate filter (same helmet message by MQTT and USB)
        self.info_seen = {}             # same "#" info line repeated: log it once a minute
        self.sound = SoundPlayer()
        self.zone_floor = {}            # zone -> polygon of its floor (used for the gas haze)
        self.hover_id = None            # worker under the mouse
        self.selected_id = None         # worker selected in the table (or clicked on the map)

        self.editor = None              # the Workers > Edit window, when open

        self.records, problem = load_workers()
        for rec in sorted(self.records, key=lambda r: r["id"]):
            self.add_worker(rec)
        self.usb_helmet = self.first_helmet()

        self.build_ui()
        self.draw_static_map()
        self.log("SYSTEM", f"Supervisor started, {len(self.records)} workers from {WORKERS_FILE}", "info")
        if problem:
            self.log("SYSTEM", problem, "warn")

        # start the data sources asked for on the command line
        if args.gate:
            self.connect_port("gate", args.gate)
        if args.helmet:
            self.connect_port("helmet", args.helmet)
        if args.demo:
            self.start_demo()
        if not args.no_mqtt and not args.demo:
            self.start_mqtt()
        elif args.demo and not args.no_mqtt:
            self.log("SYSTEM", "Demo mode: MQTT left off (use the MQTT menu to connect)", "info")
        if not (args.gate or args.helmet or args.demo):
            self.log("SYSTEM", "No serial port given: use the Ports menu to connect the gate", "info")

        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.poll_queue()
        self.animate()
        self.slow_tick()

    # ---------------------------------------------------------------- user interface
    def build_ui(self):
        r = self.root
        r.title("Cave Monitor - underground safety supervisor")
        r.configure(bg="#101010")
        style = ttk.Style(r)
        style.theme_use("clam")                              # needed for coloured table rows on Windows
        style.configure("Treeview", rowheight=int(22 * SCALE), font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        style.configure("Side.TFrame", background="#ececec")
        style.configure("Title.TLabel", background="#ececec", font=("Segoe UI", 11, "bold"))
        style.configure("Ack.TButton", font=("Segoe UI", 10, "bold"), foreground="#b71c1c")

        # menus
        menubar = tk.Menu(r)
        filemenu = tk.Menu(menubar, tearoff=0)
        filemenu.add_command(label="Save Log as CSV\u2026", command=self.save_log, accelerator="Ctrl+S")
        filemenu.add_separator()
        filemenu.add_command(label="Exit", command=self.quit)
        menubar.add_cascade(label="File", menu=filemenu)
        self.ports_menu = tk.Menu(menubar, tearoff=0, postcommand=self.build_ports_menu)
        self.port_submenus = []
        menubar.add_cascade(label="Ports", menu=self.ports_menu)
        self.mqtt_menu = tk.Menu(menubar, tearoff=0, postcommand=self.build_mqtt_menu)
        menubar.add_cascade(label="MQTT", menu=self.mqtt_menu)
        workers_menu = tk.Menu(menubar, tearoff=0)
        workers_menu.add_command(label="Edit\u2026", command=self.open_editor)
        menubar.add_cascade(label="Workers", menu=workers_menu)
        self.demo_menu = tk.Menu(menubar, tearoff=0, postcommand=self.build_demo_menu)
        menubar.add_cascade(label="Demo", menu=self.demo_menu)
        options = tk.Menu(menubar, tearoff=0)
        self.sound_var = tk.BooleanVar(value=True)
        options.add_checkbutton(label="Sound Alarms", variable=self.sound_var,
                                command=lambda: setattr(self.sound, "enabled", self.sound_var.get()))
        # no pulsing / blinking: follows the Windows setting "Animation effects", can be changed here
        self.reduce_motion = tk.BooleanVar(value=not windows_animations_on())
        options.add_checkbutton(label="Reduce Motion (No Blinking)", variable=self.reduce_motion)
        menubar.add_cascade(label="Options", menu=options)
        r.config(menu=menubar)

        # map (left)
        self.canvas = tk.Canvas(r, width=int(MAP_W * SCALE), height=int(MAP_H * SCALE), bg=ROCK,
                                highlightthickness=0)
        self.canvas.bind("<Motion>", self.on_map_motion)
        self.canvas.bind("<Leave>", self.on_map_leave)
        self.canvas.bind("<Button-1>", self.on_map_click)
        r.bind("<Escape>", lambda e: self.acknowledge())
        r.bind("<Control-s>", lambda e: self.save_log())
        self.canvas.grid(row=0, column=0, sticky="nw")

        # side panel (right)
        side = ttk.Frame(r, style="Side.TFrame", padding=6)
        side.grid(row=0, column=1, sticky="nsew")
        r.grid_columnconfigure(1, weight=1)
        r.grid_rowconfigure(0, weight=1)

        ttk.Label(side, text="WORKERS", style="Title.TLabel").pack(anchor="w")
        cols = [("id", "ID", 30), ("name", "Name", 76), ("zone", "Zone", 66), ("state", "Helmet", 112),
                ("gas", "Gas mV", 60), ("batt", "Battery", 50), ("scan", "Last scan", 62)]
        self.table = ttk.Treeview(side, columns=[c[0] for c in cols], show="headings", height=6)
        for key, title, width in cols:
            self.table.heading(key, text=title)
            self.table.column(key, width=int(width * SCALE), anchor="w" if key == "name" else "center",
                              stretch=key == "state")
        self.table.tag_configure("alarm", background="#ffcdd2", foreground="#b71c1c")
        self.table.tag_configure("pre", background="#ffe0b2", foreground="#e65100")
        self.table.tag_configure("gas", background="#fff59d", foreground="#bf360c")
        self.table.tag_configure("nosig", background="#d6d6d6", foreground="#424242")
        self.table.bind("<<TreeviewSelect>>", self.on_table_select)
        self.table.pack(fill="x", pady=(2, 6))

        # details of the worker clicked on the map or in the table
        self.details = ttk.LabelFrame(side, text=" Selected worker ", padding=(8, 4))
        self.details.pack(fill="x", pady=(0, 6))
        self.detail_vars = {}
        fields = [("Name", "name"), ("Zone", "zone"), ("Card UID", "card"), ("Last scan", "scan"),
                  ("Helmet ID", "helmet"), ("Helmet MAC", "mac"), ("Gas", "gas"), ("Battery", "batt")]
        for i, (title, key) in enumerate(fields):
            r_, c_ = divmod(i, 2)
            ttk.Label(self.details, text=title, foreground="#6b6b6b").grid(row=r_, column=c_ * 2, sticky="w",
                                                                         padx=(0, 6))
            var = tk.StringVar(value="-")
            ttk.Label(self.details, textvariable=var, font=("Segoe UI", 9, "bold")).grid(
                row=r_, column=c_ * 2 + 1, sticky="w", padx=(0, 16))
            self.detail_vars[key] = var
        self.details.grid_columnconfigure(1, weight=1)
        self.details.grid_columnconfigure(3, weight=1)

        btns = ttk.Frame(side, style="Side.TFrame")
        btns.pack(fill="x", pady=(0, 6))
        ttk.Button(btns, text="Acknowledge (Esc)", style="Ack.TButton", command=self.acknowledge).pack(
            side="left", fill="x", expand=True, padx=(0, 4))
        ttk.Button(btns, text="Save Log (Ctrl+S)", command=self.save_log).pack(side="left", fill="x", expand=True)

        ttk.Label(side, text="EVENT LOG (newest first)", style="Title.TLabel").pack(anchor="w")
        logframe = ttk.Frame(side)
        logframe.pack(fill="both", expand=True, pady=(2, 0))
        self.logview = ttk.Treeview(logframe, columns=("time", "src", "msg"), show="headings")
        self.logview.heading("time", text="Time")
        self.logview.heading("src", text="Source")
        self.logview.heading("msg", text="Event")
        self.logview.column("time", width=int(64 * SCALE), stretch=False, anchor="center")
        self.logview.column("src", width=int(62 * SCALE), stretch=False, anchor="center")
        self.logview.column("msg", width=int(330 * SCALE), stretch=True)
        self.logview.tag_configure("alarm", foreground="#c62828", font=("Segoe UI", 9, "bold"))
        self.logview.tag_configure("warn", foreground="#e65100")
        self.logview.tag_configure("ok", foreground="#2e7d32")
        self.logview.tag_configure("info", foreground="#6b6b6b")
        sb = ttk.Scrollbar(logframe, orient="vertical", command=self.logview.yview)
        self.logview.configure(yscrollcommand=sb.set)
        self.logview.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # status bar (bottom)
        bar = tk.Frame(r, bg="#202020")
        bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.status_labels = {}
        for key in ("gate", "helmet", "mqtt", "demo"):
            lab = tk.Label(bar, text="", bg="#202020", fg="#9e9e9e", font=("Segoe UI", 9), padx=10)
            lab.pack(side="left")
            self.status_labels[key] = lab
        self.clock_label = tk.Label(bar, text="", bg="#202020", fg="#e0e0e0", font=("Consolas", 10), padx=10)
        self.clock_label.pack(side="right")
        self.set_status("gate", "Gate: off", "off")
        self.set_status("helmet", "Helmet USB: off", "off")
        self.set_status("mqtt", "MQTT: off", "off")
        self.set_status("demo", "", "off")

    def set_status(self, key, text, level):
        colours = {"ok": "#69f0ae", "warn": "#ffb74d", "error": "#ff5252", "off": "#9e9e9e"}
        self.status_labels[key].config(text=text, fg=colours.get(level, "#9e9e9e"))

    # ---------------------------------------------------------------- menus
    def build_ports_menu(self):
        m = self.ports_menu
        m.delete(0, "end")
        for sub in self.port_submenus:
            sub.destroy()
        self.port_submenus = []
        if list_ports is None:
            m.add_command(label="pyserial is missing: python -m pip install pyserial", state="disabled")
            return
        ports = sorted(list_ports.comports(), key=lambda p: p.device)
        if not ports:
            m.add_command(label="No COM port found: plug the ESP32 in", state="disabled")
        for p in ports:
            used = [role for role, s in self.sources.items() if s is not None and s.port == p.device]
            sub = tk.Menu(m, tearoff=0)
            sub.add_command(label="Use as RFID Gate (Supervisor ESP32)",
                            command=lambda d=p.device: self.connect_port("gate", d))
            sub.add_command(label="Use as Helmet (USB)",
                            command=lambda d=p.device: self.connect_port("helmet", d))
            self.port_submenus.append(sub)
            label = f"{p.device}  -  {p.description}" + (f"   [{used[0]}]" if used else "")
            m.add_cascade(label=label, menu=sub)
        m.add_separator()
        for role, name in (("gate", "Gate"), ("helmet", "Helmet USB")):
            s = self.sources[role]
            m.add_command(label=f"Disconnect {name}" + (f" ({s.port})" if s else ""),
                          state="normal" if s else "disabled",
                          command=lambda ro=role: self.disconnect_port(ro))
        m.add_command(label="Refresh List", command=lambda: None)

    def build_mqtt_menu(self):
        m = self.mqtt_menu
        m.delete(0, "end")
        m.add_command(label=f"Connect to {MQTT_HOST}", command=self.start_mqtt,
                      state="disabled" if self.mqtt else "normal")
        m.add_command(label="Disconnect", command=self.stop_mqtt, state="normal" if self.mqtt else "disabled")

    def build_demo_menu(self):
        m = self.demo_menu
        m.delete(0, "end")
        m.add_command(label="Start Demo Scenario", command=self.start_demo,
                      state="disabled" if self.demo else "normal")
        m.add_command(label="Stop Demo", command=self.stop_demo, state="normal" if self.demo else "disabled")

    # ---------------------------------------------------------------- start / stop sources
    def connect_port(self, role, port):
        other = "helmet" if role == "gate" else "gate"
        if self.sources[other] is not None and self.sources[other].port == port:
            self.disconnect_port(other)                     # one port cannot be both
        self.disconnect_port(role)
        src = SerialSource(role, port, self.q)
        self.sources[role] = src
        src.start()
        self.log("SYSTEM", f"{'Gate' if role == 'gate' else 'Helmet USB'}: using {port}", "info")

    def disconnect_port(self, role):
        src = self.sources[role]
        if src is not None:
            src.stop()
            self.sources[role] = None
            self.set_status(role, ("Gate" if role == "gate" else "Helmet USB") + ": off", "off")

    def start_mqtt(self):
        if self.mqtt is None:
            self.mqtt = MqttSource(self.q)
            self.mqtt.start()

    def stop_mqtt(self):
        if self.mqtt is not None:
            self.mqtt.stop()
            self.mqtt = None
            self.set_status("mqtt", "MQTT: off", "off")

    def start_demo(self, speed=1.0):
        if self.demo is None:
            self.demo = DemoRunner(self.q, [dict(r) for r in self.records], speed)
            self.demo.start()
            self.log("SYSTEM", "Demo scenario started (simulated gate and helmets, workers from the table)", "info")

    def stop_demo(self):
        if self.demo is not None:
            self.demo.stop()
            self.demo = None
            self.set_status("demo", "", "off")
            self.log("SYSTEM", "Demo stopped", "info")

    def quit(self):
        for role in ("gate", "helmet"):
            if self.sources[role]:
                self.sources[role].stop()
        if self.mqtt:
            try:
                self.mqtt.client.disconnect()
                self.mqtt.client.loop_stop()
            except Exception:
                pass
        if self.demo:
            self.demo.stop()
        self.root.destroy()

    # ---------------------------------------------------------------- event log
    def log(self, source, text, level="info"):
        now = datetime.datetime.now()
        self.log_rows.append((now, source, level, text))
        if len(self.log_rows) > 20000:
            self.log_rows = self.log_rows[-10000:]
        self.logview.insert("", 0, values=(now.strftime("%H:%M:%S"), source, text), tags=(level,))
        children = self.logview.get_children()
        if len(children) > 500:
            self.logview.delete(*children[500:])

    def log_info(self, source, text):
        """'#' information lines: logged, but the same line at most once a minute (the
        supervisor ESP32 repeats its MAC address every 15 s)."""
        now = time.monotonic()
        if now - self.info_seen.get(text, -1e9) < 60:
            return
        self.info_seen[text] = now
        self.log(source, text, "info")

    def save_log(self):
        name = f"cave_log_{datetime.datetime.now():%Y%m%d_%H%M%S}.csv"
        path = filedialog.asksaveasfilename(title="Save the event log", initialfile=name,
                                            defaultextension=".csv", filetypes=[("CSV file", "*.csv")])
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                wr = csv.writer(f)
                wr.writerow(["date", "time", "source", "level", "event"])
                for t, src, level, text in self.log_rows:
                    wr.writerow([t.strftime("%Y-%m-%d"), t.strftime("%H:%M:%S"), src, level, text])
        except OSError as e:
            messagebox.showerror("Save log", f"Could not write the file:\n{e}")
            return
        self.log("SYSTEM", f"Log saved: {path} ({len(self.log_rows)} events)", "ok")

    def acknowledge(self):
        if self.banner:
            self.log("SUPERVISOR", f"Acknowledged: {self.banner['text']}", "ok")
            self.banner = None
        self.toast = None

    # ---------------------------------------------------------------- reading the queue
    def poll_queue(self):
        for _ in range(300):                                 # at most 300 messages per round
            try:
                msg = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self.handle(msg)
            except Exception as e:                           # a bad message must never stop the app
                self.log("SYSTEM", f"Could not handle a message: {e!r}", "warn")
        self.root.after(50, self.poll_queue)

    def handle(self, msg):
        kind = msg[0]
        if kind == "gate_line":
            self.handle_gate_line(msg[1])
        elif kind == "helmet_line":
            self.handle_helmet_line(msg[1])
        elif kind == "mqtt":
            self.handle_mqtt(msg[1], msg[2])
        elif kind == "port":
            _, role, src, text, level = msg
            if src is self.sources[role]:                    # ignore messages from a port we closed
                name = "Gate" if role == "gate" else "Helmet USB"
                old = self.status_labels[role].cget("text")
                new = f"{name} {src.port}: {text}"
                self.set_status(role, new, level)
                if new != old:
                    self.log("SYSTEM", new, "ok" if level == "ok" else "warn" if level != "off" else "info")
        elif kind == "mqtt_status":
            _, src, text, level = msg
            if src is self.mqtt:
                new = f"MQTT: {text}"
                if new != self.status_labels["mqtt"].cget("text"):
                    self.log("SYSTEM", new, "ok" if level == "ok" else "warn")
                self.set_status("mqtt", new, level)
        elif kind == "demo_status":
            _, src, text, level = msg
            if src is self.demo:
                self.set_status("demo", "DEMO: " + text, level)

    # ---------------------------------------------------------------- RFID gate
    def handle_gate_line(self, line):
        if line.startswith("@ZONE,"):
            p = [s.strip() for s in line.split(",")]
            if len(p) >= 4 and p[1].isdigit():
                self.on_zone(int(p[1]), p[2], p[3])
            else:
                self.log("GATE", f"Bad line: {line}", "warn")
        elif line.startswith("@CARD,"):
            p = [s.strip() for s in line.split(",")]
            if len(p) >= 3:
                self.on_card(p[1], p[2] == "1")
        elif line.startswith("#"):
            m = TOPIC_RE.search(line)
            if m:   # helmet message forwarded by the supervisor ESP32 over ESP-NOW (no WiFi needed)
                self.handle_helmet_msg(m.group(1), m.group(2), m.group(3), "ESP-NOW")
                return
            self.log_info("GATE", line.lstrip("#").strip())
        # any other line (e.g. the gate's own text when plugged in directly) is ignored

    def add_worker(self, rec, in_table=True):
        w = Worker(rec, in_table)
        self.workers[w.id] = w
        self.place_worker(w, START_ZONE, highlight=False)
        return w

    def worker_by_id(self, wid):
        """Worker for an @ZONE ID. An ID missing from the table is still shown, with a warning."""
        w = self.workers.get(wid)
        if w is None:
            rec = clean_record({"id": wid, "name": f"Worker {wid}",
                                "color": WORKER_COLOURS[(wid - 1) % len(WORKER_COLOURS)]})
            w = self.add_worker(rec, in_table=False)
            self.log("GATE", f"Worker ID {wid} is not in the workers table: add it in Workers > Edit", "warn")
        return w

    def worker_by_card(self, uid):
        uid = uid.upper()
        return next((w for w in self.workers.values() if w.card_uid and w.card_uid == uid), None)

    def worker_by_helmet(self, helmet):
        return next((w for w in self.workers.values() if w.helmet == helmet), None)

    def first_helmet(self):
        """Helmet on USB until a USB line names it: the first helmet of the table."""
        return next((w.helmet for w in sorted(self.workers.values(), key=lambda x: x.id) if w.helmet), "")

    def place_worker(self, w, zone, highlight=True):
        """Put worker w in the first free fixed place of 'zone'. The other workers never move:
        we only know the zone of the last RFID scan, not where the worker stands in it."""
        used = {x.slot for x in self.workers.values() if x is not w and x.zone == zone}
        old = w.pos
        w.zone = zone
        w.slot = next(i for i in range(len(self.workers) + 1) if i not in used)
        w.pos = slot_position(zone, w.slot)
        if highlight:
            w.arrive_t = time.monotonic()
            w.ghost = old if old != w.pos else None

    def on_zone(self, wid, frm, to):
        w = self.worker_by_id(wid)
        w.last_update = clock()
        if to not in ZONES:
            self.log("GATE", f"Zone '{to}' is not on the map (names must match the firmware)", "warn")
        if frm == to:                                        # gate start-up: just the starting zone
            if w.zone != to:
                self.place_worker(w, to, highlight=False)
            self.log("GATE", f"{w.name} starts in {to}", "info")
            return
        if w.zone != to:                                     # disappears from the old zone, appears in the new
            self.place_worker(w, to)
        else:
            w.arrive_t = time.monotonic()                    # already shown there: just highlight it
        w.last_scan = clock()
        if passes_gate(frm, to):
            self.flash_gate(GREEN)
        self.log("GATE", f"{w.name}: {frm} -> {to}", "ok")

    def on_card(self, uid, known):
        """known = what the gate decided (1 = opened). The name comes from OUR workers table."""
        w = self.worker_by_card(uid)
        if known:
            self.flash_gate(GREEN)
            if w:
                self.log("GATE", f"Card {uid} - {w.name}", "info")
            else:
                self.log("GATE", f"UNKNOWN CARD {uid} (opened by the gate, not in the workers table: "
                                 f"add it in Workers > Edit)", "warn")
        else:
            self.flash_gate(RED, 3.0)
            self.toast = (f"UNKNOWN CARD {uid} - ACCESS REFUSED", time.monotonic() + 5)
            self.sound.play("card")
            if w:
                self.log("GATE", f"Card {uid} - {w.name} REFUSED at the gate (card missing in the gate "
                                 f"firmware?)", "alarm")
            else:
                self.log("GATE", f"UNKNOWN CARD {uid} refused at the gate", "alarm")

    def flash_gate(self, colour, seconds=1.6):
        self.gate_flash = (colour, time.monotonic() + seconds)

    # ---------------------------------------------------------------- helmet
    def handle_helmet_line(self, line):
        if not line.startswith("#"):
            return                                           # "ax,ay,az,gx,gy,gz" sample lines
        m = TOPIC_RE.search(line)
        if m:
            self.usb_helmet = m.group(1)
            self.handle_helmet_msg(m.group(1), m.group(2), m.group(3), "USB")
            return
        m = IMPACT_RE.search(line)
        if m:
            result = m.group(2)
            w = self.worker_of_helmet(self.usb_helmet) if self.usb_helmet else None
            who = w.name if w else (self.usb_helmet or "helmet on USB")
            self.log("HELMET", f"{who}: impact checked, P(fall) = {float(m.group(1)):.2f} -> {result}",
                     "warn" if result != "normal" else "info")
            if w and result != "normal":
                self.start_prealarm(w, "FALL" if result == "FALL" else "HAT_DROPPED")
            return
        text = line.lstrip("#").strip()
        if text and not text.startswith(HELMET_QUIET):
            self.log_info("HELMET", text)

    def handle_mqtt(self, topic, payload):
        parts = topic.split("/")
        if len(parts) == 4 and parts[0] == "tsyp14" and parts[1] == "helmet" and parts[3] in ("status", "alert", "event"):
            self.handle_helmet_msg(parts[2], parts[3], payload, "MQTT")

    def worker_of_helmet(self, helmet):
        """Worker wearing this helmet (workers table). None + a log line (once a minute) if nobody."""
        w = self.worker_by_helmet(helmet)
        if w is None:
            now = time.monotonic()
            key = "unassigned:" + helmet
            if now - self.info_seen.get(key, -1e9) >= 60:
                self.info_seen[key] = now
                self.log("HELMET", f"unassigned helmet {helmet} (give it to a worker in Workers > Edit)", "warn")
        return w

    def handle_helmet_msg(self, helmet, kind, raw, source):
        # The helmet prints every MQTT message on USB too: with both connected, keep only the first copy.
        now = time.monotonic()
        key = (helmet, kind, raw.strip())
        if now - self.seen.get(key, -1e9) < 10:
            return
        self.seen[key] = now
        if len(self.seen) > 1000:
            self.seen = {k: t for k, t in self.seen.items() if now - t < 10}
        try:
            data = json.loads(raw)
        except ValueError:
            self.log("HELMET", f"Bad JSON from {helmet} ({source}): {raw[:60]}", "warn")
            return
        if not isinstance(data, dict):
            return
        w = self.worker_of_helmet(helmet)
        if w is None:
            return
        w.last_update = clock()
        if isinstance(data.get("gas"), (int, float)):
            w.gas = int(data["gas"])
        if isinstance(data.get("battery"), (int, float)):
            w.battery = int(data["battery"])

        if kind == "status":
            if data.get("online") is False:                  # last will: the broker says the helmet is gone
                self.set_no_signal(w, "helmet offline (broker last will)")
                return
            w.last_status = now
            if w.no_signal:
                w.no_signal = False
                self.log("HELMET", f"{w.name}: helmet signal back", "ok")
            st = data.get("state")
            if not st:
                return
            w.helmet_state = st
            if st == "NORMAL" and w.alarm:                   # missed the CANCELLED / ACKNOWLEDGED event
                self.log("HELMET", f"{w.name}: helmet back to NORMAL", "ok")
                w.alarm = None
            elif st == "PRE_ALARM" and w.alarm is None:
                self.start_prealarm(w, "?")
            elif st == "ALARM" and w.alarm in (None, "PRE_ALARM"):
                # without WiFi the helmet sends no /alert: use the cause of the pre-alarm
                cause = w.pre_cause if w.alarm == "PRE_ALARM" and w.pre_cause in ALARM_LABEL else "ALARM"
                self.raise_alarm(w, cause)

        elif kind == "alert":
            self.raise_alarm(w, str(data.get("type", "ALARM")))

        elif kind == "event":
            t = data.get("type", "")
            cause = ALARM_LABEL.get(data.get("cause", ""), data.get("cause", "alarm"))
            if t == "PRE_ALARM":
                self.start_prealarm(w, data.get("cause", "?"))
            elif t == "CANCELLED":
                self.log("HELMET", f"{w.name}: {cause} cancelled by the worker (false alarm)", "ok")
                w.alarm = None
            elif t == "ACKNOWLEDGED":
                self.log("HELMET", f"{w.name}: {cause} alarm reset on the helmet", "ok")
                w.alarm = None
            elif t == "LOW_BATTERY":
                volts = f", {data['volts']} V" if "volts" in data else ""
                self.log("HELMET", f"{w.name}: LOW BATTERY ({w.battery}%{volts})", "warn")
            else:
                self.log("HELMET", f"{w.name}: event {t}", "info")

    def start_prealarm(self, w, cause):
        if w.alarm in ALARM_LABEL:                           # already in a real alarm
            return
        if w.alarm == "PRE_ALARM":
            if w.pre_cause == "?" and cause != "?":
                w.pre_cause = cause                          # status came first, now we know the cause
            return
        w.alarm, w.pre_cause, w.pre_start = "PRE_ALARM", cause, time.monotonic()
        what = ALARM_LABEL.get(cause, "possible alarm")
        self.log("HELMET", f"{w.name}: PRE-ALARM ({what}) in {w.zone}, {PRE_ALARM_S} s to cancel", "warn")

    def raise_alarm(self, w, typ):
        if w.alarm == typ:
            return
        w.alarm = typ
        label = ALARM_LABEL.get(typ, typ)
        text = f"{label} - {w.name} - {w.zone} - {clock()}"
        self.banner = {"text": text}
        self.log("ALARM", text, "alarm")
        self.sound.play("gas" if typ == "GAS" else "alarm")

    def set_no_signal(self, w, why):
        if w.no_signal:
            return
        w.no_signal = True
        self.log("HELMET", f"{w.name}: NO SIGNAL ({why}), last known zone {w.zone}", "warn")

    # ---------------------------------------------------------------- timers
    def slow_tick(self):
        """Every 0.5 s: NO SIGNAL check, table, clock."""
        now = time.monotonic()
        for w in self.workers.values():
            if w.last_status is not None and not w.no_signal and now - w.last_status > NO_SIGNAL_S:
                self.set_no_signal(w, f"no status for {NO_SIGNAL_S} s")
        self.refresh_table()
        self.clock_label.config(text=datetime.datetime.now().strftime("%Y-%m-%d  %H:%M:%S"))
        self.root.after(500, self.slow_tick)

    def helmet_text(self, w):
        if not w.helmet:
            return "no helmet", ""
        if w.no_signal:
            return "NO SIGNAL", "nosig"
        if w.alarm == "PRE_ALARM":
            left = max(0, math.ceil(PRE_ALARM_S - (time.monotonic() - w.pre_start)))
            return f"PRE-ALARM {ALARM_LABEL.get(w.pre_cause, '')} {left}s".replace("  ", " "), "pre"
        if w.alarm == "GAS":
            return "GAS ALARM", "gas"
        if w.alarm:
            return ALARM_LABEL.get(w.alarm, w.alarm), "alarm"
        if w.last_status is None:
            return "waiting\u2026", ""
        return w.helmet_state or "online", ""

    def refresh_table(self):
        for iid in self.table.get_children():               # workers removed from the table
            if int(iid[1:]) not in self.workers:
                self.table.delete(iid)
        for i, w in enumerate(sorted(self.workers.values(), key=lambda x: x.id)):
            state, tag = self.helmet_text(w)
            values = (w.id, w.name, w.zone, state,
                      "-" if w.gas is None else w.gas,
                      "-" if w.battery is None else f"{w.battery}%", w.last_scan)
            iid = f"w{w.id}"
            if self.table.exists(iid):
                self.table.item(iid, values=values, tags=(tag,) if tag else ())
                self.table.move(iid, "", i)
            else:
                self.table.insert("", i, iid=iid, values=values, tags=(tag,) if tag else ())
        self.refresh_details()

    def refresh_details(self):
        w = self.workers.get(self.selected_id)
        v = self.detail_vars
        if w is None:
            for var in v.values():
                var.set("-")
            v["name"].set("click a worker on the map or in the table")
            return
        v["name"].set(f"{w.name} (ID {w.id})" + ("" if w.in_table else " - not in the table"))
        v["zone"].set(w.zone)
        v["card"].set(w.card_uid or "-")
        v["scan"].set(w.last_scan)
        v["helmet"].set(w.helmet or "no helmet")
        v["mac"].set(w.helmet_mac or "-")
        v["gas"].set("-" if w.gas is None else f"{w.gas} mV")
        v["batt"].set("-" if w.battery is None else f"{w.battery} %")

    # ---------------------------------------------------------------- the static map
    def draw_static_map(self):
        c = self.canvas
        rng = random.Random(42)                             # same cave every time

        # rock texture
        for _ in range(900):
            x, y, r = rng.uniform(0, MAP_W), rng.uniform(0, MAP_H), rng.choice((1, 1, 1.5, 2, 3))
            c.create_oval(x - r, y - r, x + r, y + r, fill=rng.choice(ROCK_DOTS), outline="")
        for _ in range(28):                                  # cracks in the rock
            x, y = rng.uniform(0, MAP_W), rng.uniform(0, MAP_H)
            pts = [(x, y)]
            for _ in range(rng.randint(2, 4)):
                x, y = x + rng.uniform(-22, 22), y + rng.uniform(-22, 22)
                pts.append((x, y))
            c.create_line(*sum(pts, ()), fill="#0f0d0b", width=1)

        # irregular shapes, prepared first so walls and floors use the same random numbers
        chambers = {name: self.make_blob(rng, center, rx, ry) for name, (center, rx, ry) in CHAMBERS.items()}
        passages = [(SURFACE_PASSAGE, 56, FLOOR_TUNNEL), (TUNNEL_LINE, TUNNEL_W, FLOOR_TUNNEL),
                    (ZONE_LINKS[("Tunnel A", "Storage")], 44, FLOOR_TUNNEL),
                    (ZONE_LINKS[("Tunnel A", "Workshop")], 46, FLOOR_TUNNEL)]
        passages += [(d, 26, FLOOR_OLD) for d in OLD_DRIFTS]
        blobs = [self.make_passage_blobs(rng, pts, w) for pts, w, _ in passages]

        # 1) walls (dark rim)
        for wall, _ in chambers.values():
            c.create_polygon(*wall, fill=WALL, outline="", smooth=True)
        for (pts, w, _), (wall_blobs, _) in zip(passages, blobs):
            c.create_line(*sum(pts, ()), width=w + 18, fill=WALL, capstyle="round", joinstyle="round")
            for x, y, r in wall_blobs:
                c.create_oval(x - r, y - r, x + r, y + r, fill=WALL, outline="")
        # 2) floors (old drifts first, so the real tunnels cover them)
        for (pts, w, colour), (_, floor_blobs) in sorted(zip(passages, blobs), key=lambda p: p[0][2] != FLOOR_OLD):
            c.create_line(*sum(pts, ()), width=w, fill=colour, capstyle="round", joinstyle="round")
            for x, y, r in floor_blobs:
                c.create_oval(x - r, y - r, x + r, y + r, fill=colour, outline="")
        for name, (_, floor) in chambers.items():
            c.create_polygon(*floor, fill=FLOOR_CHAMBER, outline="", smooth=True)
            self.zone_floor[name] = floor
        # 3) gravel on the floors
        for name, ((cx, cy), rx, ry) in CHAMBERS.items():
            for _ in range(70):
                a, k = rng.uniform(0, 2 * math.pi), math.sqrt(rng.uniform(0, 0.8))
                x, y = cx + rx * k * math.cos(a), cy + ry * k * math.sin(a)
                c.create_oval(x - 1.5, y - 1.5, x + 1.5, y + 1.5, fill=rng.choice(("#6b5f50", "#8e816e")), outline="")
        for pts, w, colour in passages:
            for x, y in self.densify(pts, 7):
                if rng.random() < 0.6:
                    x, y = x + rng.uniform(-w / 2.6, w / 2.6), y + rng.uniform(-w / 2.6, w / 2.6)
                    c.create_oval(x - 1.3, y - 1.3, x + 1.3, y + 1.3, fill="#857761", outline="")

        # surface access at the map edge (the adit), hazard stripes
        c.create_rectangle(0, 330, 10, 384, fill=YELLOW, outline="")
        for y in range(330, 384, 10):
            c.create_line(0, y + 8, 10, y, fill="black", width=3)
        c.create_text(48, 318, text="◄ SURFACE", fill="#e0e0e0", font=("Segoe UI", 8, "bold"))

        # the RFID gate: yellow / black bar across the passage + the reader on the wall
        c.create_line(GATE_X, GATE_Y1, GATE_X, GATE_Y2, fill=YELLOW, width=6)
        c.create_line(GATE_X, GATE_Y1, GATE_X, GATE_Y2, fill="black", width=6, dash=(6, 6))
        c.create_rectangle(GATE_X + 6, GATE_Y1 - 18, GATE_X + 30, GATE_Y1 - 2, fill="#263238", outline="#b0bec5")
        c.create_text(GATE_X + 18, GATE_Y1 - 10, text="RFID", fill="#b0bec5", font=("Segoe UI", 6, "bold"))
        for k in (1, 2):                                     # radio waves
            c.create_arc(GATE_X + 30 - 6 * k, GATE_Y1 - 16 - 6 * k, GATE_X + 30 + 6 * k, GATE_Y1 - 4 + 6 * k,
                         start=-40, extent=80, style="arc", outline="#b0bec5")
        c.create_text(GATE_X, GATE_Y2 + 12, text="GATE", fill="#ffe082", font=("Segoe UI", 8, "bold"))

        self.draw_legend()
        self.draw_compass(815, 285)
        if SCALE != 1:                                       # bigger screen scaling: grow the map
            c.scale("all", 0, 0, SCALE, SCALE)

    @staticmethod
    def make_blob(rng, center, rx, ry, n=18):
        """Irregular cave chamber: (wall polygon, floor polygon)."""
        cx, cy = center
        wall, floor = [], []
        for i in range(n):
            a = 2 * math.pi * i / n
            k = 1 + rng.uniform(-0.13, 0.13)
            kw = k + 0.17 + rng.uniform(-0.04, 0.08)
            floor += [cx + rx * k * math.cos(a), cy + ry * k * math.sin(a)]
            wall += [cx + rx * kw * math.cos(a), cy + ry * kw * math.sin(a)]
        return wall, floor

    @staticmethod
    def densify(pts, step):
        out = []
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            n = max(1, int(math.hypot(x2 - x1, y2 - y1) / step))
            out += [(x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n) for i in range(n)]
        return out + [pts[-1]]

    def make_passage_blobs(self, rng, pts, width):
        """Bumps along a passage so its walls look rough instead of straight."""
        wall, floor = [], []
        for x, y in self.densify(pts, 10):
            wall.append((x + rng.uniform(-4, 4), y + rng.uniform(-4, 4), width / 2 + rng.uniform(6, 14)))
            floor.append((x + rng.uniform(-3, 3), y + rng.uniform(-3, 3), width / 2 * rng.uniform(0.82, 1.02)))
        return wall, floor

    def draw_legend(self):
        c = self.canvas
        x0, y0 = 10, 446
        c.create_rectangle(x0, y0, x0 + 222, y0 + 146, fill="#14110e", outline="#5d5348")
        c.create_text(x0 + 10, y0 + 12, text="LEGEND", anchor="w", fill="#e0e0e0", font=("Segoe UI", 9, "bold"))
        rows = ["Worker (ID)", "Pre-alarm (10 s to cancel)", "Fall / hat dropped / SOS",
                "Gas detected in the zone", "No signal (last known zone)", "RFID gate"]
        for i, text in enumerate(rows):
            x, y = x0 + 20, y0 + 32 + i * 17
            if i == 0:
                c.create_oval(x - 7, y - 7, x + 7, y + 7, fill=WORKER_COLOURS[0], outline="white")
                c.create_text(x, y, text="1", fill="black", font=("Segoe UI", 7, "bold"))
            elif i == 1:
                c.create_oval(x - 7, y - 7, x + 7, y + 7, outline=ORANGE, width=3)
            elif i == 2:
                c.create_oval(x - 7, y - 7, x + 7, y + 7, outline=RED, width=3)
            elif i == 3:
                c.create_rectangle(x - 8, y - 6, x + 8, y + 6, fill=YELLOW, outline="", stipple="gray50")
            elif i == 4:
                c.create_oval(x - 7, y - 7, x + 7, y + 7, fill=GREY, outline="#bbbbbb")
                c.create_text(x, y, text="?", fill="white", font=("Segoe UI", 7, "bold"))
            else:
                c.create_line(x, y - 7, x, y + 7, fill=YELLOW, width=4)
                c.create_line(x, y - 7, x, y + 7, fill="black", width=4, dash=(3, 3))
            c.create_text(x + 16, y, text=text, anchor="w", fill="#cfcfcf", font=("Segoe UI", 8))
        c.create_line(x0 + 10, y0 + 128, x0 + 212, y0 + 128, fill="#3a332c")
        c.create_text(x0 + 10, y0 + 137, text="Position = zone of the last RFID scan", anchor="w",
                      fill="#bdbdbd", font=("Segoe UI", 8))

    def draw_compass(self, x, y):
        c = self.canvas
        c.create_oval(x - 24, y - 24, x + 24, y + 24, fill="#14110e", outline="#5d5348")
        c.create_polygon(x, y - 20, x - 6, y, x + 6, y, fill="#e53935", outline="")
        c.create_polygon(x, y + 20, x - 6, y, x + 6, y, fill="#cfcfcf", outline="")
        c.create_text(x, y - 33, text="N", fill="#e0e0e0", font=("Segoe UI", 9, "bold"))
        for dx, dy, t in ((31, 0, "E"), (-31, 0, "W"), (0, 32, "S")):
            c.create_text(x + dx, y + dy, text=t, fill="#8d8d8d", font=("Segoe UI", 7))
        # scale bar: 80 px = 20 m (the map is a sketch, not a survey)
        sx, sy = x - 40, y + 58
        c.create_line(sx, sy, sx + 80, sy, fill="#e0e0e0", width=2)
        for k in (0, 40, 80):
            c.create_line(sx + k, sy - 4, sx + k, sy + 4, fill="#e0e0e0", width=2)
        c.create_text(sx + 40, sy - 11, text="20 m", fill="#e0e0e0", font=("Segoe UI", 8))

    # ---------------------------------------------------------------- workers table
    def open_editor(self):
        if self.editor is not None and self.editor.win.winfo_exists():
            self.editor.win.lift()
            self.editor.win.focus_force()
            return
        self.editor = WorkersEditor(self, [dict(r) for r in self.records])

    def apply_records(self, records):
        """Save the edited table and use it at once (map, table, card and helmet lookups)."""
        save_workers(records)                               # may raise OSError: the editor shows it
        new_ids = {r["id"] for r in records}
        for wid in [wid for wid, w in self.workers.items() if wid not in new_ids and w.in_table]:
            del self.workers[wid]                           # removed from the table: off the map
            if self.selected_id == wid:
                self.selected_id = None
        for rec in records:
            w = self.workers.get(rec["id"])
            if w is None:
                self.add_worker(rec)
            else:
                old_helmet = w.helmet
                w.set_record(rec)
                w.in_table = True
                if w.helmet != old_helmet:
                    w.reset_helmet()
        self.records = records
        if not self.usb_helmet or self.worker_by_helmet(self.usb_helmet) is None:
            self.usb_helmet = self.first_helmet()
        self.refresh_table()
        self.log("SYSTEM", f"Workers table saved: {len(records)} workers in {WORKERS_FILE}", "ok")

    # ---------------------------------------------------------------- map: mouse
    def worker_at(self, event):
        """Worker circle under the mouse, or None."""
        x, y = event.x / SCALE, event.y / SCALE
        for w in self.workers.values():
            if w.pos and math.hypot(w.pos[0] - x, w.pos[1] - y) <= WORKER_R + 4:
                return w
        return None

    def on_map_motion(self, event):
        w = self.worker_at(event)
        new = w.id if w else None
        if new != self.hover_id:
            self.hover_id = new
            self.canvas.config(cursor="hand2" if w else "")

    def on_map_leave(self, event):
        self.hover_id = None
        self.canvas.config(cursor="")

    def on_map_click(self, event):
        """Click a worker = select its row in the table (and the other way round)."""
        w = self.worker_at(event)
        if w:
            iid = f"w{w.id}"
            if self.table.exists(iid):
                self.table.selection_set(iid)
                self.table.see(iid)
        elif self.table.selection():
            self.table.selection_remove(*self.table.selection())

    def on_table_select(self, event):
        sel = self.table.selection()
        self.selected_id = int(sel[0][1:]) if sel else None
        self.refresh_details()

    # ---------------------------------------------------------------- map: drawing (every 40 ms)
    # Workers never move by themselves: a circle stays in its fixed place until the next @ZONE.
    # The only things that change on screen are the alarm rings, the gate flash and the highlights.
    def animate(self):
        try:
            self.draw_dynamic()
        except Exception as e:
            self.log("SYSTEM", f"Drawing error: {e!r}", "warn")
        self.root.after(40, self.animate)

    def draw_dynamic(self):
        c = self.canvas
        c.delete("dyn")
        t = time.monotonic()
        still = self.reduce_motion.get()                     # no blinking / pulsing
        blink = still or int(t * 4) % 2 == 0

        # gas haze over the zone of every worker in GAS alarm
        gas_zones = {w.zone for w in self.workers.values() if w.alarm == "GAS"}
        haze = "#ff5722" if still or int(t * 1.6) % 2 else YELLOW
        for zone in gas_zones:
            if zone in self.zone_floor:
                c.create_polygon(*self.zone_floor[zone], fill=haze, outline="", smooth=True,
                                 stipple="gray50", tags="dyn")
            elif zone == "Tunnel A":
                c.create_line(*sum(TUNNEL_LINE[1:], ()), width=TUNNEL_W + 6, fill=haze, stipple="gray50",
                              capstyle="round", joinstyle="round", tags="dyn")

        # gate flash (green = known worker, red = unknown card)
        if self.gate_flash and t < self.gate_flash[1] and (still or int(t * 8) % 2 == 0):
            colour = self.gate_flash[0]
            c.create_line(GATE_X, GATE_Y1 - 4, GATE_X, GATE_Y2 + 4, fill=colour, width=10, tags="dyn")
            c.create_oval(GATE_X + 4, GATE_Y1 - 22, GATE_X + 32, GATE_Y1 + 2, outline=colour, width=3, tags="dyn")
        if self.toast and t < self.toast[1]:
            self.label_box(GATE_X + 5, GATE_Y2 + 34, self.toast[0], "white", RED if blink else "#8b0000", "#ffffff", 9)

        # zone name + how many workers inside, e.g. "Tunnel A - 2 workers"
        counts = {}
        for w in self.workers.values():
            counts[w.zone] = counts.get(w.zone, 0) + 1
        for zone in ZONES:
            x, y = ZONE_LABEL_POS[zone]
            n = counts.get(zone, 0)
            text = f"{zone} - {n} worker{'s' if n != 1 else ''}"
            if zone in gas_zones:
                self.label_box(x, y, text + "  ⚠ GAS", "black", haze, YELLOW, 10)
            else:
                self.label_box(x, y, text, "#ffe9c4" if n else "#a89c8c", "#14110e", "#6d6256", 10)
        others = sorted({w.zone for w in self.workers.values() if w.zone not in ZONES})
        if others:
            self.label_box(OTHER_ZONE_POS[0], OTHER_ZONE_POS[1] - 32, "Other zone: " + ", ".join(others),
                           "#ffe9c4", "#14110e", ORANGE, 9)

        workers = sorted(self.workers.values(), key=lambda x: x.id)
        for w in workers:                                    # arrival highlight after a zone change
            self.draw_arrival(w, t, still)
        for w in workers:
            self.draw_worker(w, t, blink, still)
        focus = self.workers.get(self.hover_id) or self.workers.get(self.selected_id)
        if focus is not None:
            self.draw_info_card(focus)

        # big alarm banner at the top
        if self.banner:
            c.create_rectangle(0, 0, MAP_W, 42, fill=RED if blink else "#9a0007", outline="", tags="dyn")
            c.create_text(MAP_W / 2 - 40, 21, text="⚠  " + self.banner["text"], fill="white",
                          font=("Segoe UI", 17, "bold"), tags="dyn")
            c.create_text(MAP_W - 10, 21, text="Esc = acknowledge", anchor="e", fill="#ffcdd2",
                          font=("Segoe UI", 8), tags="dyn")

        if SCALE != 1:                                       # same scaling as the static map
            c.scale("dyn", 0, 0, SCALE, SCALE)

    def label_box(self, x, y, text, fg, bg, border, size, bold=True):
        """Text on a small dark box: the one label style of the map."""
        c = self.canvas
        tid = c.create_text(x, y, text=text, fill=fg, font=("Segoe UI", size, "bold" if bold else "normal"),
                            justify="center", tags="dyn")
        x1, y1, x2, y2 = c.bbox(tid)
        hw, hh = (x2 - x1) / SCALE / 2, (y2 - y1) / SCALE / 2   # fonts are already scaled by Windows
        c.create_rectangle(x - hw - 6, y - hh - 2, x + hw + 6, y + hh + 2, fill=bg, outline=border, tags="dyn")
        c.tag_raise(tid)

    @staticmethod
    def mix(c1, c2, k):
        """Colour between c1 (k = 0) and c2 (k = 1): used for the fades."""
        a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(f"{round(p + (q - p) * k):02x}" for p, q in zip(a, b))

    def draw_arrival(self, w, t, still):
        """Just changed zone: the old place fades out, a ring opens once around the new place."""
        age = t - w.arrive_t
        if age >= ARRIVE_S:
            w.ghost = None
            return
        c, r, k = self.canvas, WORKER_R, (0.5 if still else age / ARRIVE_S)
        if w.ghost:
            gx, gy = w.ghost
            c.create_oval(gx - r, gy - r, gx + r, gy + r, outline=self.mix(w.color, FLOOR_TUNNEL, k),
                          width=2, dash=(3, 3), tags="dyn")
        x, y = w.pos
        rr = r + 6 if still else r + 4 + 16 * k
        c.create_oval(x - rr, y - rr, x + rr, y + rr, outline=self.mix("#ffffff", FLOOR_TUNNEL, k),
                      width=3, tags="dyn")

    def draw_worker(self, w, t, blink, still):
        """The circle in its fixed place, with its alarm on it."""
        c = self.canvas
        x, y = w.pos
        r = WORKER_R
        if w.id in (self.hover_id, self.selected_id):        # hover / selected: stronger outline
            c.create_oval(x - r - 4, y - r - 4, x + r + 4, y + r + 4, outline="white", width=2,
                          dash=() if w.id == self.hover_id else (4, 3), tags="dyn")
        if w.no_signal:                                      # grey with "?" in the last known zone
            c.create_oval(x - r, y - r, x + r, y + r, fill=GREY, outline="#cfcfcf", width=2, dash=(3, 2), tags="dyn")
            c.create_text(x, y, text="?", fill="white", font=("Segoe UI", 12, "bold"), tags="dyn")
            self.label_box(x, y + r + 11, f"{w.id} NO SIGNAL", "#e0e0e0", "#3a3a3a", "#9e9e9e", 7)
            return
        if w.alarm == "PRE_ALARM":                           # orange pulsing ring + countdown
            pulse = 0.5 if still else (math.sin(t * 2 * math.pi * 1.3) + 1) / 2
            rr = r + 5 + 8 * pulse
            c.create_oval(x - rr, y - rr, x + rr, y + rr, outline=ORANGE, width=3, tags="dyn")
            left = max(0, math.ceil(PRE_ALARM_S - (t - w.pre_start)))
            self.label_box(x, y - r - 18, f"{left} s", "black", ORANGE, ORANGE, 9)
        elif w.alarm in RED_ALARMS:                          # red flashing rings
            if blink:
                c.create_oval(x - r - 7, y - r - 7, x + r + 7, y + r + 7, outline=RED, width=4, tags="dyn")
            c.create_oval(x - r - 13, y - r - 13, x + r + 13, y + r + 13, outline="#b71c1c", width=2, tags="dyn")
            self.label_box(x, y - r - 22, ALARM_LABEL.get(w.alarm, w.alarm), "white",
                           RED if blink else "#8b0000", RED, 9)
        elif w.alarm == "GAS":
            c.create_oval(x - r - 7, y - r - 7, x + r + 7, y + r + 7, outline=YELLOW if blink else RED,
                          width=4, tags="dyn")
            self.label_box(x, y - r - 18, "GAS", "black", YELLOW, RED, 9)
        c.create_oval(x - r, y - r, x + r, y + r, fill=w.color, outline="white", width=2, tags="dyn")
        c.create_text(x, y, text=str(w.id), fill="black", font=("Segoe UI", 10, "bold"), tags="dyn")

    def draw_info_card(self, w):
        """Details of the worker under the mouse (or selected in the table)."""
        state, _ = self.helmet_text(w)
        gas = "-" if w.gas is None else f"{w.gas} mV"
        batt = "-" if w.battery is None else f"{w.battery} %"
        helmet = f"{w.helmet}  ·  {w.helmet_mac or 'MAC -'}" if w.helmet else "no helmet"
        text = (f"{w.name} (ID {w.id})\n{w.zone}  ·  last scan {w.last_scan}\n"
                f"Card {w.card_uid or '-'}\n{helmet}\n{state}  ·  Gas {gas}  ·  Battery {batt}")
        x, y = w.pos                                         # beside the circle, never on its labels
        x = x + WORKER_R + 108 if x < MAP_W - 260 else x - WORKER_R - 108
        y = min(max(y, 80), MAP_H - 40)
        self.label_box(x, y, text, "#fafafa", "#101010", "#e0e0e0", 8, bold=False)


# =====================================================================================
# WORKERS > EDIT: the window to change the workers table (saved in workers.json)
# =====================================================================================
class WorkersEditor:
    FIELDS = [("id", "ID (number the gate sends)"), ("name", "Name"), ("card_uid", "RFID card UID"),
              ("helmet_id", "Helmet ID (MQTT)"), ("helmet_mac", "Helmet MAC")]

    def __init__(self, app, records):
        self.app = app
        self.records = sorted(records, key=lambda r: r["id"])
        self.editing = None                                 # index of the row in the form, None = new
        win = self.win = tk.Toplevel(app.root)
        win.title("Workers")
        win.transient(app.root)
        win.configure(bg="#ececec")
        win.protocol("WM_DELETE_WINDOW", self.cancel)
        win.bind("<Escape>", lambda e: self.cancel())
        frame = ttk.Frame(win, padding=10, style="Side.TFrame")
        frame.pack(fill="both", expand=True)

        cols = [("id", "ID", 40), ("name", "Name", 110), ("card_uid", "Card UID", 100),
                ("helmet_id", "Helmet ID", 90), ("helmet_mac", "Helmet MAC", 130), ("color", "Colour", 70)]
        self.tree = ttk.Treeview(frame, columns=[c[0] for c in cols], show="headings", height=8,
                                 selectmode="browse")
        for key, title, width in cols:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=int(width * SCALE), anchor="w" if key == "name" else "center")
        self.tree.grid(row=0, column=0, columnspan=4, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)

        # the form
        form = ttk.LabelFrame(frame, text=" Worker ", padding=8)
        form.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        self.vars, self.errs = {}, {}
        for i, (key, title) in enumerate(self.FIELDS):
            ttk.Label(form, text=title).grid(row=i * 2, column=0, sticky="w", padx=(0, 8))
            var = tk.StringVar()
            entry = ttk.Entry(form, textvariable=var, width=28)
            entry.grid(row=i * 2, column=1, sticky="ew")
            entry.bind("<Return>", lambda e: self.store())
            if i == 0:
                self.first_entry = entry
            err = ttk.Label(form, text="", foreground="#c62828")
            err.grid(row=i * 2 + 1, column=1, sticky="w")
            self.vars[key], self.errs[key] = var, err
        hints = {"card_uid": "e.g. D739D206 (printed by the gate for a new card)",
                 "helmet_id": "e.g. helmet-01 (HELMET_ID in the helmet firmware)",
                 "helmet_mac": "e.g. 7C:4F:AD:B7:71:40 (for display only)"}
        for i, (key, _) in enumerate(self.FIELDS):
            if key in hints:
                ttk.Label(form, text=hints[key], foreground="#6b6b6b").grid(row=i * 2, column=2, sticky="w", padx=8)
        row = len(self.FIELDS) * 2
        ttk.Label(form, text="Colour").grid(row=row, column=0, sticky="w")
        self.colour = WORKER_COLOURS[0]
        self.swatch = tk.Label(form, width=4, bg=self.colour, relief="solid", bd=1)
        self.swatch.grid(row=row, column=1, sticky="w")
        ttk.Button(form, text="Choose Colour\u2026", command=self.pick_colour).grid(row=row, column=1, sticky="e")
        self.errs["color"] = ttk.Label(form, text="", foreground="#c62828")
        self.errs["color"].grid(row=row + 1, column=1, sticky="w")
        form.grid_columnconfigure(1, weight=1)

        rowbtn = ttk.Frame(frame, style="Side.TFrame")
        rowbtn.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        ttk.Button(rowbtn, text="New Worker", command=self.new).pack(side="left")
        ttk.Button(rowbtn, text="Apply to List (Enter)", command=self.store).pack(side="left", padx=6)
        ttk.Button(rowbtn, text="Delete Worker", command=self.delete).pack(side="left")
        self.status = ttk.Label(frame, text="", foreground="#c62828", wraplength=int(560 * SCALE))
        self.status.grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))

        bottom = ttk.Frame(frame, style="Side.TFrame")
        bottom.grid(row=4, column=0, columnspan=4, sticky="e", pady=(10, 0))
        ttk.Button(bottom, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(bottom, text="Save to workers.json", style="Ack.TButton", command=self.save).pack(
            side="right", padx=6)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)

        self.fill_tree()
        if self.records:
            self.tree.selection_set("r0")
        else:
            self.new()

    def fill_tree(self):
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(self.records):
            self.tree.insert("", "end", iid=f"r{i}", values=(r["id"], r["name"], r["card_uid"] or "-",
                                                             r["helmet_id"] or "no helmet", r["helmet_mac"] or "-",
                                                             r["color"]))

    def show_errors(self, errors):
        for key, lab in self.errs.items():
            lab.config(text=errors.get(key, ""))

    def on_select(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        self.editing = int(sel[0][1:])
        rec = self.records[self.editing]
        for key, _ in self.FIELDS:
            self.vars[key].set(str(rec[key]))
        self.colour = rec["color"]
        self.swatch.config(bg=self.colour)
        self.show_errors({})
        self.status.config(text="")

    def new(self):
        self.tree.selection_remove(*self.tree.selection())
        self.editing = None
        next_id = max([r["id"] for r in self.records] + [0]) + 1
        for key, _ in self.FIELDS:
            self.vars[key].set("")
        self.vars["id"].set(str(next_id))
        self.vars["name"].set(f"Worker {next_id}")
        self.colour = WORKER_COLOURS[(next_id - 1) % len(WORKER_COLOURS)]
        self.swatch.config(bg=self.colour)
        self.show_errors({})
        self.status.config(text="New worker: fill in the form, then Apply to List.", foreground="#2e7d32")
        self.first_entry.focus_set()

    def pick_colour(self):
        rgb, hexa = colorchooser.askcolor(color=self.colour, title="Worker colour", parent=self.win)
        if hexa:
            self.colour = hexa
            self.swatch.config(bg=hexa)

    def form_record(self):
        rec = {key: self.vars[key].get() for key, _ in self.FIELDS}
        rec["color"] = self.colour
        return clean_record(rec)

    def store(self):
        """Put the form into the list (not saved to the file yet)."""
        rec = self.form_record()
        others = [r for i, r in enumerate(self.records) if i != self.editing]
        errors = record_errors(rec, others)
        self.show_errors(errors)
        if errors:
            self.status.config(text="Fix the fields in red.", foreground="#c62828")
            return False
        if self.editing is None:
            self.records.append(rec)
        else:
            self.records[self.editing] = rec
        self.records.sort(key=lambda r: r["id"])
        self.fill_tree()
        idx = self.records.index(rec)
        self.tree.selection_set(f"r{idx}")
        self.status.config(text=f"{rec['name']} updated in the list. Save to keep it.", foreground="#2e7d32")
        return True

    def delete(self):
        if self.editing is None:
            return
        rec = self.records[self.editing]
        if not messagebox.askyesno("Delete worker", f"Delete {rec['name']} (ID {rec['id']}) from the list?",
                                   parent=self.win):
            return
        del self.records[self.editing]
        self.fill_tree()
        self.new()
        self.status.config(text=f"{rec['name']} deleted from the list. Save to keep it.", foreground="#2e7d32")

    def form_changed(self):
        if self.editing is None:
            return False
        return self.form_record() != self.records[self.editing]

    def save(self):
        if self.form_changed() and not self.store():        # unsaved edits in the form: apply them first
            return
        problems = table_errors(self.records)
        if problems:
            self.status.config(text="\n".join(problems), foreground="#c62828")
            return
        try:
            self.app.apply_records([dict(r) for r in self.records])
        except OSError as e:
            self.status.config(text=f"Could not write {WORKERS_FILE}: {e}. Is the folder read-only?",
                               foreground="#c62828")
            return
        self.win.destroy()

    def cancel(self):
        changed = self.form_changed() or [dict(r) for r in self.records] != sorted(
            self.app.records, key=lambda r: r["id"])
        if changed and not messagebox.askyesno("Workers", "Close without saving the changes?", parent=self.win):
            return
        self.win.destroy()


# =====================================================================================
# START
# =====================================================================================
def enable_dpi_awareness():
    """Draw with the real screen pixels on Windows (otherwise a 125 % display makes the window blurry)."""
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def windows_animations_on():
    """Windows setting "Animation effects" (Settings > Accessibility > Visual effects)."""
    try:
        import ctypes
        value = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(value), 0)
        return bool(value.value)
    except Exception:
        return True


def main():
    ap = argparse.ArgumentParser(description="Underground safety supervisor (smart helmet + RFID gate)")
    ap.add_argument("--gate", metavar="COMx", help="serial port of the supervisor ESP32 (RFID gate)")
    ap.add_argument("--helmet", metavar="COMy", help="serial port of the helmet (optional)")
    ap.add_argument("--no-mqtt", action="store_true", help="do not connect to the MQTT broker")
    ap.add_argument("--demo", action="store_true", help="simulated scenario, no hardware needed")
    args = ap.parse_args()

    global SCALE
    enable_dpi_awareness()
    root = tk.Tk()
    dpi_scale = root.winfo_fpixels("1i") / 96.0          # 1.25 on a "125 %" Windows display
    fits = (root.winfo_screenheight() - 190 * dpi_scale) / MAP_H
    SCALE = max(1.0, min(dpi_scale, fits))
    root.minsize(int(1100 * SCALE), int(560 * SCALE))
    App(root, args)
    root.mainloop()


if __name__ == "__main__":
    main()
