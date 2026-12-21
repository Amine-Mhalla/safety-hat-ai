// hat_ai.h - the fall detector of hat_core.py, rewritten in C++ for the ESP32.
//
// Same logic, same numbers as the Python code (checked on phone_data, EdgeFall and FallAllD):
//   HatDetector     = StreamDetector(win=600, post=500): 2 g trigger, 2 s refractory, impacts queued
//   hat_features_v2 = features_v2(): 13 accelerometer numbers from the 6 s window
//   hat_predict_fall (hat_model.h) = RandomForest.predict_proba()[fall]
//
// If you change hat_core.py, change this file the same way.
#pragma once
#include <math.h>
#include <stdint.h>
#include <string.h>
#include <algorithm>

#define HAT_FS 100
#define HAT_WIN 200                       // version 1 window (first 2 s of the 6 s window)
#define HAT_POST_N 500                    // 5 s after the impact
#define HAT_EXT_WIN (100 + HAT_POST_N)    // 600 samples: 1 s before + 5 s after
#define HAT_TRIGGER_G 2.0
#define HAT_REFRACTORY (2 * HAT_FS)

class HatDetector {
 public:
  // Feed one sample (g). Returns true when a 6 s window is ready; read it with window().
  bool push(float ax, float ay, float az) {
    if (!started_) {                                   // pad the start with the first sample
      for (int i = 0; i < HAT_EXT_WIN; i++) { buf_[i][0] = ax; buf_[i][1] = ay; buf_[i][2] = az; }
      started_ = true;
    }
    buf_[head_][0] = ax; buf_[head_][1] = ay; buf_[head_][2] = az;
    head_ = (head_ + 1) % HAT_EXT_WIN;
    n_++;
    double mag = sqrt((double)ax * ax + (double)ay * ay + (double)az * az);
    if (n_ >= next_ok_ && mag > HAT_TRIGGER_G) {
      if (np_ < MAXQ) pending_[np_++] = n_;
      next_ok_ = n_ + HAT_REFRACTORY;
    }
    if (np_ > 0 && n_ - pending_[0] >= HAT_POST_N) {
      memmove(pending_, pending_ + 1, (np_ - 1) * sizeof(pending_[0]));
      np_--;
      return true;
    }
    return false;
  }

  // Copy the last 600 samples, oldest first (the impact is at index 99).
  void window(float out[HAT_EXT_WIN][3]) const {
    for (int i = 0; i < HAT_EXT_WIN; i++) {
      int j = (head_ + i) % HAT_EXT_WIN;
      out[i][0] = buf_[j][0]; out[i][1] = buf_[j][1]; out[i][2] = buf_[j][2];
    }
  }

  bool waiting() const { return np_ > 0; }             // an impact is waiting for its 5 s aftermath

 private:
  static const int MAXQ = 8;
  float buf_[HAT_EXT_WIN][3];
  int head_ = 0;
  bool started_ = false;
  uint32_t n_ = 0, next_ok_ = 0;
  uint32_t pending_[MAXQ];
  int np_ = 0;
};

// ---- helpers that behave like numpy ----
static inline double hat_mean(const double *a, int n) { double s = 0; for (int i = 0; i < n; i++) s += a[i]; return s / n; }
static inline double hat_std(const double *a, int n) {   // numpy std (ddof=0)
  double m = hat_mean(a, n), s = 0;
  for (int i = 0; i < n; i++) s += (a[i] - m) * (a[i] - m);
  return sqrt(s / n);
}
static inline double hat_median(const double *a, int n, double *tmp) {
  memcpy(tmp, a, n * sizeof(double));
  std::sort(tmp, tmp + n);
  return (n % 2) ? tmp[n / 2] : 0.5 * (tmp[n / 2 - 1] + tmp[n / 2]);
}

// features_v2(w) with use_gyro=False. w: 600 samples (ax, ay, az) in g. Writes 13 numbers into f.
static inline void hat_features_v2(const float w[HAT_EXT_WIN][3], double f[13]) {
  static double a[HAT_EXT_WIN], tmp[HAT_EXT_WIN];
  for (int i = 0; i < HAT_EXT_WIN; i++)
    a[i] = sqrt((double)w[i][0] * w[i][0] + (double)w[i][1] * w[i][1] + (double)w[i][2] * w[i][2]);

  // 7 numbers on the first 2 s
  double mx = a[0], mn = a[0], dmax = 0, pre_min = a[0];
  for (int i = 0; i < HAT_WIN; i++) { mx = fmax(mx, a[i]); mn = fmin(mn, a[i]); }
  for (int i = 1; i < HAT_WIN; i++) dmax = fmax(dmax, fabs(a[i] - a[i - 1]));
  for (int i = 0; i < 100; i++) pre_min = fmin(pre_min, a[i]);
  f[0] = mx; f[1] = mn; f[2] = hat_mean(a, HAT_WIN); f[3] = hat_std(a, HAT_WIN);
  f[4] = dmax; f[5] = pre_min; f[6] = hat_std(a + 150, 50);

  // head tilt change: gravity direction in the first 0.4 s vs 1.5-2 s
  double pre[3] = {0, 0, 0}, post[3] = {0, 0, 0};
  for (int i = 0; i < 40; i++) for (int k = 0; k < 3; k++) pre[k] += w[i][k];
  for (int i = 150; i < 200; i++) for (int k = 0; k < 3; k++) post[k] += w[i][k];
  for (int k = 0; k < 3; k++) { pre[k] /= 40; post[k] /= 50; }
  double dot = pre[0] * post[0] + pre[1] * post[1] + pre[2] * post[2];
  double np1 = sqrt(pre[0] * pre[0] + pre[1] * pre[1] + pre[2] * pre[2]);
  double np2 = sqrt(post[0] * post[0] + post[1] * post[1] + post[2] * post[2]);
  double c = dot / (np1 * np2 + 1e-9);
  c = fmin(1.0, fmax(-1.0, c));
  f[7] = acos(c) * 180.0 / M_PI;

  // movement afterwards: 1 s .. 5 s after the impact, 0.5 s blocks
  const double *a2 = a + HAT_WIN;
  const int n2 = HAT_EXT_WIN - HAT_WIN;                // 400
  const int nb = n2 / 50;                              // 8 blocks
  double blk[8];
  int first_move = nb, still = 0;
  for (int b = 0; b < nb; b++) {
    blk[b] = hat_std(a2 + b * 50, 50);
    if (blk[b] > 0.08 && first_move == nb) first_move = b;
    if (blk[b] < 0.05) still++;
  }
  double bmax = blk[0];
  for (int b = 1; b < nb; b++) bmax = fmax(bmax, blk[b]);
  double med2 = hat_median(a2, n2, tmp);
  double dev = 0;
  for (int i = 0; i < n2; i++) dev += fabs(a2[i] - med2);
  f[8] = hat_median(blk, nb, tmp);
  f[9] = bmax;
  f[10] = (double)still / nb;
  f[11] = first_move / 2.0;
  f[12] = dev / n2;
}
