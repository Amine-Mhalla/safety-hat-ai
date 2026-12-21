"""
hat_core.py - shared code for the safety-hat fall detector.

Everything the other scripts need lives here, so that the SAME code is used for
phone recordings today and for the MPU6050 on the hat later:

  load_any()         read a phyphox CSV (phone) or an MPU6050 CSV (hat) -> numpy array at 100 Hz
  StreamDetector     sample-by-sample "impact -> collect the aftermath -> hand over a window" logic
  features_v2()      turn a 6 s window (1 s before the impact, 5 s after) into 13 numbers
  classify()         decide the class of a window (trained model if it exists, else a simple rule)
  serial_rows()      read live samples from the ESP32 over USB

How the decision works (version 2):
  1. an impact is detected: total acceleration above 2 g
  2. the hat waits 5 s and looks at what happened: how much the head tilted, and whether the person
     keeps moving or stays still (a person who stays down is the one who needs help)
  3. a Random Forest gives the probability of "fall"; an alert needs probability >= threshold,
     and the threshold is chosen when the model is trained so that normal activity gives about 1 % false alarms.

Data contract with the IoT side (MPU6050 firmware):
  one line per sample, 100 lines per second, text:  ax,ay,az,gx,gy,gz
  acceleration in g, rotation in deg/s, accelerometer range +-8 g.
"""
import os
from collections import deque

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- settings
FS = 100                  # samples per second
WIN = 200                 # version 1 window = 2 s (1 s before the trigger, 1 s after)
G = 9.80665               # m/s^2 per g (phyphox gives m/s^2)
TRIGGER_G = 2.0           # an impact starts when total acceleration goes above this (g)

# version 2: 1 s before the impact (the impact sits at index 99) + 5 s after it
POST_S = 5
POST = POST_S * FS        # 500 samples after the impact
EXT_WIN = 100 + POST      # 600 samples in total

# simple no-AI rule, used until a model is trained (tune these on your own data)
RULE_DIP_G = 0.6          # free fall: total acceleration dips below this before the impact
RULE_PEAK_G = 2.5         # hard impact: peak above this
RULE_STILL_G = 0.15       # stillness afterwards: std of the last 0.5 s below this

MODEL_FILE = "hat_model.joblib"
HAT_COLUMNS = ["ax", "ay", "az", "gx", "gy", "gz"]


# ---------------------------------------------------------------- loading
def load_any(path):
    """Return an array (n, 3) for phone files or (n, 6) for MPU6050 files, at 100 Hz, in g (and deg/s)."""
    df = pd.read_csv(path)
    cols = [str(c).strip().lower() for c in df.columns]
    if any(c.startswith("acceleration x") for c in cols):          # phyphox export
        t = df.iloc[:, 0].to_numpy(float)
        xyz = df.iloc[:, 1:4].to_numpy(float) / G                  # m/s^2 -> g
        tu = np.arange(t[0], t[-1], 1.0 / FS)                      # clean 100 Hz time axis
        return np.column_stack([np.interp(tu, t, xyz[:, i]) for i in range(3)])
    if cols[:6] == HAT_COLUMNS:                                    # MPU6050 recording (capture_mpu.py)
        return df.iloc[:, :6].to_numpy(float)
    raise ValueError(
        f"{os.path.basename(path)}: unknown format. Expected a phyphox export "
        f"(comma, decimal point) or a header '{','.join(HAT_COLUMNS)}'.")


def parse_line(line):
    """'0.01,-0.02,0.98,1.2,0.3,-0.5' -> array of 6 numbers, or None if the line is not a sample."""
    parts = line.strip().split(",")
    if len(parts) != 6:
        return None
    try:
        return np.array([float(p) for p in parts])
    except ValueError:
        return None


