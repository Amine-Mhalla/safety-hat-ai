"""
hat_live.py - run the fall detector on recorded data OR on the live MPU6050.

  python hat_live.py --source phone_data              replay every phone CSV in the folder
  python hat_live.py --source phone_data\\Tablefall.csv  replay a single file
  python hat_live.py --source COM3                    LIVE from the ESP32 + MPU6050 (Ctrl+C to stop)
  add  --model hat_model_fallalld.joblib              to use a specific trained model

It uses hat_model.joblib if you have trained one, otherwise the simple rule from hat_core.py.
Version 2 models wait 5 s after every impact to see whether the person keeps moving, so an alert
comes about 5 s after the fall. The phone replay goes through exactly the same code as the live
stream, so what you test on your phone files today is what will run on the MPU6050 later.
"""
import argparse
import glob
import os
import re
import time

from hat_core import (FS, MODEL_FILE, TRIGGER_G, classify, load_any, load_model, make_detector,
                      serial_rows, window_stats)


def report(t, label, w):
    s = window_stats(w)
    flag = {"fall": "  <<< FALL ALERT", "not_worn": "  <<< HAT DROPPED"}.get(label, "")
    print(f"  impact at t={t:7.2f} s  -> {label:9s} peak={s['peak_g']:.2f} g  lowest-before={s['dip_g']:.2f} g  "
          f"still-at-end(std)={s['still_std']:.3f}{flag}")


def replay_file(path, bundle, trigger):
    arr = load_any(path)
    det = make_detector(bundle, trigger)
    print(f"{os.path.basename(path)}  ({len(arr) / FS:.1f} s, {arr.shape[1]} channels)")
    found = 0
    for row in arr:
        w = det.push(row)
        if w is not None:
            found += 1
            report((det.n - det.post) / FS, classify(w, bundle), w)
    if not found:
        print(f"  no impact above {trigger} g (with its full aftermath) -> nothing to classify")


def live(port, bundle, trigger):
    print(f"Listening on {port} ... (Ctrl+C to stop)")
    det = make_detector(bundle, trigger)
    start, got_any = time.time(), False
    try:
        for row in serial_rows(port):
            if row is None:
                if not got_any and time.time() - start > 5:
                    print("  no valid samples yet: check the port, the baud rate (115200) and that the "
                          "firmware prints ax,ay,az,gx,gy,gz")
                    start = time.time()
                continue
            got_any = True
            w = det.push(row)
            if w is not None:
                report((det.n - det.post) / FS, classify(w, bundle), w)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="folder or CSV file (replay) or a serial port like COM3 (live)")
    ap.add_argument("--model", default=MODEL_FILE)
    ap.add_argument("--trigger", type=float, default=TRIGGER_G, help="impact threshold in g (default %(default)s)")
    args = ap.parse_args()

    bundle = load_model(args.model)
    if bundle is None:
        print("Decision method: simple rule (no model trained yet)")
    else:
        v = bundle.get("version", 1)
        extra = (f", alert threshold {bundle.get('threshold', 0.5):.2f}, waits {bundle.get('post', 0) / FS:.0f} s "
                 f"after each impact") if v >= 2 else ""
        print(f"Decision method: trained model (version {v}{extra})")

    is_port = bool(re.match(r"^(COM\d+|/dev/)", args.source, re.IGNORECASE))   # COM8 is not a file (Windows says it is)
    if is_port:
        live(args.source, bundle, args.trigger)
    elif os.path.isdir(args.source):
        for p in sorted(glob.glob(os.path.join(args.source, "*.csv"))):
            replay_file(p, bundle, args.trigger)
    elif os.path.isfile(args.source):
        replay_file(args.source, bundle, args.trigger)
    else:
        live(args.source, bundle, args.trigger)
