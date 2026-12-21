"""
edgefall_prepare.py - convert EdgeFall (Fall_Dataset.csv) into 100 Hz accelerometer trials for the hat code.

  python edgefall_prepare.py --csv C:\\Users\\User\\Downloads\\EdgeFall\\Fall_Dataset.csv

Only the fast accelerometer (SensorID 0, SensorType 0, ~200 Hz, in g) is used: the other sensors record
~20 samples per second, too slow to see an impact. Each trial is ~15 s. The file has no person IDs.
Output: edgefall_trials.npz next to the CSV (all trials joined, with start offsets, labels and action names).
"""
import argparse
import os

import numpy as np
import pandas as pd

FS = 100

ap = argparse.ArgumentParser()
ap.add_argument("--csv", required=True)
args = ap.parse_args()

d = pd.read_csv(args.csv, low_memory=False)
for c in ["TimeStamp", "X", "Y", "Z"]:
    d[c] = pd.to_numeric(d[c], errors="coerce")
d = d.dropna(subset=["X", "Y", "Z", "SampleNo"])
d["trial"] = (d.SampleNo <= d.SampleNo.shift(1).fillna(1e9)).cumsum()        # SampleNo restarts at every trial
acc = d[(d.SensorID == 0) & (d.SensorType == 0)]

data, starts, labels, actions = [], [0], [], []
for _, g in acc.groupby("trial"):
    xyz = g[["X", "Y", "Z"]].to_numpy(float)
    dur = (g.TimeStamp.max() - g.TimeStamp.min()) / 1000.0
    t = np.linspace(0, dur, len(xyz))           # timestamps arrive in bursts: spread the samples evenly instead
    tu = np.arange(0, dur, 1.0 / FS)
    arr = np.column_stack([np.interp(tu, t, xyz[:, i]) for i in range(3)])
    data.append(arr.astype(np.float32))
    starts.append(starts[-1] + len(arr))
    labels.append("fall" if g.MovementType.iloc[0] == "Fall" else "normal")
    actions.append(g.Action.iloc[0])

out = os.path.join(os.path.dirname(os.path.abspath(args.csv)), "edgefall_trials.npz")
np.savez_compressed(out, data=np.concatenate(data), starts=np.array(starts), y=np.array(labels), action=np.array(actions))
print(f"{len(labels)} trials -> {out}")
print(pd.Series(labels).value_counts().to_dict(), "| median length", np.median(np.diff(starts)) / FS, "s")