def serial_rows(port, baud=115200):
    """Yield one array per sample from the ESP32. Yields None when a line is empty/garbled/timed out."""
    try:
        import serial
    except ImportError:
        raise SystemExit("pyserial is missing. Install it with:  python -m pip install pyserial")
    ser = serial.Serial()
    ser.port, ser.baudrate, ser.timeout = port, baud, 1
    ser.dtr = False          # do NOT hold the ESP32 in reset / boot mode when the port opens
    ser.rts = False
    ser.open()
    with ser:
        ser.reset_input_buffer()
        while True:
            yield parse_line(ser.readline().decode("utf-8", errors="ignore"))


# ---------------------------------------------------------------- streaming detector
class StreamDetector:
    """
    Feed samples one by one with push(). When total acceleration goes above trigger_g (an impact),
    the detector waits `post` more samples to see the aftermath and then returns the window:
    the last `win` samples, with the impact at index win-1-post (index 99 for both versions).

      version 1: StreamDetector()                          200-sample window, 1 s of aftermath
      version 2: StreamDetector(win=EXT_WIN, post=POST)    600-sample window, 5 s of aftermath

    Impacts are queued: a second impact 2 s or more after the first one gets its own window even while the
    first one is still waiting for its aftermath, so a fall right after a stumble is never missed.
    Training, replay and live all use this same code, so the windows always match.
    """

    def __init__(self, trigger_g=TRIGGER_G, fs=FS, win=WIN, post=None, refractory=2 * FS):
        self.trigger_g, self.fs, self.win = trigger_g, fs, win
        self.post = win // 2 if post is None else post
        self.refractory = refractory            # no new impact for this many samples after an impact
        self.buf = None
        self.n = 0
        self.pending = deque()                  # sample counts of impacts waiting for their aftermath
        self.next_ok = 0

    def push(self, row):
        row = np.asarray(row, float)
        if self.buf is None:
            self.buf = deque([row] * self.win, maxlen=self.win)   # pad the start with the first sample
        self.buf.append(row)
        self.n += 1
        if self.n >= self.next_ok and np.linalg.norm(row[:3]) > self.trigger_g:
            self.pending.append(self.n)
            self.next_ok = self.n + self.refractory
        if self.pending and self.n - self.pending[0] >= self.post:
            self.pending.popleft()
            return np.array(self.buf)
        return None


def make_detector(bundle=None, trigger_g=TRIGGER_G):
    """The detector that matches a trained model (version 2 models need the 6 s window)."""
    if bundle is not None and bundle.get("version", 1) >= 2:
        return StreamDetector(trigger_g=trigger_g, win=100 + bundle.get("post", POST), post=bundle.get("post", POST))
    return StreamDetector(trigger_g=trigger_g)


def fallback_window(arr, win=WIN):
    """Version 1: window centred on the strongest moment (used for recordings that never pass the trigger)."""
    a = np.linalg.norm(arr[:, :3], axis=1)
    j = int(a.argmax()) + win
    pad = np.pad(arr, ((win, win), (0, 0)), mode="edge")
    return pad[j - 99: j + 101]


def windows_from_array(arr, trigger_g=TRIGGER_G, post=POST):
    """Every impact window (1 s before + `post` samples after) that the live detector would produce on a
    recording. Empty list if the recording never passes the trigger."""
    det = StreamDetector(trigger_g=trigger_g, win=100 + post, post=post)
    return [w for w in (det.push(r) for r in arr) if w is not None]


# ---------------------------------------------------------------- features and decision
def features(w, use_gyro=False):
    """Version 1. w: (200, 3 or 6). Accelerometer-only by default so phone and MPU6050 data can be mixed."""
    a = np.linalg.norm(w[:, :3], axis=1)                     # total acceleration (g)
    f = [a.max(), a.min(), a.mean(), a.std(),
         np.abs(np.diff(a)).max(),                           # sharpest sudden change
         a[:100].min(),                                      # lowest value before/at the trigger (free fall?)
         a[-50:].std()]                                      # still at the end?
    if use_gyro:
        g = np.linalg.norm(w[:, 3:6], axis=1)                # total rotation speed
        f += [g.max(), g.mean(), g.std()]
    return f


