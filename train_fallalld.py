"""
train_fallalld.py - train (version 2) and honestly test the fall detector on the FallAllD neck windows.

  python train_fallalld.py --data fallalld_neck_windows_ext.npz

(build the file first with:  python fallalld_windows.py --root <FallAllD folder> --device neck --post 8)

What it does
  1. keeps the impacts that have a full 5 s of aftermath (the live hat always has it)
  2. turns each 6 s window into 13 numbers (hat_core.features_v2): the usual acceleration numbers,
     how much the head tilted, and whether the person keeps moving afterwards
  3. honest test = leave-one-person-out. The alert threshold is chosen ONLY from the training people
     (inner leave-one-person-out), aiming at ~1 % false alarms, then applied to the unseen person
  4. prints which kinds of fall are missed and which daily activities still cause false alarms
  5. fits the final model on everybody and saves hat_model_fallalld.joblib
     (hat_live.py can load it:  python hat_live.py --source phone_data --model hat_model_fallalld.joblib)
"""
import argparse
import os

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import LeaveOneGroupOut

from hat_core import EXT_WIN, FS, POST, features_v2, rule_is_fall

NAMES = {
    101: "Fall F walking trip", 102: "Fall F walking trip rec.", 103: "Fall F walking slip", 104: "Fall F walking slip rec.",
    105: "Fall F walking slip rot.", 106: "Fall F walking slip rot. rec.", 107: "Fall B walking slip", 108: "Fall B walking slip rec.",
    109: "Fall B walking slip rot.", 110: "Fall B walking slip rot. rec.", 111: "Fall F walking syncope", 112: "Fall B walking syncope",
    113: "Fall L walking syncope", 114: "Fall syncope table", 115: "Fall F try sit", 116: "Fall F try sit rec.", 117: "Fall B try sit",
    118: "Fall B try sit rec.", 119: "Fall L try sit", 120: "Fall L try sit rec.", 121: "Fall F jog trip", 122: "Fall F jog trip rec.",
    123: "Fall F jog slip", 124: "Fall F jog slip rev.", 125: "Fall F jog slip rot.", 126: "Fall F jog slip rot. rec.",
    127: "Fall L bed", 128: "Fall L bed rec.", 129: "Fall F chair syncope", 130: "Fall B chair syncope", 131: "Fall L chair syncope",
    132: "Fall F syncope", 133: "Fall B syncope", 134: "Fall L syncope", 135: "Fall syncope slide over a wall",
    1: "Start clap hands", 2: "Clap hands", 3: "Stop clap hands", 4: "Clap hands 1", 5: "Start wave hands", 6: "Wave hands",
    7: "Stop wave hands", 8: "Raising hand up", 9: "Moving hand down", 10: "Move hand up->down", 11: "Hand shaking",
    12: "Beating a table", 13: "Sitting down", 14: "Standing up", 15: "Fail to stand up", 16: "Lying down",
    17: "Turning while lying", 18: "Rising up", 19: "Start walking", 20: "Walking slowly", 21: "Stop walking",
    22: "Walking quickly", 23: "Stumbling", 24: "Jogging slowly", 25: "Jogging quickly", 26: "Jumping slightly",
    27: "Jumping strongly", 28: "Bending down", 29: "Start going upstairs", 30: "Going upstairs", 31: "Stop going upstairs",
    32: "Start going downstairs", 33: "Going downstairs", 34: "Stop going downstairs", 35: "Upstairs quickly",
    36: "Downstairs quickly", 37: "Start ascending lift", 38: "Stop ascending lift", 39: "Start descending lift",
    40: "Stop descending lift", 41: "Standing, moving bus", 42: "Sitting, moving bus", 43: "Start jogging", 44: "Stop jogging",
}
RECOVERED = {102, 104, 106, 108, 110, 116, 118, 120, 122, 124, 126, 128}   # "rec.": the person gets up again


def make_clf():
    return RandomForestClassifier(n_estimators=100, max_depth=8, min_samples_leaf=2,
                                  class_weight="balanced", random_state=0, n_jobs=-1)


def p_fall(clf, X):
    return clf.predict_proba(X)[:, list(clf.classes_).index("fall")]


def threshold_for(p_normal, target):
    """Smallest alert threshold that gives at most `target` false alarms on these normal examples."""
    k = max(int(np.floor(target * len(p_normal))) - 1, 0)
    return max(0.5, float(np.sort(p_normal)[::-1][k] + 1e-9))      # never more lenient than 0.5


