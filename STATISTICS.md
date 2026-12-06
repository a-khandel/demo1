# Part 2: Statistics

All answers below are exact (closed form), then checked by Monte Carlo.
Code: [`statistics.py`](statistics.py). Run `python3 statistics.py` (stdlib for the exact part, numpy for the simulation; about 25 s).

## Summary

| | n = 100 | n = 10,000 |
|---|---|---|
| p95 batch latency, no duplicates | **1399.820520 ms** | **1399.998205 ms** |
| p95 batch latency, with duplicates | **1399.686401 ms** | **1399.996858 ms** |
| Improvement | **0.134119 ms** (0.0096% of 1399.8 ms) | **0.001346 ms** |
| % of all original requests that get a duplicate | 4/7 = **57.1429%** | same |
| % of all original requests where the duplicate finishes first | 9/98 = **9.1837%** | same |
| % of duplicated requests where the duplicate finishes first | 9/56 = **16.0714%** | same |

## Model

- `X_i ~ U(50, 400)` ms is the preprocessing time of original request `i`. All `X_i` are independent.
- CDF: `F(t) = (t − 50) / 350` for `50 ≤ t ≤ 400`.
- The GPU starts only when the slowest request finishes, so for a batch of `n` requests:

  `Batch latency L = M + 1000`, where `M = max_i T_i`.

  `T_i` is the time request `i` finishes preprocessing: `T_i = X_i` without duplicates, or the hedged time defined in Level 2.
- The `T_i` are i.i.d., so `P(M ≤ t) = P(T_1 ≤ t, …, T_n ≤ t) = G(t)^n`, where `G` is the CDF of one `T_i`.
- The p95 of `L` is `1000 + t*`, where `G(t*)^n = 0.95`, i.e. `G(t*) = 0.95^{1/n}`.

Write `s_n = 1 − 0.95^{1/n}` for the tail mass that each request may leave above `t*`.
The script computes it as `−expm1(ln 0.95 / n)` to avoid cancellation.

| n | s_n |
|---|---|
| 100 | 5.128014163 × 10⁻⁴ |
| 10,000 | 5.129316284 × 10⁻⁶ |

## Level 1: Baseline (n = 100)

The batch completion-time distribution is:

`P(M ≤ t) = ((t − 50)/350)^n` for `50 ≤ t ≤ 400`, with density `n (t−50)^{n−1} / 350^n`.

Solve `((t* − 50)/350)^{100} = 0.95`:

`t* = 50 + 350 · 0.95^{1/100} = 400 − 350 · s_100 = 400 − 0.179480 = 399.820520 ms`

**p95 batch latency = 1000 + 399.820520 = 1399.820520 ms.**

Intuition: with 100 requests, the slowest one is almost always very close to the 400 ms ceiling. `E[M] = 50 + 350 · 100/101 = 396.53 ms`.

## Level 2: Duplicate unfinished requests (n = 100)

At 200 ms, every request with `X_i > 200` gets a duplicate. The duplicate's duration `Y_i ~ U(50, 400)` is independent of everything else and starts at 200 ms, so it finishes at `200 + Y_i ∈ [250, 600]`. The request finishes at:

```
T_i = X_i                      if X_i ≤ 200
T_i = min(X_i, 200 + Y_i)      if X_i > 200
```

### Distribution of one hedged request

Survival function `S(t) = P(T > t)`:

- **t ≤ 250:** no duplicate can have finished yet (earliest finish is 200 + 50), so `S(t) = 1 − F(t) = (400 − t)/350`.
- **250 ≤ t ≤ 400:** `T > t` requires `X > t` (which implies `X > 200`, so a duplicate exists) **and** `200 + Y > t`. These are independent:

  `S(t) = P(X > t) · P(Y > t − 200) = (400 − t)/350 · (600 − t)/350`

`S` is continuous at 250 (both pieces give 150/350). `T ≤ 400` always, because the original finishes by then.

### 1. New p95

`t*` falls in the second region because `s_n ≤ S(250) = 3/7`. Set `S(t*) = s_n` and substitute `u = 400 − t*`:

