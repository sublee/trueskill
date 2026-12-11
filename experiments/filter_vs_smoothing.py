# -*- coding: utf-8 -*-
"""Does keeping the factor graph (TrueSkill Through Time smoothing) give
better estimates than the filter of TrueSkill.rate?

Synthetic players with known skills play random 1 vs 1 matches.  At each
checkpoint both methods estimate the skills from the same matches:

- filter: History.forward(), which equals TrueSkill.rate match by match.
- smooth: History.smooth(), forward/backward EP over the kept graph.

Metrics: RMSE of the means against the true skills, Spearman rank
correlation, and the log loss / accuracy of predicting the next 5000
matches (data neither method has seen).

Run: python experiments/filter_vs_smoothing.py
"""
from __future__ import print_function

import math
import time
import warnings

import numpy as np

from trueskill import TrueSkill
from trueskill.history import History

warnings.simplefilter('ignore')


def spearman(a, b):
    ra = np.argsort(np.argsort(a))
    rb = np.argsort(np.argsort(b))
    return np.corrcoef(ra, rb)[0, 1]


def evaluate(ratings, skill, env, future):
    mu = np.array([ratings[p].mu if p in ratings else env.mu
                   for p in range(len(skill))])
    sigma = np.array([ratings[p].sigma if p in ratings else env.sigma
                      for p in range(len(skill))])
    rmse = math.sqrt(np.mean((mu - skill) ** 2))
    a, b, a_won = future
    denom = np.sqrt(2 * env.beta ** 2 + sigma[a] ** 2 + sigma[b] ** 2)
    z = (mu[a] - mu[b]) / denom
    from scipy.special import ndtr
    p = np.clip(ndtr(z), 1e-12, 1 - 1e-12)
    loss = -np.mean(np.where(a_won, np.log(p), np.log(1 - p)))
    acc = np.mean((p > 0.5) == a_won)
    return rmse, spearman(mu, skill), loss, acc


def run(seed, players=500, checkpoints=(1, 2, 5, 10, 20, 40)):
    env = TrueSkill(draw_probability=0., backend='scipy')
    rng = np.random.default_rng(seed)
    skill = rng.normal(env.mu, env.sigma, players)
    total = players * max(checkpoints) // 2
    a = rng.integers(players, size=total + 5000)
    b = (a + 1 + rng.integers(players - 1, size=total + 5000)) % players
    noise = rng.normal(0, env.beta * math.sqrt(2), size=a.shape)
    perf = skill[a] - skill[b] + noise
    a_won = perf > 0
    rows = []
    for c in checkpoints:
        n = players * c // 2  # c matches per player on average
        h = History(env)
        for i in range(n):
            win, lose = (a[i], b[i]) if a_won[i] else (b[i], a[i])
            h.add_game([[int(win)], [int(lose)]])
        future = (a[n:n + 5000], b[n:n + 5000], a_won[n:n + 5000])
        t = time.perf_counter()
        h.forward()
        t_filter = time.perf_counter() - t
        filt = evaluate(h.ratings(), skill, env, future)
        t = time.perf_counter()
        sweeps = h.smooth()
        t_smooth = time.perf_counter() - t
        smooth = evaluate(h.ratings(), skill, env, future)
        rows.append((c, filt, smooth, sweeps, t_filter, t_smooth))
    return rows


def main():
    seeds = [0, 1, 2]
    results = [run(s) for s in seeds]
    print('%-8s | %-29s | %-29s | %-6s %-6s' % (
        'games/pl', 'filter  RMSE  rho   logloss acc',
        'smooth  RMSE  rho   logloss acc', 'sweeps', 'time'))
    for i, row in enumerate(results[0]):
        c = row[0]
        f = np.mean([r[i][1] for r in results], axis=0)
        s = np.mean([r[i][2] for r in results], axis=0)
        sweeps = np.mean([r[i][3] for r in results])
        tf = np.mean([r[i][4] for r in results])
        ts = np.mean([r[i][5] for r in results])
        print('%-8d |        %5.2f %5.3f %6.4f %5.3f |        %5.2f %5.3f '
              '%6.4f %5.3f | %5.1f  %.2fs/%.2fs' % (
                  (c,) + tuple(f) + tuple(s) + (sweeps, tf, ts)))
    print('(mean of %d seeds, 500 players, random pairing, sigma0=%.2f)'
          % (len(seeds), 25 / 3.))


if __name__ == '__main__':
    main()