def nested_decisions(F, y, subj, target):
    """Leave-one-person-out where the threshold is picked using only the training people."""
    dec = np.zeros(len(y), bool)
    for tr, te in LeaveOneGroupOut().split(F, y, subj):
        Ft, yt, gt = F[tr], y[tr], subj[tr]
        pt = np.zeros(len(tr))
        for itr, ite in LeaveOneGroupOut().split(Ft, yt, gt):
            pt[ite] = p_fall(make_clf().fit(Ft[itr], yt[itr]), Ft[ite])
        thr = threshold_for(pt[yt == "normal"], target)
        dec[te] = p_fall(make_clf().fit(Ft, yt), F[te]) >= thr
    return dec


def oof_probabilities(F, y, subj):
    p = np.zeros(len(y))
    for tr, te in LeaveOneGroupOut().split(F, y, subj):
        p[te] = p_fall(make_clf().fit(F[tr], y[tr]), F[te])
    return p


def line(title, y, dec, n_normal_rec=None, rec=None):
    f, n = y == "fall", y == "normal"
    s = (f"{title:36s} falls caught {dec[f].sum()}/{f.sum()} ({100 * dec[f].mean():.1f}%)   "
         f"false alarms {dec[n].sum()}/{n.sum()} normal impacts ({100 * dec[n].mean():.2f}%)")
    if rec is not None:
        s += f"   [{len(set(rec[n & dec]))} of {n_normal_rec} daily-activity recordings had a false alarm]"
    print(s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="fallalld_neck_windows_ext.npz (built with --post 8)")
    ap.add_argument("--out", default="hat_model_fallalld.joblib")
    ap.add_argument("--fa", type=float, default=0.01, help="target share of false alarms (default 0.01 = 1 %%)")
    args = ap.parse_args()

    d = np.load(args.data)
    if "X_ext" not in d.files:
        raise SystemExit("This file has no aftermath data. Build it with: python fallalld_windows.py --root <folder> "
                         "--device neck --post 8   and use the *_ext.npz file.")
    keep = d["valid_post"] >= POST                              # full 5 s of aftermath
    E, y, subj, act, rec = d["X_ext"][keep], d["y"][keep].astype(str), d["subject"][keep], d["activity"][keep], d["rec"][keep]
    csv = args.data.replace(".npz", "_recordings.csv")
    n_normal_rec = int((pd.read_csv(csv).label == "normal").sum()) if os.path.exists(csv) else len(set(rec[y == "normal"]))
    F = np.array([features_v2(e[:EXT_WIN]) for e in E])
    print(f"{len(y)} impacts with a full {POST // FS} s aftermath: "
          f"{ {k: int(v) for k, v in pd.Series(y).value_counts().items()} }   "
          f"people: {len(set(subj))}   features: {F.shape[1]}")

    f_, n_ = y == "fall", y == "normal"
    rule = np.array([rule_is_fall(e[:EXT_WIN]) for e in E])
    print("\n=== Test on people the model has never seen (leave-one-person-out) ===")
    line("simple rule (no AI)", y, rule, n_normal_rec, rec)
    p = oof_probabilities(F, y, subj)
    line("Random Forest, plain threshold 0.5", y, p >= 0.5, n_normal_rec, rec)
    dec = nested_decisions(F, y, subj, args.fa)
    line(f"Random Forest, tuned to ~{args.fa * 100:g}% false alarms", y, dec, n_normal_rec, rec)
    rc = np.isin(act, list(RECOVERED))
    if (f_ & rc).any() and (f_ & ~rc).any():
        print(f"   falls caught when the person does NOT get up again: {100 * dec[f_ & ~rc].mean():.1f}%   "
              f"(falls where the person gets up: {100 * dec[f_ & rc].mean():.1f}%)")

    df = pd.DataFrame({"a": act, "y": y, "dec": dec})
    df["name"] = df["a"].map(NAMES)
    miss = df[(df.y == "fall") & ~df.dec].groupby(["a", "name"]).size().sort_values(ascending=False)
    tot = df[df.y == "fall"].groupby("a").size()
    print("\nMISSED falls (worst first):")
    for (a, nme), c in miss.head(8).items():
        print(f"  {a:3d} {nme:34s} {c} of {tot[a]}")
    fa = df[(df.y == "normal") & df.dec].groupby(["a", "name"]).size().sort_values(ascending=False)
    tn = df[df.y == "normal"].groupby("a").size()
    print("\nFALSE ALARMS by daily activity (worst first):")
    for (a, nme), c in fa.head(8).items():
        print(f"  {a:3d} {nme:34s} {c} of {tn[a]} impacts")

    thr = threshold_for(p[n_], args.fa)
    clf = make_clf().fit(F, y)
    joblib.dump({"clf": clf, "use_gyro": False, "version": 2, "threshold": thr, "post": POST}, args.out)
    print(f"\nSaved {args.out}   (alert threshold {thr:.2f}, waits {POST // FS} s after each impact)")


if __name__ == "__main__":
    main()
