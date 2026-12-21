"""
fallalld_windows.py - turn the raw FallAllD .dat files into impact windows for the hat model.

What it does for every recording of one body device (default: the NECK, the closest to a head):
  1. reads the accelerometer (and gyroscope) .dat files and converts raw counts to g / deg per s
  2. resamples from 238 Hz to 100 Hz (the rate of the MPU6050 on the hat)
  3. runs the SAME trigger as the live hat code (StreamDetector: total acceleration > 2 g, then 1 s of aftermath)
  4. labels each window from the ActivityID:  101-135 = fall,  1-44 = normal (daily activity)
  5. saves everything in one compact file + a per-recording CSV

Usage (from the folder that contains hat_core.py):
  python fallalld_windows.py --root C:\\Users\\User\\Downloads\\FallAllD --device neck
"""
import argparse
import os
import re
import sys
import time

import numpy as np
import pandas as pd

from hat_core import FS, TRIGGER_G, StreamDetector

SRC_FS = 238.0             # FallAllD sampling rate of accelerometer and gyroscope (Hz)
ACC_G_PER_LSB = 0.000244   # LSM9DS1, range +-8 g  -> 0.244 mg per count
GYR_DPS_PER_LSB = 0.070    # LSM9DS1, range +-2000 dps -> 70 mdps per count
DEVICES = {"neck": 1, "wrist": 2, "waist": 3}
MAX_NORMAL_PER_FILE = 5    # keep the 5 strongest impacts of a daily-activity recording (the hardest negatives)
NAME = re.compile(r"^S(\d+)_D(\d)_A(\d+)_T(\d+)_A\.dat$")


def label_of(activity):
    if 101 <= activity <= 135:
        return "fall"
    if 1 <= activity <= 44:
        return "normal"
    return None


def read_dat(path):
    return pd.read_csv(path, header=None).to_numpy(float)


def to_100hz(x):
    """x: (n, c) sampled at 238 Hz -> (m, c) at 100 Hz. A light 3-point average first (like the sensor's own filter)."""
    xp = np.pad(x, ((1, 1), (0, 0)), mode="edge")
    xs = (xp[:-2] + xp[1:-1] + xp[2:]) / 3.0
    t = np.arange(len(x)) / SRC_FS
    tu = np.arange(0, t[-1], 1.0 / FS)
    return np.column_stack([np.interp(tu, t, xs[:, i]) for i in range(x.shape[1])])


def impact_windows(arr):
    """All 2 s windows the live trigger would produce on this recording: list of (window (200, 6), trigger index)."""
    det = StreamDetector(trigger_g=TRIGGER_G)
    out = []
    for r in arr:
        w = det.push(r)
        if w is not None:
            out.append((w, det.n - 101))          # index of the trigger sample inside arr
    return out


