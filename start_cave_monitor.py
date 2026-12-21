"""
start_cave_monitor.py - one-click start of the cave supervisor app (used by the Desktop shortcut).

Finds the supervisor ESP32 by itself (no COM number to type), then opens cave_monitor.py on it.
It works whichever USB-C connector of the ESP32-S3 the cable is in:
  - "USB" connector: Windows shows it as an Espressif device whose serial number is the board's MAC
  - "COM" connector: Windows shows a USB-serial chip (CH343 / CH340 / CP210x); if there are several such
    ports, each one is listened to for a few seconds and the one that talks like a supervisor or a gate
    (@ZONE / @CARD / "SUPERVISOR" lines) wins; a port printing 100 sensor lines per second is the helmet.
- Supervisor found          -> python cave_monitor.py --gate COMx --no-mqtt
- Supervisor not plugged in -> a window asks: Retry / Demo mode / Quit
"""
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SUPERVISOR_MAC = "7C:4F:AD:B6:20:64"     # supervisor ESP32-S3 (its USB serial number on the "USB" connector)
HELMET_MAC = "7C:4F:AD:B7:71:40"         # never pick the helmet by mistake
ESPRESSIF_VID = 0x303A                   # ESP32-S3 native USB ("USB" connector)
BRIDGE_VIDS = {0x1A86, 0x10C4, 0x0403}   # WCH CH34x, Silicon Labs CP210x, FTDI ("COM" connector)
CSV_LINE = re.compile(r"^-?\d+\.\d+,-?\d+\.\d+,-?\d+\.\d+")


def listen(port, seconds=3.0):
    """Read a port for a few seconds without resetting the board. Returns (supervisor_score, helmet_score)."""
    import serial
    sup = hel = 0
    try:
        ser = serial.Serial()
        ser.port, ser.baudrate, ser.timeout = port, 115200, 0.2
        ser.dtr = False
        ser.rts = False
        ser.open()
    except Exception:
        return -1, 0                                           # busy or gone
    end = time.time() + seconds
    try:
        while time.time() < end:
            line = ser.readline().decode("utf-8", "ignore").strip()
            if not line:
                continue
            if line.startswith(("@ZONE", "@CARD")) or "SUPERVISOR" in line or "gate '" in line:
                sup += 5
            elif CSV_LINE.match(line):
                hel += 1
    finally:
        ser.close()
    return sup, hel


def find_supervisor():
    try:
        from serial.tools import list_ports
    except ImportError:
        return None, "pyserial is missing: run  pip install pyserial"
    ports = list(list_ports.comports())
    for p in ports:                                            # 1) exact board, by MAC ("USB" connector)
        if (p.serial_number or "").upper() == SUPERVISOR_MAC:
            return p.device, None
    native = [p for p in ports if p.vid == ESPRESSIF_VID and (p.serial_number or "").upper() != HELMET_MAC]
    bridges = [p for p in ports if p.vid in BRIDGE_VIDS]
    candidates = native + bridges                              # 2) any ESP32 port, either connector
    if len(candidates) == 1:
        return candidates[0].device, None
    if candidates:                                             # 3) several: listen to each one
        print("Several ESP32 ports, listening to each for 3 s:", ", ".join(p.device for p in candidates))
        best, best_score = None, None
        for p in candidates:
            sup, hel = listen(p.device)
            print(f"  {p.device}: supervisor/gate lines {sup // 5}, helmet sensor lines {hel}")
            if sup < 0:
                continue
            score = sup - (50 if hel > 50 else 0)              # a port flooding sensor lines is the helmet
            if best_score is None or score > best_score:
                best, best_score = p.device, score
        if best:
            return best, None
    found = ", ".join(f"{p.device} ({p.description})" for p in ports) or "no port at all"
    return None, f"Supervisor ESP32 not found.\nPorts seen: {found}"


def run(args):
    return subprocess.call([sys.executable, os.path.join(HERE, "cave_monitor.py")] + args, cwd=HERE)


def ask(msg):
    """True = retry, False = demo, None = quit."""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        ans = messagebox.askyesnocancel(
            "Cave Monitor",
            msg + "\n\nPlug the supervisor ESP32 into this PC (either USB-C connector).\n\n"
                  "Yes = try again      No = start DEMO mode      Cancel = quit")
        root.destroy()
        return ans
    except Exception:
        a = input(msg + "\n[R]etry, [D]emo, [Q]uit? ").strip().lower()
        return True if a.startswith("r") else (False if a.startswith("d") else None)


def main():
    if "--demo" in sys.argv:
        sys.exit(run(["--demo", "--no-mqtt"]))
    while True:
        port, err = find_supervisor()
        if port:
            print(f"Supervisor ESP32 on {port} -> starting the app")
            sys.exit(run(["--gate", port, "--no-mqtt"]))
        print(err)
        choice = ask(err)
        if choice is None:
            return
        if choice is False:
            sys.exit(run(["--demo", "--no-mqtt"]))


if __name__ == "__main__":
    main()
