"""
train_hat.py - quick check: train (version 2) ONLY on your own CSVs in phone_data/ and hat_data/.

You can run it today (it will tell you what is missing) and run it again every time
you add recordings: nothing else has to change.

Labels come from the file name:
  fall_p1_forward_01.csv     -> class "fall",     person "p1"
  normal_p2_walk_03.csv      -> class "normal",   person "p2"
  impact_p1_knock_02.csv     -> class "impact"
  not_worn_p1_dropped_01.csv -> class "not_worn"
  your phone files (Walking.csv, Tablefall.csv ...) -> "normal", except the ones listed in PHONE_FALLS.

IMPORTANT when recording falls: stay down for at least 6 seconds after the fall (the model looks at the
5 seconds after the impact). Record 12-15 s per take.

Usage:  python train_hat.py
"""
import glob
import os
from collections import Counter

import joblib
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.model_selection import LeaveOneGroupOut, StratifiedKFold

from hat_core import MODEL_FILE, POST, decide, features_v2, load_any, windows_from_array

FOLDERS = ["phone_data", "hat_data"]
PHONE_FALLS = {"tablefall"}          # phone recordings (lower case, no .csv) that are real falls/drops
OWN_MODEL = "hat_model_own.joblib"    # train_all.py writes the main model, hat_model.joblib
USE_GYRO = False                     # tests showed the gyroscope adds almost nothing; keep False (phone files have none)
MIN_PER_CLASS = 8                    # below this the model would only memorise, so we refuse to train
FA_TARGET = 0.01                     # aim for about 1 % false alarms among the impacts of normal activity
MIN_NORMAL_FOR_THRESHOLD = 100       # fewer normal impacts than this: a 1 % target means nothing, use 0.5
CLASSES = ("not_worn", "normal", "impact", "fall")


def label_and_person(path):
    name = os.path.splitext(os.path.basename(path))[0].lower()
    for cls in CLASSES:
        if name.startswith(cls + "_"):
            rest = name[len(cls) + 1:].split("_")
            return cls, (rest[0] or "p0")
    return ("fall" if name in PHONE_FALLS else "normal"), "phone"


def build():
    X, y, groups, skipped, no_impact = [], [], [], [], []
    for folder in FOLDERS:
        for path in sorted(glob.glob(os.path.join(folder, "*.csv"))):
            label, person = label_and_person(path)
            arr = load_any(path)
            if USE_GYRO and arr.shape[1] < 6:
                skipped.append(os.path.basename(path))       # phone files have no gyroscope
                continue
            wins = windows_from_array(arr)                    # 1 s before + 5 s after every impact
            if label != "normal":
                if not wins:
                    no_impact.append(os.path.basename(path))  # no impact with a full 5 s aftermath in this file
                    continue
                # one deliberate event per recording: keep the strongest one
                wins = [max(wins, key=lambda w: np.linalg.norm(w[:200, :3], axis=1).max())]
            for w in wins:
                X.append(features_v2(w, USE_GYRO))
                y.append(label)
                groups.append(person)
    return np.array(X), np.array(y, dtype=str), np.array(groups, dtype=str), skipped, no_impact


def make_clf():
    return RandomForestClassifier(n_estimators=100, max_depth=8, min_samples_leaf=2,
                                  class_weight="balanced", random_state=0)


def oof_proba(X, y, groups, splitter, classes):
    """Probabilities for every example, each predicted by a model that never saw that person."""
    P = np.zeros((len(y), len(classes)))
    for tr, te in splitter:
        clf = make_clf().fit(X[tr], y[tr])
        P[np.ix_(te, [classes.index(c) for c in clf.classes_])] = clf.predict_proba(X[te])
    return P


if __name__ == "__main__":
    X, y, groups, skipped, no_impact = build()
    if skipped:
        print(f"Skipped {len(skipped)} files without gyroscope (USE_GYRO = True).")
    if no_impact:
        print(f"Warning: no impact above 2 g with 5 s of data after it in: {', '.join(no_impact)}  "
              f"(a fall that does not reach 2 g, or the file ends right after it)")
    counts = Counter(str(c) for c in y)
    print("Examples per class:", dict(counts) if counts else "none")
    print("People (groups):  ", sorted(set(map(str, groups))) if len(groups) else "none")

    missing = [c for c in ("normal", "fall") if counts.get(c, 0) < MIN_PER_CLASS]
    if missing:
        print(f"\nNot enough data yet. Need at least {MIN_PER_CLASS} examples of: "
              f"{', '.join(missing)}  (you have "
              f"{', '.join(f'{c}={counts.get(c, 0)}' for c in missing)}).")
        print("Record more with capture_mpu.py (or add files to hat_data/), then run this again.")
        raise SystemExit(0)

    classes = sorted(set(map(str, y)))
    people = sorted(set(map(str, groups)))
    if len(people) >= 2:
        splitter = list(LeaveOneGroupOut().split(X, y, groups))
        how = f"leave-one-person-out ({len(people)} people): tested on people not seen in training"
    else:
        n_splits = max(2, min(3, min(counts.values())))
        splitter = list(StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=0).split(X, y))
        how = "only ONE person -> optimistic estimate (windows of the same person look alike)"

    P = oof_proba(X, y, groups, splitter, classes)
    pf = P[:, classes.index("fall")]
    n_normal = int((y == "normal").sum())
    if n_normal >= MIN_NORMAL_FOR_THRESHOLD:
        thr = max(0.5, float(np.sort(pf[y == "normal"])[::-1][int(np.floor(FA_TARGET * n_normal)) - 1] + 1e-9))
        print(f"\nAlert threshold chosen for about {FA_TARGET * 100:g} % false alarms: {thr:.2f}")
    else:
        thr = 0.5
        print(f"\nOnly {n_normal} normal impacts so far (need {MIN_NORMAL_FOR_THRESHOLD}+ to tune the threshold): using 0.5")
    pred = np.array([decide(p, classes, thr) for p in P])

    print(f"Evaluation: {how}")
    print(classification_report(y, pred, zero_division=0))
    print("Confusion matrix (rows = truth, columns = prediction), order:", classes)
    print(confusion_matrix(y, pred, labels=classes))

    clf = make_clf().fit(X, y)
    joblib.dump({"clf": clf, "use_gyro": USE_GYRO, "version": 2, "threshold": thr, "post": POST}, OWN_MODEL)
    print(f"\nModel saved to {OWN_MODEL}  (own recordings only; try it with: python hat_live.py --source COM3 --model {OWN_MODEL})")
    print("For the real model (public data + your recordings) run train_all.py.")