def extend(arr, trig, post):
    """1 s before the trigger (+ the trigger itself) and `post` samples after it: array (100 + post, 6).
    The first 200 samples are identical to the normal 2 s window. Returns (segment, how many 'after' samples are real)."""
    lo, hi = trig - 99, trig + 1 + post
    seg = arr[max(lo, 0): min(hi, len(arr))]
    seg = np.pad(seg, ((max(0, -lo), max(0, hi - len(arr))), (0, 0)), mode="edge")
    return seg, int(max(0, min(post, len(arr) - 1 - trig)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="folder that contains the FallAllD subfolder with the .dat files")
    ap.add_argument("--device", default="neck", choices=list(DEVICES))
    ap.add_argument("--limit", type=int, default=0, help="only the first N recordings (quick test)")
    ap.add_argument("--out", default=None, help="output .npz (default fallalld_<device>_windows.npz next to --root)")
    ap.add_argument("--post", type=float, default=0,
                    help="also save this many seconds AFTER each impact (e.g. 8) to check 'no movement afterwards'")
    args = ap.parse_args()

    data_dir = os.path.join(args.root, "FallAllD")
    if not os.path.isdir(data_dir):
        sys.exit(f"Folder not found: {data_dir}  (--root must contain the FallAllD subfolder with the .dat files)")
    suffix = "_ext" if args.post else ""
    out = args.out or os.path.join(args.root, f"fallalld_{args.device}_windows{suffix}.npz")

    dev = DEVICES[args.device]
    recs = []
    for f in sorted(os.listdir(data_dir)):
        m = NAME.match(f)
        if m and int(m.group(2)) == dev:
            recs.append((f, int(m.group(1)), int(m.group(3)), int(m.group(4))))
    if args.limit:
        recs = recs[: args.limit]
    print(f"{len(recs)} recordings for device '{args.device}'", flush=True)

    X, y, subj, act, rec_id = [], [], [], [], []
    Xext, valid = [], []
    rows = []
    skipped = 0
    t0 = time.time()
    for k, (f, s, a, trial) in enumerate(recs):
        lab = label_of(a)
        if lab is None:
            skipped += 1
            continue
        try:
            acc = read_dat(os.path.join(data_dir, f)) * ACC_G_PER_LSB
            gyr = read_dat(os.path.join(data_dir, f[:-6] + "_G.dat")) * GYR_DPS_PER_LSB
        except Exception as e:                                   # missing / broken file
            print(f"  skip {f}: {e}")
            skipped += 1
            continue
        n = min(len(acc), len(gyr))
        arr = to_100hz(np.hstack([acc[:n], gyr[:n]]))            # columns: ax ay az gx gy gz  (g, deg/s)
        peak = float(np.linalg.norm(arr[:, :3], axis=1).max())
        wins = impact_windows(arr)
        peaks = [float(np.linalg.norm(w[:, :3], axis=1).max()) for w, _ in wins]
        order = np.argsort(peaks)[::-1]
        keep = order[:1] if lab == "fall" else order[:MAX_NORMAL_PER_FILE]
        for j in keep:
            X.append(wins[j][0].astype(np.float32))
            if args.post:
                seg, vp = extend(arr, wins[j][1], int(args.post * FS))
                Xext.append(seg.astype(np.float32))
                valid.append(vp)
            y.append(lab)
            subj.append(s)
            act.append(a)
            rec_id.append(k)
        rows.append({"file": f, "subject": s, "activity": a, "trial": trial, "label": lab,
                     "peak_g": round(peak, 3), "n_trigger_windows": len(wins), "kept": len(keep)})
        if (k + 1) % 200 == 0:
            print(f"  {k + 1}/{len(recs)}  ({time.time() - t0:.0f} s)", flush=True)

    X = np.array(X, dtype=np.float32)
    extra = {"X_ext": np.array(Xext, dtype=np.float32), "valid_post": np.array(valid)} if args.post else {}
    np.savez_compressed(out, X=X, y=np.array(y, dtype=str), subject=np.array(subj), activity=np.array(act),
                        rec=np.array(rec_id), device=args.device, **extra)
    csv = out.replace(".npz", "_recordings.csv")
    pd.DataFrame(rows).to_csv(csv, index=False)

    df = pd.DataFrame(rows)
    print(f"\nSaved {len(X)} windows -> {out}   ({time.time() - t0:.0f} s, skipped {skipped})")
    if len(df):
        print("recordings per label:", df["label"].value_counts().to_dict())
        print("windows per label   :", pd.Series(y).value_counts().to_dict())
        falls = df[df["label"] == "fall"]
        if len(falls):
            miss = (falls["n_trigger_windows"] == 0).sum()
            print(f"falls that never passed the {TRIGGER_G} g trigger: {miss} of {len(falls)}")
        print("subjects:", sorted(df["subject"].unique().tolist()))
        wp = np.linalg.norm(X[:, :, :3], axis=2).max(axis=1)
        print(f"window peak (g): min={wp.min():.2f}  median={np.median(wp):.2f}  max={wp.max():.2f}")


if __name__ == "__main__":
    main()
