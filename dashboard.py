"""
dashboard.py - SMART HELMET SAFETY SYSTEM: live map of the workers, fed by the ESP32 boards over USB.

  python dashboard.py --supervisor COM7               supervisor ESP32 receiving the gate over ESP-NOW
  python dashboard.py --rfid COM5                     RFID checkpoint plugged into THIS laptop (zones)
  python dashboard.py --rfid COM5 --helmet COM6       RFID checkpoint + helmet (zones + alerts)
  python dashboard.py --demo                          no hardware: fake events, to test the screen
  python dashboard.py --list                          show the serial ports of this PC

What it reads (one line per message, 115200 baud):
  RFID checkpoint (firmware/rfid_checkpoint):
      @ZONE,<worker id>,<from zone>,<to zone>      a worker passed the gate
      @CARD,<uid>,<1 = known, 0 = unknown>         a card was read
  Helmet (firmware/tsyp_helmet, every message starts with "#"):
      # impact checked: P(fall) = 0.97  -> FALL   the AI saw a fall (pre-alarm, worker can cancel)
      # tsyp14/helmet/<id>/alert {"type":"FALL"...}   confirmed alarm: FALL, SOS or GAS
      # tsyp14/helmet/<id>/event {"type":"CANCELLED"|"ACKNOWLEDGED"|"LOW_BATTERY"...}
      # tsyp14/helmet/<id>/status {"state":...,"gas":...,"battery":...}   heartbeat every 2 s
  No line from the helmet for NO_SIGNAL_S seconds -> "NO SIGNAL" (helmet broken, unplugged or off).
  Sample lines (ax,ay,az,...) from STREAM_SAMPLES = true are ignored.

Needs:  python -m pip install pyserial   (tkinter comes with Python on Windows)
"""
import argparse
import json
import queue
import re
import threading
import time
import tkinter as tk

# =====================================================
# SETTINGS (change these values)
# =====================================================
WORKERS = {1: "Worker 1", 2: "Worker 2", 3: "Worker 3", 4: "Worker 4"}   # same IDs as rfid_checkpoint.ino
HELMET_WORKER = {"helmet-01": 1}       # which worker wears which helmet (HELMET_ID in tsyp_helmet.ino)
START_ZONE = "Entrance"
NO_SIGNAL_S = 6                        # helmet heartbeat is every 2 s
BAUD = 115200

positions = {                          # where the pins go on the map
    "Entrance": (210, 120),
    "Tunnel A": (430, 90),
    "Storage": (630, 120),
    "Workshop": (430, 320),
}


# =====================================================
# READING THE ESP32 LINES (no window code here, easy to test)
# =====================================================
TOPIC = re.compile(r"tsyp14/helmet/([^/\s]+)/(alert|event|status)\s+(\{.*\})")
PFALL = re.compile(r"P\(fall\)\s*=\s*([0-9.]+)\s*->\s*(FALL|HAT DROPPED|normal)")


def parse_line(line, source="rfid"):
    """One text line from a board -> an event dict, or None if the line is not interesting."""
    line = line.strip()
    if not line:
        return None
    if line.startswith("@ZONE,"):
        parts = line.split(",")
        if len(parts) >= 4 and parts[1].strip().isdigit():
            return {"kind": "zone", "worker": int(parts[1]), "from": parts[2].strip(), "to": parts[3].strip()}
        return None
    if line.startswith("@CARD,"):
        parts = line.split(",")
        if len(parts) >= 3:
            return {"kind": "card", "uid": parts[1].strip(), "known": parts[2].strip() == "1"}
        return None
    if source == "helmet":
        m = TOPIC.search(line)
        if m:
            helmet, what, js = m.groups()
            try:
                data = json.loads(js)
            except json.JSONDecodeError:
                return {"kind": "alive", "helmet": helmet}
            return {"kind": what, "helmet": helmet, "data": data}
        m = PFALL.search(line)
        if m:
            return {"kind": "impact", "p": float(m.group(1)), "fall": m.group(2) == "FALL", "drop": m.group(2) == "HAT DROPPED"}
        return {"kind": "alive"}           # any other line (samples, messages) = the helmet is alive
    return None


