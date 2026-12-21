"""
capture_mpu.py - record labelled MPU6050 data from the ESP32 (USB serial) into hat_data/.

Example (one take of a forward fall, 8 seconds):
  python capture_mpu.py --port COM3 --label fall --person p1 --desc forward --seconds 8

The file is saved as hat_data/fall_p1_forward_01.csv (the take number goes up by itself)
and train_hat.py picks it up automatically next time you run it.

Labels: normal | fall | impact | not_worn
Needs:  python -m pip install pyserial
"""
import argparse
import csv
import glob
import re
import os
import time

import numpy as np

from hat_core import FS, HAT_COLUMNS, serial_rows

ap = argparse.ArgumentParser()
ap.add_argument("--port", required=True, help="serial port of the ESP32, e.g. COM3")
ap.add_argument("--label", required=True, choices=["normal", "fall", "impact", "not_worn"])
ap.add_argument("--person", required=True, help="who wears the hat, e.g. p1 (needed to test on unseen people)")
ap.add_argument("--desc", required=True, help="short description without underscores, e.g. forward")
ap.add_argument("--seconds", type=float, default=15)
ap.add_argument("--baud", type=int, default=115200)
ap.add_argument("--out", default="hat_data")
args = ap.parse_args()

os.makedirs(args.out, exist_ok=True)
prefix = f"{args.label}_{args.person}_{args.desc}_"
# next free number = highest existing take + 1 (counting files would overwrite one after a deletion)
nums = [int(m.group(1)) for f in glob.glob(os.path.join(args.out, prefix + "*.csv"))
        if (m := re.match(re.escape(prefix) + r"(\d+)\.csv$", os.path.basename(f)))]
take = max(nums, default=0) + 1
path = os.path.join(args.out, f"{prefix}{take:02d}.csv")

for k in (3, 2, 1):
    print(f"Get ready... {k}")
    time.sleep(1)
print(f"RECORDING {args.seconds:.0f} s  ->  {path}")

rows = []
t0 = time.time()
for row in serial_rows(args.port, args.baud):
    if time.time() - t0 > args.seconds:
        break
    if row is not None:
        rows.append(row)

if not rows:
    raise SystemExit("No data received. Check the port, the baud rate and that the firmware prints "
                     "ax,ay,az,gx,gy,gz (one line per sample).")

with open(path, "w", newline="") as f:
    wr = csv.writer(f)
    wr.writerow(HAT_COLUMNS)
    wr.writerows(rows)

data = np.array(rows)
elapsed = time.time() - t0
rate = len(rows) / elapsed
peak = np.linalg.norm(data[:, :3], axis=1).max()
print(f"Saved {len(rows)} samples ({rate:.0f} per second), peak acceleration {peak:.2f} g")
if abs(rate - FS) > 0.1 * FS:
    print(f"WARNING: expected about {FS} samples per second. Tell the IoT teammate: the firmware "
          f"must send exactly {FS} lines per second, or the windows will not match the training data.")
if data[:, :3].max() > 7.5 or data[:, :3].min() < -7.5:
    print("WARNING: the accelerometer reached its +-8 g limit, the peak may be clipped.")
