# -*- coding: utf-8 -*-
"""Benchmarks trueskill.batch against the pure Python TrueSkill.rate.

Run: python experiments/bench_batch.py
"""
from __future__ import print_function

import random
import time
import warnings

import numpy as np

from trueskill import Rating, TrueSkill
from trueskill import batch

warnings.simplefilter('ignore')


def clock(f, repeat=3):
    best = float('inf')
    for __ in range(repeat):
        t = time.perf_counter()
        f()
        best = min(best, time.perf_counter() - t)
    return best


def main():
    env = TrueSkill()
    rng = np.random.default_rng(0)
    print('%-12s %8s %14s %14s %14s %8s' % (
        'shape', 'games', 'python us/g', 'arrays us/g', 'rate_many us/g',
        'speedup'))
    for T, P in [(2, 1), (2, 4), (8, 1), (4, 4)]:
        for G in [1, 100, 10000]:
            mu = rng.normal(25, 8, (G, T, P))
            sigma = rng.uniform(1, 8.3, (G, T, P))
            ranks = np.array([rng.permutation(T) for __ in range(G)])
            matches = [[tuple(Rating(mu[g, t, p], sigma[g, t, p])
                              for p in range(P)) for t in range(T)]
                       for g in range(G)]
            rk = ranks.tolist()
            n = min(G, 2000)  # time the slow path on a sample
            py = clock(lambda: [env.rate(matches[g], rk[g])
                                for g in range(n)], 1) / n
            ar = clock(lambda: batch.rate_arrays(mu, sigma, ranks,
                                                 env=env)) / G
            lm = clock(lambda: batch.rate_many(matches, rk, env=env), 1) / G
            print('%-12s %8d %14.1f %14.2f %14.1f %7.0fx' % (
                '%dx%d' % (T, P), G, py * 1e6, ar * 1e6, lm * 1e6, py / ar))
    # quality
    print()
    for T, P in [(2, 4), (8, 1)]:
        G = 2000
        mu = rng.normal(25, 8, (G, T, P))
        sigma = rng.uniform(1, 8.3, (G, T, P))
        matches = [[tuple(Rating(mu[g, t, p], sigma[g, t, p])
                          for p in range(P)) for t in range(T)]
                   for g in range(G)]
        py = clock(lambda: [env.quality(m) for m in matches[:200]], 1) / 200
        ar = clock(lambda: batch.quality_arrays(mu, sigma, env=env)) / G
        print('quality %dx%d: python %.1f us/game, arrays %.2f us/game '
              '(%.0fx)' % (T, P, py * 1e6, ar * 1e6, py / ar))
    # replay of a chronological stream
    print()
    random.seed(1)
    players = 20000
    games = [[[random.randrange(players)], [random.randrange(players)]]
             for __ in range(100000)]
    games = [g for g in games if g[0][0] != g[1][0]]
    t = time.perf_counter()
    batch.rate_sequence(games, env=env)
    seq = time.perf_counter() - t
    ratings = {}
    t = time.perf_counter()
    for (a,), (b,) in games:
        ra = ratings.get(a) or env.create_rating()
        rb = ratings.get(b) or env.create_rating()
        (ra,), (rb,) = env.rate([(ra,), (rb,)])
        ratings[a], ratings[b] = ra, rb
    loop = time.perf_counter() - t
    print('replay %d 1vs1 games, %d players: python %.2fs, rate_sequence '
          '%.2fs (%.0fx), %d waves' % (
              len(games), players, loop, seq, loop / seq,
              max(batch.schedule_waves(games)) + 1))


if __name__ == '__main__':
    main()
