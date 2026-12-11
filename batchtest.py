# -*- coding: utf-8 -*-
"""Tests of trueskill.batch and trueskill.history against the pure Python
implementation."""
from __future__ import with_statement

import random
import sqlite3
import warnings

import pytest

np = pytest.importorskip('numpy')

from trueskill import Rating, TrueSkill  # noqa: E402
from trueskill import batch  # noqa: E402
from trueskill.history import History  # noqa: E402

warnings.simplefilter('ignore', DeprecationWarning)

from trueskill.backends import available_backends  # noqa: E402

precise_backends = [b for b in ['scipy', 'mpmath']
                    if b in available_backends()]


def random_match(rng, max_teams=6, max_players=4, dict_groups=False):
    T = rng.choice([2, 2, 3, 4, max_teams])
    groups = []
    for t in range(T):
        group = [Rating(rng.gauss(25, 10), rng.uniform(0.5, 9))
                 for __ in range(rng.randint(1, max_players))]
        if dict_groups:
            groups.append(dict(('t%dp%d' % (t, p), r)
                               for p, r in enumerate(group)))
        else:
            groups.append(tuple(group))
    ranks = [rng.randint(0, T - 1) for __ in range(T)]
    weights = [tuple(rng.choice([1, 1, 0.5, 0.2, 0]) for __ in g)
               for g in groups]
    return groups, ranks, weights


def flatten(result):
    out = []
    for group in result:
        values = group.values() if isinstance(group, dict) else group
        if isinstance(group, dict):
            values = [group[k] for k in sorted(group)]
        out.extend(values)
    return out


@pytest.mark.parametrize('backend', precise_backends)
def test_rate_many_matches_rate(backend):
    # mpmath with 40 digits is the reference for extreme matches, where the
    # float formulas of TrueSkill.rate lose digits
    if backend == 'mpmath':
        import mpmath
        mpmath.mp.dps = 40
    try:
        _test_rate_many_matches_rate(TrueSkill(backend=backend))
    finally:
        if backend == 'mpmath':
            mpmath.mp.dps = 15


def _test_rate_many_matches_rate(env):
    rng = random.Random(0)
    matches, ranks, weights, expected = [], [], [], []
    while len(matches) < 150:
        groups, r, w = random_match(rng)
        try:
            expected.append(env.rate(groups, r, w))
        except FloatingPointError:
            continue
        matches.append(groups)
        ranks.append(r)
        weights.append(w)
    got = batch.rate_many(matches, ranks, weights, env=env)
    for e, g in zip(expected, got):
        for r1, r2 in zip(flatten(e), flatten(g)):
            assert abs(float(r1.mu) - r2.mu) < 1e-9
            assert abs(float(r1.sigma) - r2.sigma) < 1e-9


def test_rate_many_default_backend_close():
    # the pure Python erfc is accurate to about 1e-7 only
    env = TrueSkill()
    rng = random.Random(1)
    for __ in range(50):
        groups, r, __ = random_match(rng)
        try:
            e = env.rate(groups, r)
        except FloatingPointError:
            continue
        g = batch.rate_many([groups], [r], env=env)[0]
        for r1, r2 in zip(flatten(e), flatten(g)):
            assert abs(r1.mu - r2.mu) < 1e-4
            assert abs(r1.sigma - r2.sigma) < 1e-4


def test_rate_many_dict_groups():
    env = TrueSkill(backend='scipy') if precise_backends else TrueSkill()
    rng = random.Random(2)
    groups, r, __ = random_match(rng, dict_groups=True)
    try:
        e = env.rate(groups, r)
    except FloatingPointError:
        pytest.skip('unlucky draw')
    g = batch.rate_many([groups], [r], env=env)[0]
    for de, dg in zip(e, g):
        assert sorted(de) == sorted(dg)
        for k in de:
            assert abs(de[k].mu - dg[k].mu) < 1e-4


def test_dynamic_draw_probability():
    # the float backends lose ~1e-7 to cancellation in v_draw when the draw
    # margin is small, so the reference is mpmath with 40 digits.
    mpmath = pytest.importorskip('mpmath')
    from trueskill import dynamic_draw_probability
    mpmath.mp.dps = 40
    try:
        env = TrueSkill(backend='mpmath',
                        draw_probability=dynamic_draw_probability)
        rng = random.Random(3)
        for __ in range(20):
            groups, r, __ = random_match(rng, max_teams=3)
            try:
                e = env.rate(groups, r)
            except FloatingPointError:
                continue
            g = batch.rate_many([groups], [r], env=env)[0]
            for r1, r2 in zip(flatten(e), flatten(g)):
                assert abs(float(r1.mu) - r2.mu) < 1e-8
                assert abs(float(r1.sigma) - r2.sigma) < 1e-8
    finally:
        mpmath.mp.dps = 15


def test_quality_many_matches_quality():
    env = TrueSkill()
    rng = random.Random(4)
    matches, weights = [], []
    for __ in range(60):
        groups, __, w = random_match(rng, max_teams=4)
        matches.append(groups)
        weights.append([tuple(x or 0.5 for x in g) for g in w])
    got = batch.quality_many(matches, weights, env=env)
    for m, w, q in zip(matches, weights, got):
        assert abs(env.quality(m, w) - q) < 1e-12