class State:
    """Everything the screen shows. Updated by apply(event)."""

    def __init__(self):
        self.zone = {w: START_ZONE for w in WORKERS}
        self.alert = {w: "" for w in WORKERS}
        self.extra = {w: "" for w in WORKERS}        # gas / battery of the helmet
        self.last_helmet = None                      # time of the last helmet line
        self.log = []
        self.banner, self.banner_color, self.banner_until = "", "", 0.0   # big message at the top

    def flash(self, text, color, seconds=6):
        self.banner, self.banner_color, self.banner_until = text, color, time.time() + seconds

    def note(self, text):
        self.log.append(time.strftime("%H:%M:%S ") + text)
        self.log = self.log[-200:]

    def helmet_worker(self, helmet=None):
        if helmet in HELMET_WORKER:
            return HELMET_WORKER[helmet]
        return next(iter(HELMET_WORKER.values()), 1)

    def apply(self, ev):
        k = ev["kind"]
        if k == "zone":
            w = ev["worker"]
            WORKERS.setdefault(w, f"Worker {w}")
            self.zone.setdefault(w, START_ZONE); self.alert.setdefault(w, ""); self.extra.setdefault(w, "")
            if ev["from"] != ev["to"]:
                self.note(f"{WORKERS[w]}: {ev['from']} -> {ev['to']}")
                self.flash(f"{WORKERS[w]} entered {ev['to']} (from {ev['from']})", "#1565c0")
            self.zone[w] = ev["to"]
        elif k == "card":
            if not ev["known"]:
                self.note(f"UNKNOWN CARD {ev['uid']} refused")
                self.flash(f"ALERT: UNKNOWN CARD {ev['uid']} at the gate - access refused", "#d32f2f", 10)
        else:
            self.last_helmet = time.time()
            w = self.helmet_worker(ev.get("helmet"))
            if self.alert.get(w) == "NO SIGNAL":
                self.alert[w] = ""
                self.note(f"{WORKERS[w]}: helmet signal back")
            if k == "impact":
                res = "FALL" if ev["fall"] else ("HAT DROPPED" if ev.get("drop") else "normal")
                self.note(f"{WORKERS[w]}: impact, P(fall) = {ev['p']:.2f} -> {res}")
                if ev["fall"]:
                    self.alert[w] = "FALL? (waiting 10 s for cancel)"
                elif ev.get("drop"):
                    self.alert[w] = "HAT DROPPED? (waiting 10 s for cancel)"
            elif k == "alert":
                t = ev["data"].get("type", "ALERT")
                self.alert[w] = {"FALL": "FALL DETECTED", "SOS": "SOS", "GAS": "GAS DANGER",
                                 "HAT_DROPPED": "HAT DROPPED"}.get(t, t)
                self.note(f"{WORKERS[w]}: ALERT {self.alert[w]} in {self.zone.get(w, '?')}")
                self.flash(f"ALERT: {WORKERS[w]} {self.alert[w]} in {self.zone.get(w, '?')}", "#d32f2f", 15)
            elif k == "event":
                t = ev["data"].get("type", "")
                if t in ("CANCELLED", "ACKNOWLEDGED"):
                    self.alert[w] = ""
                    self.note(f"{WORKERS[w]}: alarm {t.lower()}")
                elif t == "LOW_BATTERY":
                    self.note(f"{WORKERS[w]}: low battery")
                elif t == "PRE_ALARM":
                    self.alert[w] = f"{ev['data'].get('cause', 'ALARM')}? (waiting for cancel)"
            elif k == "status":
                d = ev["data"]
                if d.get("online") is False:
                    self.alert[w] = "NO SIGNAL"
                else:
                    self.extra[w] = f"gas {d.get('gas', '?')}  battery {d.get('battery', '?')}%"
                    if d.get("state") == "ALARM" and not self.alert[w]:
                        self.alert[w] = "ALARM"

    def check_signal(self, helmet_connected):
        """Called every second: no helmet line for NO_SIGNAL_S -> NO SIGNAL."""
        if not helmet_connected or self.last_helmet is None:
            return
        w = self.helmet_worker()
        if time.time() - self.last_helmet > NO_SIGNAL_S and self.alert.get(w) != "NO SIGNAL":
            self.alert[w] = "NO SIGNAL"
            self.note(f"{WORKERS[w]}: NO SIGNAL from the helmet (broken, off or unplugged)")


