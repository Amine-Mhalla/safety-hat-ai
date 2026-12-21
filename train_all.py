"""
train_all.py - train ONE model on every dataset we have, test it honestly, save hat_model.joblib.

  python train_all.py --fallalld data/fallalld_neck_windows_ext.npz --edgefall data/edgefall_trials.npz

Uses (whatever exists):
  FallAllD  neck sensor, 14 people        (build with fallalld_windows.py --post 8)
  EdgeFall  neck sensor, 174 trials       (build with edgefall_prepare.py), no person IDs -> 5 random trial groups
  phone_data/  phyphox recordings          -> "normal" (except names in PHONE_FALLS of train_hat.py)
  hat_data/    MPU6050 recordings          -> label/person from the file name (capture_mpu.py)

Honest test: every group (a FallAllD person, an EdgeFall fifth, a hat person) is predicted by a model that
never saw it; the alert threshold is chosen only from the training groups (aim: ~1 % false alarms).
Results are printed per dataset. Then the final model is trained on everything and saved as hat_model.joblib
(hat_live.py uses it automatically).
"""
import argparse
import os

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import LeaveOneGroupOut

from hat_core import EXT_WIN, FS, MODEL_FILE, POST, decide, features_v2, windows_from_array

MAX_NORMAL_PER_RECORDING = 5


def make_clf():
    return RandomForestClassifier(n_estimators=100, max_depth=8, min_samples_leaf=2,
                                  class_weight="balanced", random_state=0, n_jobs=-1)


def peak(w):
    return np.linalg.norm(w[:200, :3], axis=1).max()


def load_fallalld(path):
    d = np.load(path)
    keep = d["valid_post"] >= POST
    F = [features_v2(e[:EXT_WIN, :3]) for e in d["X_ext"][keep]]
    return F, list(d["y"][keep].astype(str)), [f"fa{s:02d}" for s in d["subject"][keep]]


def load_edgefall(path):
    e = np.load(path)
    D, st, ty = e["data"], e["starts"], e["y"].astype(str)
    rng = np.random.default_rng(0)
    fold = rng.permutation(len(ty)) % 5
    F, y, g = [], [], []
    for i in range(len(ty)):
        ws = sorted(windows_from_array(D[st[i]:st[i + 1]]), key=peak, reverse=True)
        ws = ws[:1] if ty[i] == "fall" else ws[:MAX_NORMAL_PER_RECORDING]
        for w in ws:
            F.append(features_v2(w)); y.append(ty[i]); g.append(f"ef{fold[i]}")
    return F, y, g


def load_own():
    if not (os.path.isdir("hat_data") or os.path.isdir("phone_data")):
        return [], [], []
    import train_hat                                   # same file-name labels as train_hat.py
    X, y, g, _, _ = train_hat.build()
    return list(X), list(y), [f"own_{p}" for p in g]


def fallp(P, classes):
    return P[:, classes.index("fall")]


def oof(F, y, g, idx_groups, classes):
    P = np.zeros((len(y), len(classes)))
    for tr, te in LeaveOneGroupOut().split(F, y, idx_groups):
        m = make_clf().fit(F[tr], y[tr])
        P[np.ix_(te, [classes.index(c) for c in m.classes_])] = m.predict_proba(F[te])
    return P


def threshold_for(p_normal, target):
    k = max(int(np.floor(target * len(p_normal))) - 1, 0)
    return max(0.5, float(np.sort(p_normal)[::-1][k] + 1e-9))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fallalld", default="data/fallalld_neck_windows_ext.npz")
    ap.add_argument("--edgefall", default="data/edgefall_trials.npz")
    ap.add_argument("--fa", type=float, default=0.01)
    ap.add_argument("--out", default=MODEL_FILE)
    ap.add_argument("--own-weight", type=float, default=5.0,
                    help="weight of our own helmet recordings (hat_data/) vs the public datasets (default 5)")
    ap.add_argument("--threshold", type=float, default=None,
                    help="fixed alert threshold; default: tuned for --fa false alarms. 0.72 was chosen on "
                         "10 Dec 2026 with leave-one-take-out on the mattress recordings (14/15 falls, 1/11 normal)")
    args = ap.parse_args()

    parts = []
    if os.path.exists(args.fallalld): parts.append(("FallAllD", *load_fallalld(args.fallalld)))
    if os.path.exists(args.edgefall): parts.append(("EdgeFall", *load_edgefall(args.edgefall)))
    own = load_own()
    if own[0]: parts.append(("own recordings", *own))
    if not parts:
        raise SystemExit("No data found. See README.md (section 'Rebuild the data').")

    F = np.array([f for p in parts for f in p[1]], float)
    y = np.array([v for p in parts for v in p[2]], str)
    g = np.array([v for p in parts for v in p[3]], str)
    src = np.array([p[0] for p in parts for _ in p[2]])
    classes = sorted(set(map(str, y)))
    if "fall" not in classes or len(set(g)) < 2:
        raise SystemExit("Not enough data to train: need falls and at least 2 groups. Rebuild the public datasets "
                         "into data/ (README section 5) or record hat_data/ with 2 people.")
    for name in dict.fromkeys(src):
        m = src == name
        counts = {str(k): int(v) for k, v in pd.Series(y[m]).value_counts().items()}
        print(f"{name:15s} {m.sum():5d} impacts  {counts}  groups: {len(set(g[m]))}")

    # nested: threshold from the training groups only
    dec = np.empty(len(y), dtype=object)
    for tr, te in LeaveOneGroupOut().split(F, y, g):
        Pin = oof(F[tr], y[tr], g[tr], g[tr], classes)
        thr = threshold_for(fallp(Pin, classes)[y[tr] == "normal"], args.fa)
        m = make_clf().fit(F[tr], y[tr])
        P = np.zeros((len(te), len(classes)))
        P[:, [classes.index(c) for c in m.classes_]] = m.predict_proba(F[te])
        dec[te] = [decide(p, classes, thr) for p in P]
    dec = dec.astype(str)

    print(f"\n=== Test on groups the model never saw (threshold tuned for ~{args.fa * 100:g}% false alarms) ===")
    for name in dict.fromkeys(src):
        m = src == name
        f, n = m & (y == "fall"), m & (y == "normal")
        caught = f"{100 * (dec[f] == 'fall').mean():5.1f}%" if f.any() else "  (no falls)"
        line = f"{name:15s} falls caught {caught}   false alarms {100 * (dec[n] == 'fall').mean():5.2f}%"
        for c in ("impact", "not_worn"):
            k = m & (y == c)
            if k.any():
                line += f"   {c} recognised {100 * (dec[k] == c).mean():.0f}% (called fall {100 * (dec[k] == 'fall').mean():.0f}%)"
        print(line)

    if args.threshold is not None:
        thr = args.threshold
    else:
        P = oof(F, y, g, g, classes)
        thr = threshold_for(fallp(P, classes)[y == "normal"], args.fa)
    own_hat = np.array([gg.startswith("own_") and not gg.startswith("own_phone") for gg in g])
    w = np.where(own_hat, args.own_weight, 1.0)          # our helmet on the real head counts more
    clf = make_clf().fit(F, y, sample_weight=w)
    joblib.dump({"clf": clf, "use_gyro": False, "version": 2, "threshold": thr, "post": POST,
                 "trained_on": list(dict.fromkeys(src))}, args.out)
    print(f"\nSaved {args.out}  (classes {classes}, alert threshold {thr:.2f}, waits {POST // FS} s after each impact)")


if __name__ == "__main__":
    main()