def test_big_upsets_stay_finite():
    mpmath = pytest.importorskip('mpmath')
    mpmath.mp.dps = 50
    try:
        env = TrueSkill(backend='mpmath')
        for winner, loser in [((-323.263, 2.965), (-48.441, 2.190)),
                              ((0, 1), (300, 1))]:
            groups = [(Rating(*winner),), (Rating(*loser),)]
            with pytest.raises(FloatingPointError):
                TrueSkill().rate(groups)
            (expected,), __ = env.rate(groups)
            (got,), __ = batch.rate_many([groups], env=env)[0]
            assert abs(float(expected.mu) - got.mu) < 1e-8
            assert abs(float(expected.sigma) - got.sigma) < 1e-8
    finally:
        mpmath.mp.dps = 15


def test_v_w_against_mpmath():
    mpmath = pytest.importorskip('mpmath')
    mpmath.mp.dps = 40
    try:
        for t in np.linspace(-60, 10, 71):
            x = mpmath.mpf(t) - mpmath.mpf(0.5)
            v = mpmath.npdf(x) / mpmath.ncdf(x)
            w = v * (v + x)
            assert abs(batch.v_win(np.array([t]), 0.5)[0] / float(v) - 1) \
                < 1e-12
            assert abs(batch.w_win(np.array([t]), 0.5)[0] / float(w) - 1) \
                < 1e-12
        for t in np.linspace(-30, 30, 61):
            s = abs(mpmath.mpf(t))
            a, b = 0.7 - s, -0.7 - s
            den = mpmath.ncdf(a) - mpmath.ncdf(b)
            v = (mpmath.npdf(b) - mpmath.npdf(a)) / den
            w = v * v + (a * mpmath.npdf(a) - b * mpmath.npdf(b)) / den
            v = -v if t < 0 else v
            got_v = batch.v_draw(np.array([t]), 0.7)[0]
            got_w = batch.w_draw(np.array([t]), 0.7)[0]
            assert abs(got_v - float(v)) <= 1e-11 * max(1, abs(float(v)))
            assert abs(got_w / float(w) - 1) < 1e-11
    finally:
        mpmath.mp.dps = 15


def test_erfcx_fallback():
    special = pytest.importorskip('scipy.special')
    x = np.concatenate([np.linspace(-26, 26, 2001), np.logspace(0, 8, 200)])
    expected = special.erfcx(x)
    got = batch._erfcx_fallback(x)
    assert np.max(np.abs(got - expected) / expected) < 1e-13


def random_history(seed, players=30, games=300):
    rng = random.Random(seed)
    names = ['p%d' % i for i in range(players)]
    out = []
    for __ in range(games):
        T, k = rng.choice([2, 2, 3]), rng.choice([1, 2])
        ps = rng.sample(names, T * k)
        out.append(([ps[i * k:(i + 1) * k] for i in range(T)],
                    [rng.randint(0, T - 1) for __ in range(T)]))
    return out


def sequential(env, games):
    current = {}
    for teams, ranks in games:
        groups = [tuple(current.get(p) or env.create_rating() for p in team)
                  for team in teams]
        for team, new in zip(teams, env.rate(groups, ranks)):
            current.update(zip(team, new))
    return current


@pytest.mark.skipif(not precise_backends, reason='needs scipy or mpmath')
def test_rate_sequence_matches_rate():
    env = TrueSkill(backend=precise_backends[0])
    games = random_history(5)
    expected = sequential(env, games)
    got = batch.rate_sequence([g for g, __ in games], [r for __, r in games],
                              env=env)
    for p in expected:
        assert abs(expected[p].mu - got[p].mu) < 1e-9
        assert abs(expected[p].sigma - got[p].sigma) < 1e-9


@pytest.mark.skipif(not precise_backends, reason='needs scipy or mpmath')
def test_history_forward_is_the_filter():
    env = TrueSkill(backend=precise_backends[0])
    games = random_history(6)
    h = History(env)
    for teams, ranks in games[:200]:
        h.add_game(teams, ranks)
    h.forward()
    for teams, ranks in games[200:]:  # online: only new matches
        h.add_game(teams, ranks)
    h.forward()
    expected = sequential(env, games)
    got = h.ratings()
    for p in expected:
        assert abs(expected[p].mu - got[p].mu) < 1e-9
        assert abs(expected[p].sigma - got[p].sigma) < 1e-9


def test_history_smooth_and_storage():
    env = TrueSkill()
    h = History(env)
    for teams, ranks in random_history(7):
        h.add_game(teams, ranks)
    h.forward()
    filtered = h.posterior()
    sweeps = h.smooth(tol=1e-3)
    assert sweeps < 50
    smoothed = h.posterior()
    # smoothing moves the past (backward messages) ...
    assert np.max(np.abs(filtered[0] - smoothed[0])) > 0.1
    # ... and shrinks uncertainty: every row now sees the whole history
    assert np.all(smoothed[1] <= filtered[1] + 1e-12)
    conn = sqlite3.connect(':memory:')
    h.save(conn)
    sql = np.array(conn.execute(
        'SELECT mu, sigma FROM skills ORDER BY row_id').fetchall())
    assert np.allclose(sql[:, 0], smoothed[0])
    assert np.allclose(sql[:, 1], smoothed[1])
    loaded = History.load(conn, env)
    assert np.array_equal(loaded.msg, h.msg)
    assert loaded.ratings() == h.ratings()
    # an appended match after loading is an online update
    loaded.add_game([['p1'], ['p2']])
    loaded.forward()
    assert loaded.ratings()['p1'].mu > h.ratings()['p1'].mu