# =====================================================
# SERIAL PORTS (each board read in its own thread)
# =====================================================
def reader(port, source, q):
    try:
        import serial
    except ImportError:
        q.put(("error", "pyserial is missing: python -m pip install pyserial"))
        return
    while True:
        try:
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = port, BAUD, 1
            ser.dtr = False                  # do NOT hold the ESP32 in reset / boot mode when the port opens
            ser.rts = False
            ser.open()
            with ser:
                q.put(("info", f"{source}: connected to {port}, waiting for data..."))
                n, last_info = 0, 0.0
                while True:
                    raw = ser.readline()
                    if raw:
                        line = raw.decode("utf-8", errors="ignore").strip()
                        n += 1
                        if time.time() - last_info > 1:      # show what arrives (at most once per second)
                            last_info = time.time()
                            q.put(("info", f"{source}: {port} OK, {n} lines. Last: {line[:45]}"))
                        ev = parse_line(line, source)
                        if ev:
                            q.put(("event", ev))
        except Exception as e:                       # unplugged, wrong port, port busy (Serial Monitor open?)
            msg = str(e)
            if "PermissionError" in msg or "Access" in msg or "Acc" in msg:
                why = "BUSY: close the Arduino Serial Monitor / other apps using it"
            elif "FileNotFoundError" in msg or "cannot find" in msg.lower() or "could not open port" in msg:
                why = "NOT FOUND: wrong COM number? run: python dashboard.py --list"
            else:
                why = msg[:80]
            q.put(("info", f"{source}: {port} {why} (retrying every 3 s)"))
            time.sleep(3)


def demo(q):
    """Fake events so the screen can be tested without any board."""
    script = [
        (1, "@ZONE,1,Entrance,Entrance", "rfid"), (1, "@ZONE,2,Entrance,Entrance", "rfid"),
        (2, "@CARD,D739D206,1", "rfid"), (0, "@ZONE,1,Entrance,Tunnel A", "rfid"),
        (2, '# tsyp14/helmet/helmet-01/status {"id":"helmet-01","online":true,"state":"NORMAL","gas":410,"battery":100}', "helmet"),
        (2, "@ZONE,2,Entrance,Tunnel A", "rfid"),
        (2, "# impact checked: P(fall) = 0.97  -> FALL", "helmet"),
        (1, '# tsyp14/helmet/helmet-01/event {"id":"helmet-01","type":"PRE_ALARM","cause":"FALL"}', "helmet"),
        (4, '# tsyp14/helmet/helmet-01/alert {"id":"helmet-01","type":"FALL","gas":410,"battery":100}', "helmet"),
        (4, '# tsyp14/helmet/helmet-01/event {"id":"helmet-01","type":"ACKNOWLEDGED","cause":"FALL"}', "helmet"),
        (2, "@CARD,1122AABB,0", "rfid"), (2, "@ZONE,2,Tunnel A,Entrance", "rfid"),
    ]
    while True:
        for wait, line, src in script:
            time.sleep(wait)
            ev = parse_line(line, src)
            if ev:
                q.put(("event", ev))
        time.sleep(3)