`u (u + 200) = 350² · s_n  ⇒  u = −100 + √(10000 + 122500 · s_n)`

For n = 100: `122500 · s_100 = 62.818174`, so `u = 0.313599` and `t* = 399.686401 ms`.

**p95 with duplicates = 1399.686401 ms. Improvement over Level 1 = 1399.820520 − 1399.686401 = 0.134119 ms** (0.0096% of the baseline latency).

The duplicate's later start is accounted for in the `(600 − t)/350` factor: a duplicate started at 200 ms cannot finish before 250 ms. Near 400 ms it only beats the original if its own duration is under about 200 ms, which happens with probability about 150/350 = 3/7.

### 2. % of original requests that receive a duplicate

`P(X > 200) = (400 − 200)/350 = 4/7` ⇒ **57.1429% of all original requests.** In expectation that is 57.14 duplicates per 100-request batch.

### 3. % of all original requests where the duplicate finishes first

The duplicate finishes first when `200 + Y < X`, which requires `X > 250` (since `Y ≥ 50`):

`P = ∫_{250}^{400} (1/350) · P(Y < x − 200) dx = ∫_{250}^{400} (1/350) · (x − 250)/350 dx = (150²/2) / 350² = 11250/122500 = 9/98`

**9.1837% of all original requests.** Ties have probability 0.

### 4. % of duplicated requests where the duplicate finishes first

`P(dup wins | X > 200) = (9/98) / (4/7) = 9/56` ⇒ **16.0714% of requests that receive a duplicate.**

So about 84% of the duplicates are wasted CPU work.

## Level 3: A larger batch (n = 10,000)

### 1. p95 with and without duplicates

The formulas are the same, with `s_10000 = 5.129316284 × 10⁻⁶`.

- **Without duplicates:** `t* = 400 − 350 · s = 400 − 0.001795 = 399.998205`, so **p95 = 1399.998205 ms**.
- **With duplicates:** `122500 · s = 0.628341`, so `u = 0.003142` and `t* = 399.996858`, giving **p95 = 1399.996858 ms**.
- **Improvement: 0.001346 ms** (about 1.3 µs), which is 100× smaller than at n = 100.

### 2. Do the percentages change?

**No.** The expected percentages stay at 57.1429%, 9.1837% and 16.0714% with the same denominators. Each one is a property of a single request: it depends only on that request's `X_i` and `Y_i` and on the fixed 200 ms trigger. Batch size does not enter.

The hedge is triggered by elapsed time, not by "the last k stragglers", and CPU capacity is assumed unlimited. The only thing that changes is that the realised fraction in a single batch concentrates more tightly around the expected value. The standard deviation of the fraction duplicated is `√(4/7 · 3/7 / n)`: 4.9 percentage points at n = 100 and 0.49 at n = 10,000.

Duplicate CPU work also scales linearly: about 5,714 extra preprocessing jobs per 10,000-request batch.

### 3. How batch size affects the benefit, and would I ship it?

As `n` grows, `s_n ≈ −ln(0.95)/n = 0.051293/n → 0`, so both p95s approach the hard 400 ms ceiling. Linearising near 400 ms:

- Baseline: `400 − t* = 350 · s_n`. The survival slope is `1/350`.
- Hedged: `400 − t* ≈ 350²/200 · s_n = 612.5 · s_n`. The slope is `(1/350) · (200/350)` at t = 400, because only a 4/7 fraction of the tail is "unrescued".
- **Improvement ≈ 262.5 · s_n ≈ 13.46 / n ms.** That gives 0.1346 at n = 100 and 0.001346 at n = 10,000, matching the exact values.

So the benefit shrinks as `1/n`. This is because the batch waits for the maximum of `n` requests. With duplicates, each request still has a 4/7 · 3/7 chance of being slow, so the maximum of many requests is still essentially 400 ms. Duplicates can make the slowest request a little less likely to land right at 400 ms, but they cannot push the maximum meaningfully below it. Meanwhile, the cost (+57% preprocessing jobs) stays constant per request.

