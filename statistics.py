"""Exact answers and a Monte Carlo check for Part 2 (see STATISTICS.md).

Usage: python3 statistics.py [--batches-100 N] [--batches-10000 N] [--seed S]

Requires numpy for the simulation; the exact part uses only the stdlib.
"""
from __future__ import annotations

import argparse
import math
import time
from fractions import Fraction

LO, HI = 50.0, 400.0      # preprocessing ~ Uniform(LO, HI) ms
W = HI - LO               # 350
HEDGE = 200.0             # duplicate launch time, ms
GPU = 1000.0              # fixed GPU time, ms
P = 0.95


def tail_mass(n: int) -> float:
    """s_n = 1 - 0.95**(1/n), computed without cancellation."""
    return -math.expm1(math.log(P) / n)


def p95_baseline(n: int) -> float:
    # F(t)^n = 0.95  ->  1 - (t - 50)/350 = s_n  ->  t = 400 - 350 s_n
    return HI - W * tail_mass(n) + GPU


def p95_hedged(n: int) -> float:
    # For 250 <= t <= 400:  S(t) = (400 - t)(600 - t) / 350^2.
    # Solve u(u + 200) = 350^2 s_n with u = 400 - t (stable root form).
    s = tail_mass(n)
    assert s <= 3 / 7, "quantile would fall below 250 ms"
    c = W * W * s
    u = c / (100.0 + math.sqrt(10_000.0 + c))
    return HI - u + GPU


def exact_percentages() -> tuple[Fraction, Fraction, Fraction]:
    w = Fraction(350)
    p_dup = Fraction(400 - 200) / w                    # P(X > 200)
    p_dup_wins = Fraction(150 ** 2, 2) / (w * w)       # P(X > 200, 200 + Y < X)
    return p_dup, p_dup_wins, p_dup_wins / p_dup


def simulate(n: int, batches: int, seed: int, chunk_elems: int = 20_000_000):
    """Simulate `batches` independent batches of `n` requests.

    Originals and duplicates use common random numbers: the baseline batch is
    the same draw of X with no hedging, so the paired difference has low
    variance. Returns p95s with 95% distribution-free CIs and the percentages.
    """
    import numpy as np

    rng = np.random.default_rng(seed)
    base_max = np.empty(batches)
    hedge_max = np.empty(batches)
    dup_count = 0
    win_count = 0
    rows = max(1, chunk_elems // n)
    for start in range(0, batches, rows):
        b = min(rows, batches - start)
        x = rng.uniform(LO, HI, size=(b, n))
        y = rng.uniform(LO, HI, size=(b, n))
        needs_dup = x > HEDGE
        dup_done = HEDGE + y
        wins = needs_dup & (dup_done < x)
        t = np.where(wins, dup_done, x)
        base_max[start:start + b] = x.max(axis=1)
        hedge_max[start:start + b] = t.max(axis=1)
        dup_count += int(needs_dup.sum())
        win_count += int(wins.sum())

    def quantile_ci(v):
        # Order-statistic CI for the 0.95 quantile: ranks N p -/+ 1.96 sqrt(N p (1-p)).
        v = np.sort(v)
        N = len(v)
        half = 1.96 * math.sqrt(N * P * (1 - P))
        lo = v[max(0, int(math.floor(N * P - half)) - 1)]
        hi = v[min(N - 1, int(math.ceil(N * P + half)) - 1)]
        return float(np.quantile(v, P)) + GPU, float(lo) + GPU, float(hi) + GPU

    total = batches * n
    return {
        "base": quantile_ci(base_max),
        "hedge": quantile_ci(hedge_max),
        "pct_dup": 100 * dup_count / total,
        "pct_win_all": 100 * win_count / total,
        "pct_win_dup": 100 * win_count / dup_count,
        "total": total,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batches-100", type=int, default=1_000_000)
    ap.add_argument("--batches-10000", type=int, default=200_000)
    ap.add_argument("--seed", type=int, default=20261206)
    args = ap.parse_args()

    p_dup, p_win, p_win_given = exact_percentages()
    print("== Exact ==")
    print(f"P(duplicate launched)            = {p_dup} = {100 * float(p_dup):.4f}% of all originals")
    print(f"P(duplicate wins)                = {p_win} = {100 * float(p_win):.4f}% of all originals")
    print(f"P(duplicate wins | launched)     = {p_win_given} = {100 * float(p_win_given):.4f}% of duplicated requests")
    for n in (100, 10_000):
        b, h = p95_baseline(n), p95_hedged(n)
        print(f"n={n:>6}: s_n={tail_mass(n):.9e}  p95 baseline={b:.6f} ms  "
              f"hedged={h:.6f} ms  improvement={b - h:.6f} ms")

    try:
        import numpy  # noqa: F401
    except ImportError:
        print("numpy not installed; skipping simulation")
        return

    print("\n== Monte Carlo (95% CIs) ==")
    for n, batches in ((100, args.batches_100), (10_000, args.batches_10000)):
        t0 = time.time()
        r = simulate(n, batches, args.seed + n)
        (bq, blo, bhi), (hq, hlo, hhi) = r["base"], r["hedge"]
        print(f"n={n:>6}, {batches:,} batches ({time.time() - t0:.1f}s):")
        print(f"  p95 baseline = {bq:.4f} ms  CI [{blo:.4f}, {bhi:.4f}]  exact {p95_baseline(n):.4f}")
        print(f"  p95 hedged   = {hq:.4f} ms  CI [{hlo:.4f}, {hhi:.4f}]  exact {p95_hedged(n):.4f}")
        print(f"  improvement  = {bq - hq:.4f} ms  exact {p95_baseline(n) - p95_hedged(n):.4f}")
        print(f"  % originals duplicated   = {r['pct_dup']:.4f}%  (of {r['total']:,} originals)")
        print(f"  % originals dup wins     = {r['pct_win_all']:.4f}%")
        print(f"  % duplicated, dup wins   = {r['pct_win_dup']:.4f}%")


if __name__ == "__main__":
    main()