# =====================================================
# WINDOW (same look as the first version)
# =====================================================
def build_ui(root):
    root.title("SMART HELMET SAFETY SYSTEM")
    root.geometry("1250x720")
    root.configure(bg="white")
    tk.Label(root, text="SMART HELMET SAFETY SYSTEM", font=("Arial", 24, "bold"), fg="navy", bg="white").pack(pady=(10, 2))
    banner = tk.Label(root, text="", font=("Arial", 16, "bold"), fg="white", bg="white")
    banner.pack(fill="x", padx=10)
    main = tk.Frame(root, bg="white")
    main.pack(fill="both", expand=True)

    info = tk.Frame(main, width=360, bg="#F4F4F4", relief="ridge", bd=2)
    info.pack(side="left", fill="y", padx=10, pady=10)
    info.pack_propagate(False)
    tk.Label(info, text="WORKER STATUS", font=("Arial", 20, "bold"), bg="#F4F4F4").pack(pady=(15, 5))
    rows = tk.Frame(info, bg="#F4F4F4")
    rows.pack(fill="x", padx=10)
    conn = tk.Label(info, text="", font=("Arial", 10), fg="#555", bg="#F4F4F4", wraplength=330, justify="left")
    conn.pack(pady=(10, 0), padx=10, anchor="w")
    tk.Label(info, text="EVENTS", font=("Arial", 14, "bold"), bg="#F4F4F4").pack(pady=(10, 0))
    log = tk.Listbox(info, font=("Consolas", 10), height=14)
    log.pack(fill="both", expand=True, padx=10, pady=10)

    canvas = tk.Canvas(main, width=850, height=620, bg="white", highlightthickness=0)
    canvas.pack(side="right", padx=20)
    return rows, conn, log, canvas, banner


def draw_map(canvas):
    canvas.create_polygon(170, 100, 720, 100, 760, 480, 110, 480, fill="#98A1FF", outline="black", width=5)
    for (x1, y1, x2, y2, fill, name, tx, ty) in [
        (140, 180, 280, 320, "#17E6D3", "ENTRANCE", 210, 350),
        (340, 150, 520, 330, "#DDE4F0", "TUNNEL A", 430, 350),
        (560, 180, 700, 320, "#17E6D3", "STORAGE", 630, 350),
        (300, 380, 560, 520, "#FFD966", "WORKSHOP", 430, 550),
    ]:
        canvas.create_oval(x1, y1, x2, y2, fill=fill, outline="black", width=4)
        canvas.create_text(tx, ty, text=name, font=("Arial", 12, "bold"))