**Recommendation: don't ship this strategy for this workload.** The trade is 57% more CPU work for a 0.13 ms (n = 100) or 0.0013 ms (n = 10,000) p95 gain on a 1.4 s latency, which is about 0.01% or less. The underlying reasons:

1. The duration distribution is bounded with no heavy tail. A straggler can be at most 400 ms, and a duplicate launched at 200 ms needs at least 50 ms and finishes uniformly over [250, 600], so it rarely beats the original.
2. The fixed 1,000 ms GPU stage dominates the latency.
3. The batch barrier means only the maximum matters, and the maximum of many bounded variables sits at the bound.

Hedging is worthwhile when durations are heavy-tailed or have rare stalls (GC pauses, a bad host, queueing), where a retry has a much better distribution than the remaining time of a stuck request. It also helps when batches are small, or when duplicates replace a request rather than racing it. In those situations I would hedge only the slowest few percent (for example, launch at p95 of the per-request time), cancel the loser, and cap the extra load. For this model, I would spend the effort on the GPU stage or on not waiting for the full barrier, for example by dispatching partial batches.

## Monte Carlo check

**Method.** Each simulated batch draws `n` originals `X ~ U(50,400)` and `n` independent duplicate durations `Y ~ U(50,400)`, then computes:

- the baseline maximum `max X_i`, and
- the hedged maximum `max T_i`, where `T_i = min(X_i, 200 + Y_i)` if `X_i > 200`, else `X_i`.

Both maxima use the same draws (common random numbers), so their difference has low variance. The p95 is the empirical 0.95 quantile over batches. The 95% CI uses distribution-free order statistics: ranks `Np ± 1.96√(Np(1−p))`. The percentages are pooled over all simulated requests. The seed is fixed (20261206 + n) for reproducibility.

**Precision.** The standard error of a quantile estimate is about `√(p(1−p)/N) / f(t*)`, where `f` is the density of the maximum at the quantile:

- n = 100: `f ≈ 0.27 /ms` and N = 10⁶ batches, so SE ≈ 0.0008 ms. The CI width (±0.0015 ms) is about 1% of the 0.134 ms improvement.
- n = 10,000: `f ≈ 27 /ms` and N = 2 × 10⁵ batches, so SE ≈ 1.8 × 10⁻⁵ ms. This resolves the 0.0013 ms improvement.
- Percentages use 10⁸ and 2 × 10⁹ requests, so their SE is below 0.005 percentage points.

**Output** (`python3 statistics.py`):

```
== Exact ==
P(duplicate launched)            = 4/7 = 57.1429% of all originals
P(duplicate wins)                = 9/98 = 9.1837% of all originals
P(duplicate wins | launched)     = 9/56 = 16.0714% of duplicated requests
n=   100: s_n=5.128014163e-04  p95 baseline=1399.820520 ms  hedged=1399.686401 ms  improvement=0.134119 ms
n= 10000: s_n=5.129316284e-06  p95 baseline=1399.998205 ms  hedged=1399.996858 ms  improvement=0.001346 ms

== Monte Carlo (95% CIs) ==
n=   100, 1,000,000 batches:
  p95 baseline = 1399.8204 ms  CI [1399.8189, 1399.8220]  exact 1399.8205
  p95 hedged   = 1399.6862 ms  CI [1399.6835, 1399.6889]  exact 1399.6864
  improvement  = 0.1341 ms  exact 0.1341
  % originals duplicated   = 57.1411%  (of 100,000,000 originals)
  % originals dup wins     = 9.1862%
  % duplicated, dup wins   = 16.0764%
n= 10000, 200,000 batches:
  p95 baseline = 1399.9982 ms  CI [1399.9982, 1399.9983]  exact 1399.9982
  p95 hedged   = 1399.9969 ms  CI [1399.9968, 1399.9970]  exact 1399.9969
  improvement  = 0.0013 ms  exact 0.0013
  % originals duplicated   = 57.1417%  (of 2,000,000,000 originals)
  % originals dup wins     = 9.1838%
  % duplicated, dup wins   = 16.0719%
```

Every exact value falls inside its simulated 95% CI.