def features_v2(w, use_gyro=False):
    """
    Version 2. w: (600, 3 or 6) = 1 s before the impact (impact at index 99) + 5 s after it.
    Accelerometer only by default (13 numbers):
      7  the version 1 numbers on the first 2 s: peak, lowest, mean, spread, sharpest change, free fall, still at the end
      1  head tilt change: angle in degrees between the direction of gravity before and after the impact
         (a person who ends up lying down turned ~90 deg; it does not depend on how the sensor is mounted)
      5  movement afterwards, 1 s to 5 s after the impact, in blocks of 0.5 s: calmest block, wildest block,
         share of still blocks, seconds until the first movement, average wobble
    With use_gyro=True: +4 rotation numbers (2 s window) +2 rotation numbers afterwards (19 in total).
    In tests the gyroscope numbers added almost nothing, so the default is accelerometer only.
    """
    w = np.asarray(w, float)
    if len(w) < EXT_WIN:                                     # only for truncated training recordings
        w = np.pad(w, ((0, EXT_WIN - len(w)), (0, 0)), mode="edge")
    w = w[:EXT_WIN]
    head = w[:WIN]
    f = list(features(head[:, :3]))
    pre, post = head[:40, :3].mean(axis=0), head[150:200, :3].mean(axis=0)
    c = pre @ post / (np.linalg.norm(pre) * np.linalg.norm(post) + 1e-9)
    f.append(float(np.degrees(np.arccos(np.clip(c, -1, 1)))))
    a = np.linalg.norm(w[WIN:, :3], axis=1)                  # 1 s .. 5 s after the impact
    nb = len(a) // 50
    blk = a[: nb * 50].reshape(nb, 50).std(axis=1)           # wobble of each 0.5 s block
    moving = np.where(blk > 0.08)[0]
    f += [float(np.median(blk)), float(blk.max()), float((blk < 0.05).mean()),
          (moving[0] if len(moving) else nb) / 2.0, float(np.abs(a - np.median(a)).mean())]
    if use_gyro:
        g = np.linalg.norm(head[:, 3:6], axis=1)
        f += [g.max(), g.mean(), g.std(), g.sum() / FS]
        gb = np.linalg.norm(w[WIN:, 3:6], axis=1)[: nb * 50].reshape(nb, 50).mean(axis=1)
        f += [float(np.median(gb)), float(gb.max())]
    return f


def window_stats(w):
    a = np.linalg.norm(w[:, :3], axis=1)
    return {"peak_g": float(a[:WIN].max()), "dip_g": float(a[:100].min()), "still_std": float(a[-50:].std())}


def rule_is_fall(w):
    s = window_stats(w)
    return s["dip_g"] < RULE_DIP_G and s["peak_g"] > RULE_PEAK_G and s["still_std"] < RULE_STILL_G


def load_model(path=MODEL_FILE):
    if os.path.exists(path):
        import joblib
        return joblib.load(path)
    return None


def decide(proba, classes, threshold=0.5):
    """Class from probabilities: 'fall' as soon as its probability reaches the threshold, otherwise the most
    likely of the other classes."""
    classes = [str(c) for c in classes]
    proba = np.asarray(proba, float)
    if "fall" in classes and proba[classes.index("fall")] >= threshold:
        return "fall"
    best = [(p, c) for p, c in zip(proba, classes) if c != "fall"]
    return max(best)[1] if best else "normal"


def classify(w, bundle=None):
    """Return the class name of a window: from the trained model if given, else from the simple rule."""
    if bundle is None:
        return "fall" if rule_is_fall(w) else "normal"
    if bundle["use_gyro"] and w.shape[1] < 6:
        raise SystemExit("This model uses the gyroscope, but this data has none (phone files). "
                         "Use MPU6050 recordings, or retrain with USE_GYRO = False.")
    if bundle.get("version", 1) >= 2:
        f = features_v2(w, bundle["use_gyro"])
        clf = bundle["clf"]
        return decide(clf.predict_proba([f])[0], clf.classes_, bundle.get("threshold", 0.5))
    return str(bundle["clf"].predict([features(w, bundle["use_gyro"])])[0])