def draw_pin(canvas, x, y, worker_id, alert):
    color = "#FF3B7F" if not alert else ("#888888" if alert == "NO SIGNAL" else "#FF0000")
    canvas.create_line(x, y + 18, x, y + 55, width=3, fill="black", tags="pins")
    canvas.create_oval(x - 18, y - 18, x + 18, y + 18, fill=color, outline="black", width=3, tags="pins")
    canvas.create_oval(x - 6, y - 6, x + 6, y + 6, fill="white", outline="", tags="pins")
    canvas.create_oval(x - 30, y + 55, x + 30, y + 115, fill="white" if not alert else "#FFD0D0",
                       outline="red" if alert else "black", width=3, tags="pins")
    canvas.create_text(x, y + 85, text=str(worker_id), font=("Arial", 18, "bold"), tags="pins")
    canvas.create_text(x, y + 140, text=WORKERS.get(worker_id, f"Worker {worker_id}") + (f"\n{alert}" if alert else ""),
                       font=("Arial", 11, "bold"), fill="red" if alert else "black", tags="pins")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rfid", help="serial port of the RFID checkpoint, e.g. COM5")
    ap.add_argument("--supervisor", help="serial port of the supervisor ESP32 (receives the gate by ESP-NOW)")
    ap.add_argument("--helmet", help="serial port of the helmet, e.g. COM6")
    ap.add_argument("--demo", action="store_true", help="fake events, no hardware needed")
    ap.add_argument("--list", action="store_true", help="list the serial ports and quit")
    args = ap.parse_args()

    if args.list:
        from serial.tools import list_ports
        for p in list_ports.comports():
            print(p.device, "-", p.description)
        return
    if args.supervisor and not args.rfid:
        args.rfid = args.supervisor                  # same lines (@ZONE / @CARD), only the radio is in between
    if not (args.rfid or args.helmet or args.demo):
        ap.error("give --rfid COMx and/or --helmet COMy (or --demo). Use --list to see the ports.")

    q = queue.Queue()
    state = State()
    if args.demo:
        threading.Thread(target=demo, args=(q,), daemon=True).start()
    if args.rfid:
        threading.Thread(target=reader, args=(args.rfid, "rfid", q), daemon=True).start()
    if args.helmet:
        threading.Thread(target=reader, args=(args.helmet, "helmet", q), daemon=True).start()

    root = tk.Tk()
    rows, conn, log, canvas, banner = build_ui(root)
    draw_map(canvas)
    status = {"rfid": "", "helmet": ""}

    def refresh():
        for wdg in rows.winfo_children():
            wdg.destroy()
        for w in sorted(WORKERS):
            a = state.alert.get(w, "")
            tk.Label(rows, text=f"{WORKERS[w]} : {state.zone.get(w, '?')}", font=("Arial", 15, "bold"),
                     bg="#F4F4F4", anchor="w").pack(fill="x", pady=(6, 0))
            if a:
                tk.Label(rows, text=f"ALERT : {a}", font=("Arial", 13, "bold"), fg="red", bg="#F4F4F4", anchor="w").pack(fill="x")
            if state.extra.get(w):
                tk.Label(rows, text=state.extra[w], font=("Arial", 10), fg="#555", bg="#F4F4F4", anchor="w").pack(fill="x")
        canvas.delete("pins")
        by_zone = {}
        for w in sorted(WORKERS):
            by_zone.setdefault(state.zone.get(w, START_ZONE), []).append(w)
        for zone, ws in by_zone.items():
            x, y = positions.get(zone, (430, 90))
            cols = min(len(ws), 3)                           # several workers in one zone: grid of 3 per row
            for i, w in enumerate(ws):
                r, c = divmod(i, cols)
                draw_pin(canvas, x + (c - (cols - 1) / 2) * 75, y + r * 165, w, state.alert.get(w, ""))
            if zone not in positions:
                canvas.create_text(x, y - 35, text=f"(unknown zone: {zone})", fill="red", tags="pins")
        log.delete(0, tk.END)
        for line in reversed(state.log[-60:]):
            log.insert(tk.END, line)
        conn.config(text="\n".join(v for v in status.values() if v) or ("DEMO MODE" if args.demo else ""))
        root.configure(bg="#FFE5E5" if any(state.alert.values()) else "white")
        show_banner()

    def show_banner():
        if state.banner and time.time() < state.banner_until:
            banner.config(text=state.banner, bg=state.banner_color, fg="white")
        else:
            banner.config(text="", bg=root.cget("bg") if hasattr(root, "cget") else "white")

    def poll():
        changed = False
        while not q.empty():
            kind, payload = q.get()
            if kind == "event":
                state.apply(payload); changed = True
            else:
                src = "helmet" if payload.startswith("helmet") else "rfid"
                status[src] = payload; changed = True
                if kind == "error":
                    state.note(payload)
        before = dict(state.alert)
        state.check_signal(bool(args.helmet))
        if changed or state.alert != before:
            refresh()
        elif state.banner and time.time() >= state.banner_until:
            state.banner = ""
            show_banner()
        root.after(200, poll)

    refresh()
    poll()
    root.mainloop()


if __name__ == "__main__":
    main()
