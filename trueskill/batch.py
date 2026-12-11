# -*- coding: utf-8 -*-
"""
   trueskill.batch
   ~~~~~~~~~~~~~~~

   A vectorised (numpy) implementation of the TrueSkill message passing
   schedule.  Instead of building a graph of Python objects for every match,
   it keeps every message of the factor graph in arrays shaped
   ``(games, teams, players)`` and runs the schedule of Herbrich et al. (2006)
   on many independent matches at once.

   Pure Python is faster for one small match (a numpy call has a fixed cost
   of about a microsecond), so the speed-up comes from *batching*:

   - :func:`rate_arrays`, :func:`quality_arrays`: the core, on padded arrays.
   - :func:`rate_many`, :func:`quality_many`: the same as calling
     :meth:`TrueSkill.rate` / :meth:`TrueSkill.quality` on each match of a
     list, where every match uses the given ratings (independent matches).
   - :func:`rate_sequence`: replays a chronological stream of matches between
     identified players.  Matches that share no player are rated together, so
     the result is the same as calling :meth:`TrueSkill.rate` match by match.

   The truncation functions ``V`` and ``W`` are evaluated with the scaled
   complementary error function ``erfcx``, so they stay finite where the
   pure Python version raises :exc:`FloatingPointError` (big upsets).

   Requires numpy.  scipy is used for ``erfcx`` when it is installed.

"""
from __future__ import absolute_import, division

import math

import numpy as np

try:
    from scipy.special import erfcx as _scipy_erfcx
except ImportError:  # pragma: no cover - depends on the environment
    _scipy_erfcx = None


__all__ = ['rate_arrays', 'quality_arrays', 'rate_many', 'quality_many',
           'rate_sequence', 'pack', 'v_win', 'w_win', 'v_draw', 'w_draw',
           'erfcx']


DELTA = 0.0001
SQRT2 = math.sqrt(2.)
SQRT_2_OVER_PI = math.sqrt(2. / math.pi)
#: Above this ``x``, ``erfcx(x)`` and ``v + t`` come from a continued
#: fraction, which avoids the cancellation in ``v + t`` for big upsets.
_CF_THRESHOLD = 4.
_CF_TERMS = 80


# ---------------------------------------------------------------------------
# special functions
# ---------------------------------------------------------------------------

def _cf_tail(x):
    """Returns ``h`` such that ``erfcx(x) = 1 / (sqrt(pi) * (x + h))``.

    It is the tail of the Laplace continued fraction of ``erfc``.  It is
    accurate to the last digit for ``x >= 4``.
    """
    r = np.zeros_like(x)
    for n in range(_CF_TERMS, 0, -1):
        r = (n / 2.) / (x + r)
    return r


_math_erfc = np.frompyfunc(math.erfc, 1, 1)


def _erfcx_fallback(x):
    x = np.asarray(x, dtype=float)
    out = np.empty_like(x)
    big = x >= _CF_THRESHOLD
    if big.any():
        xb = x[big]
        out[big] = 1. / (math.sqrt(math.pi) * (xb + _cf_tail(xb)))
    small = ~big
    if small.any():
        xs = x[small]
        with np.errstate(over='ignore'):
            out[small] = np.exp(xs * xs) * _math_erfc(xs).astype(float)
    return out


def erfcx(x):
    """The scaled complementary error function ``exp(x**2) * erfc(x)``."""
    if _scipy_erfcx is not None:
        return _scipy_erfcx(x)
    return _erfcx_fallback(x)


def _ndtr(x):
    """The standard normal cdf."""
    x = np.asarray(x, dtype=float)
    # erfcx(-|x| / sqrt(2)) * exp(-x**2 / 2) would be inf * 0 for a big |x|
    tail = 0.5 * erfcx(np.abs(x) / SQRT2) * np.exp(-0.5 * x * x)
    return np.where(x < 0, tail, 1. - tail)


def _npdf(x):
    return np.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def _win_vw(t, eps):
    """``V`` and ``W`` for a win: the truncation ``d > eps``."""
    t = np.asarray(t, dtype=float)
    u = t - eps
    x = -u / SQRT2
    v = np.empty_like(u)
    v_plus_u = np.empty_like(u)
    big = x >= _CF_THRESHOLD
    if big.any():
        h = _cf_tail(x[big])
        v[big] = SQRT2 * (x[big] + h)
        v_plus_u[big] = SQRT2 * h  # no cancellation
    small = ~big
    if small.any():
        with np.errstate(over='ignore'):
            vs = SQRT_2_OVER_PI / erfcx(x[small])
        v[small] = vs
        v_plus_u[small] = vs + u[small]
    w = v * v_plus_u
    return v, w


def v_win(t, eps):
    """The vectorised version of :meth:`TrueSkill.v_win`."""
    return _win_vw(t, eps)[0]


def w_win(t, eps):
    """The vectorised version of :meth:`TrueSkill.w_win`."""
    return _win_vw(t, eps)[1]


def _draw_vw(t, eps):
    """``V`` and ``W`` for a draw: the truncation ``|d| <= eps``."""
    t = np.asarray(t, dtype=float)
    eps = np.broadcast_to(np.asarray(eps, dtype=float), t.shape)
    s = np.abs(t)
    a, b = eps - s, -eps - s
    v = np.empty_like(s)
    m = np.empty_like(s)  # (a pdf(a) - b pdf(b)) / (cdf(a) - cdf(b))
    tail = a < 0
    if tail.any():
        # Both bounds are below zero.  Factor exp(-a**2 / 2) out of the
        # numerator and the denominator so that nothing underflows.
        at, bt, et, st = a[tail], b[tail], eps[tail], s[tail]
        e = np.exp(-2. * et * st)  # exp(-(b**2 - a**2) / 2)
        denom = erfcx(-at / SQRT2) - e * erfcx(-bt / SQRT2)
        v[tail] = SQRT_2_OVER_PI * np.expm1(-2. * et * st) / denom
        m[tail] = SQRT_2_OVER_PI * (at - bt * e) / denom
    body = ~tail
    if body.any():
        ab, bb = a[body], b[body]
        denom = _ndtr(ab) - _ndtr(bb)
        v[body] = (_npdf(bb) - _npdf(ab)) / denom
        m[body] = (ab * _npdf(ab) - bb * _npdf(bb)) / denom
    w = v * v + m
    v = np.where(t < 0, -v, v)
    return v, w


def v_draw(t, eps):
    """The vectorised version of :meth:`TrueSkill.v_draw`."""
    return _draw_vw(t, eps)[0]


def w_draw(t, eps):
    """The vectorised version of :meth:`TrueSkill.w_draw`."""
    return _draw_vw(t, eps)[1]


# ---------------------------------------------------------------------------
# Gaussian messages in natural parameters (pi, tau)
# ---------------------------------------------------------------------------
#
# Every message is a pair of arrays ``(pi, tau)``: precision and precision
# adjusted mean.  The product of two messages is the sum of their parameters
# and a neutral message is ``(0, 0)``.  These are the same conventions as
# :class:`trueskill.mathematics.Gaussian`.

def _mean(pi, tau):
    with np.errstate(divide='ignore', invalid='ignore'):
        return np.where(pi != 0, tau / np.where(pi != 0, pi, 1.), 0.)


def _sum_message(terms):
    """The message a sum factor ``y = sum(c * x)`` sends to ``y``.

    ``terms`` is a list of ``(coeff, pi, tau)`` describing the messages the
    factor receives from each ``x``.  It follows
    :meth:`trueskill.factorgraph.SumFactor.update`: an improper input makes
    the output improper.
    """
    mu = 0.
    var = 0.
    improper = False
    for c, pi, tau in terms:
        mu = mu + c * _mean(pi, tau)
        with np.errstate(divide='ignore'):
            var = var + (c * c) / np.where(pi != 0, pi, 0.)
        improper = improper | (pi == 0)
    with np.errstate(divide='ignore'):
        pi = np.where(improper, 0., 1. / var)
    return pi, pi * mu


def _delta(old_pi, old_tau, new_pi, new_tau):
    """:meth:`trueskill.factorgraph.Variable.delta`, vectorised."""
    pi_delta = np.abs(old_pi - new_pi)
    d = np.maximum(np.abs(old_tau - new_tau), np.sqrt(pi_delta))
    return np.where(np.isinf(pi_delta), 0., d)


# ---------------------------------------------------------------------------
# core
# ---------------------------------------------------------------------------

def _excluded_sums(x):
    """For each ``i`` along the last axis, the sum of ``x`` without ``x[i]``.

    Prefix and suffix sums avoid ``total - x[i]``, which loses precision
    when one term dominates.
    """
    zeros = np.zeros(x.shape[:-1] + (1,))
    prefix = np.concatenate([zeros, np.cumsum(x, axis=-1)[..., :-1]], axis=-1)
    suffix = np.concatenate(
        [np.cumsum(x[..., ::-1], axis=-1)[..., ::-1][..., 1:], zeros], axis=-1)
    return prefix + suffix


def _run_sorted(prior_pi, prior_tau, weights, eps, tie, beta, min_delta,
                max_iter, draw_probability=None, env=None, sizes=None):
    """Runs the schedule of Figure 1 of the paper on games whose teams are
    already sorted by rank.

    :param prior_pi, prior_tau: ``(G, T, P)`` messages from the prior factors
        to the skills (dynamics included).
    :param weights: ``(G, T, P)``.  0 marks a padding slot.
    :param eps: ``(G, T - 1)`` draw margins, or ``None`` when
        ``draw_probability`` is callable.
    :param tie: ``(G, T - 1)`` booleans.
    :returns: ``(pi, tau, iterations, delta)``: the ``(G, T, P)`` messages
        from the likelihood factors to the skills, the number of schedule
        iterations every game ran and the last delta of every game.
    """
    G, T, P = prior_pi.shape
    n = T - 1
    beta2 = beta * beta
    real = weights != 0
    w = np.where(real, weights, 0.)

    # light arrows, top to bottom: prior -> skill -> performance -> team
    a = 1. / (1. + beta2 * prior_pi)
    perf_pi = a * prior_pi
    perf_mu = _mean(prior_pi, prior_tau)
    perf_var = np.where(real, 1. / perf_pi, 0.)
    team_mu = np.sum(w * perf_mu, axis=-1)
    team_var = np.sum(w * w * perf_var, axis=-1)
    A_pi = 1. / team_var
    A_tau = A_pi * team_mu

    if eps is None:
        # dynamic draw probability: it reads the team performances.
        eps = np.empty((G, n))
        team_sigma = np.sqrt(team_var)
        from . import Rating, calc_draw_margin
        for g in range(G):
            for k in range(n):
                r1 = Rating(team_mu[g, k], team_sigma[g, k])
                r2 = Rating(team_mu[g, k + 1], team_sigma[g, k + 1])
                p = draw_probability(r1, r2, env)
                eps[g, k] = calc_draw_margin(p, sizes[g, k], env)

    # messages around the team difference chain, all neutral at first
    zeros = np.zeros((G, n))
    L_pi, L_tau = zeros.copy(), zeros.copy()  # diff factor k -> t_k
    R_pi, R_tau = zeros.copy(), zeros.copy()  # diff factor k -> t_(k+1)
    D_pi, D_tau = zeros.copy(), zeros.copy()  # diff factor k -> d_k
    U_pi, U_tau = zeros.copy(), zeros.copy()  # truncate factor k -> d_k

    def left_in(k):
        # the message t_k sends to diff factor k
        pi, tau = A_pi[:, k], A_tau[:, k]
        if k > 0:
            pi, tau = pi + R_pi[:, k - 1], tau + R_tau[:, k - 1]
        return pi, tau

    def right_in(k):
        # the message t_(k+1) sends to diff factor k
        pi, tau = A_pi[:, k + 1], A_tau[:, k + 1]
        if k + 1 < n:
            pi, tau = pi + L_pi[:, k + 1], tau + L_tau[:, k + 1]
        return pi, tau

    def commit(dst_pi, dst_tau, k, pi, tau, active):
        dst_pi[:, k] = np.where(active, pi, dst_pi[:, k])
        dst_tau[:, k] = np.where(active, tau, dst_tau[:, k])

    def down(k, active):
        lp, lt = left_in(k)
        rp, rt = right_in(k)
        pi, tau = _sum_message([(1., lp, lt), (-1., rp, rt)])
        commit(D_pi, D_tau, k, pi, tau, active)

    def truncate(k, active):
        c_pi, c_tau = D_pi[:, k], D_tau[:, k]
        old_pi, old_tau = c_pi + U_pi[:, k], c_tau + U_tau[:, k]
        with np.errstate(all='ignore'):
            sqrt_pi = np.sqrt(c_pi)
            t, e = c_tau / sqrt_pi, eps[:, k] * sqrt_pi
            v = np.empty(G)
            w_ = np.empty(G)
            ties = tie[:, k]
            if ties.any():
                v[ties], w_[ties] = _draw_vw(t[ties], e[ties])
            if (~ties).any():
                v[~ties], w_[~ties] = _win_vw(t[~ties], e[~ties])
            denom = 1. - w_
            new_pi = c_pi / denom
            new_tau = (c_tau + sqrt_pi * v) / denom
        commit(U_pi, U_tau, k, new_pi - c_pi, new_tau - c_tau, active)
        return _delta(old_pi, old_tau, new_pi, new_tau)

    def up_left(k, active):
        rp, rt = right_in(k)
        pi, tau = _sum_message([(1., U_pi[:, k], U_tau[:, k]), (1., rp, rt)])
        commit(L_pi, L_tau, k, pi, tau, active)

    def up_right(k, active):
        lp, lt = left_in(k)
        pi, tau = _sum_message([(1., lp, lt),
                                (-1., U_pi[:, k], U_tau[:, k])])
        commit(R_pi, R_tau, k, pi, tau, active)

    # arrows #1, #2, #3 ...: iterate over the chain until it settles
    active = np.ones(G, dtype=bool)
    iterations = np.zeros(G, dtype=int)
    delta = np.full(G, np.inf)
    for __ in range(max_iter):
        if not active.any():
            break
        if n == 1:
            down(0, active)
            d = truncate(0, active)
        else:
            d = np.zeros(G)
            for k in range(n - 1):
                down(k, active)
                d = np.maximum(d, truncate(k, active))
                up_right(k, active)
            for k in range(n - 1, 0, -1):
                down(k, active)
                d = np.maximum(d, truncate(k, active))
                up_left(k, active)
        delta = np.where(active, d, delta)
        iterations += active
        active = active & ~(d <= min_delta)
    all_games = np.ones(G, dtype=bool)
    up_left(0, all_games)
    up_right(n - 1, all_games)

    # dark arrows, bottom to top: team -> performance -> skill
    B_pi = np.zeros((G, T))
    B_tau = np.zeros((G, T))
    B_pi[:, :n] += L_pi
    B_tau[:, :n] += L_tau
    B_pi[:, 1:] += R_pi
    B_tau[:, 1:] += R_tau
    safe_w = np.where(real, w, 1.)
    others_mu = _excluded_sums(w * perf_mu)
    others_var = _excluded_sums(w * w * perf_var)
    S_var = (1. / B_pi[..., None] + others_var) / (safe_w * safe_w)
    S_mu = (_mean(B_pi, B_tau)[..., None] - others_mu) / safe_w
    S_pi = 1. / S_var
    a = 1. / (1. + beta2 * S_pi)
    lik_pi = np.where(real, a * S_pi, 0.)
    lik_tau = np.where(real, a * S_pi * S_mu, 0.)
    return lik_pi, lik_tau, iterations, delta


def _draw_margins(env, sizes):
    """Draw margins of a static draw probability, one per team pair."""
    c = env.ppf((env.draw_probability + 1) / 2.)
    return float(c) * np.sqrt(sizes) * env.beta


def rate_arrays(mu, sigma, ranks, weights=None, mask=None, env=None,
                min_delta=DELTA, max_iter=10, dynamics=True,
                return_info=False):
    """Rates ``G`` independent matches of ``T`` teams at once.

    Teams have up to ``P`` players.  ``mask`` marks the slots of a smaller
    team that are padding.

    :param mu: ``(G, T, P)`` means.
    :param sigma: ``(G, T, P)`` standard deviations.  Use any positive value
                  for a padding slot.
    :param ranks: ``(G, T)`` ranks.  Lower is better; equal ranks draw.
    :param weights: ``(G, T, P)`` partial play weights.  Defaults to 1.
                    They are clipped to ``min_delta`` like
                    :meth:`TrueSkill.rate` does.
    :param mask: ``(G, T, P)`` booleans, ``False`` for a padding slot.
                 Defaults to all ``True``.
    :param env: the :class:`TrueSkill` environment.  Defaults to the global
                one.
    :param max_iter: the limit of schedule iterations.  10 is the limit of
                     :meth:`TrueSkill.rate`.
    :param dynamics: whether to add ``env.tau ** 2`` to the prior variance,
                     like :meth:`TrueSkill.rate`.
    :param return_info: whether to return the messages too.
    :returns: ``(mu, sigma)`` of the posteriors, as ``(G, T, P)`` arrays.
              With ``return_info``, a third value: a dict holding ``lik_pi``
              and ``lik_tau`` (the messages from the game to each skill,
              which is what a persisted factor graph stores), ``iterations``
              and ``delta``.
    """
    if env is None:
        from . import global_env
        env = global_env()
    if min_delta <= 0:
        raise ValueError('min_delta must be greater than 0')
    mu = np.asarray(mu, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    if mu.ndim != 3 or mu.shape != sigma.shape:
        raise ValueError('mu and sigma must be (games, teams, players)')
    G, T, P = mu.shape
    if T < 2:
        raise ValueError('Need multiple rating groups')
    ranks = np.asarray(ranks)
    if ranks.shape != (G, T):
        raise ValueError('Wrong ranks')
    if weights is None:
        weights = np.ones_like(mu)
    weights = np.asarray(weights, dtype=float)
    if mask is None:
        real = np.ones(mu.shape, dtype=bool)
    else:
        real = np.asarray(mask, dtype=bool)
    if not real.any(axis=-1).all():
        raise ValueError('Each group must contain multiple ratings')
    weights = np.where(real, np.maximum(min_delta, weights), 0.)

    # sort the teams of every game by rank, keeping the order of ties
    order = np.argsort(ranks, axis=1, kind='stable')
    gi = np.arange(G)[:, None]
    s_mu, s_sigma, s_w = mu[gi, order], sigma[gi, order], weights[gi, order]
    s_ranks = ranks[gi, order]
    tie = s_ranks[:, :-1] == s_ranks[:, 1:]
    team_n = (s_w != 0).sum(axis=-1)
    sizes = team_n[:, :-1] + team_n[:, 1:]

    var = s_sigma ** 2
    if dynamics:
        var = var + env.tau ** 2
    prior_pi = np.where(s_w != 0, 1. / var, 1.)
    prior_tau = np.where(s_w != 0, prior_pi * s_mu, 0.)

    if callable(env.draw_probability):
        eps = None
    else:
        eps = _draw_margins(env, sizes)
    lik_pi, lik_tau, iterations, delta = _run_sorted(
        prior_pi, prior_tau, s_w, eps, tie, env.beta, min_delta, max_iter,
        env.draw_probability, env, sizes)

    # unsort
    inverse = np.argsort(order, axis=1)
    lik_pi, lik_tau = lik_pi[gi, inverse], lik_tau[gi, inverse]
    prior_pi, prior_tau = prior_pi[gi, inverse], prior_tau[gi, inverse]
    post_pi, post_tau = prior_pi + lik_pi, prior_tau + lik_tau
    new_mu = np.where(real, post_tau / post_pi, mu)
    new_sigma = np.where(real, 1. / np.sqrt(post_pi), sigma)
    if not return_info:
        return new_mu, new_sigma
    info = {'lik_pi': lik_pi, 'lik_tau': lik_tau,
            'iterations': iterations, 'delta': delta}
    return new_mu, new_sigma, info


def quality_arrays(mu, sigma, weights=None, mask=None, env=None):
    """Computes the match quality of ``G`` matches at once.

    The arguments follow :func:`rate_arrays`.  It is the same formula as
    :meth:`TrueSkill.quality`, with :mod:`numpy.linalg` in place of the pure
    Python matrix.

    :returns: a ``(G,)`` array.
    """
    if env is None:
        from . import global_env
        env = global_env()
    mu = np.asarray(mu, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    G, T, P = mu.shape
    if weights is None:
        weights = np.ones_like(mu)
    weights = np.asarray(weights, dtype=float)
    if mask is not None:
        weights = np.where(mask, weights, 0.)
    # A: (G, T*P, T-1).  Column k compares team k with team k + 1.
    A = np.zeros((G, T, P, T - 1))
    for k in range(T - 1):
        A[:, k, :, k] = weights[:, k]
        A[:, k + 1, :, k] = -weights[:, k + 1]
    A = A.reshape(G, T * P, T - 1)
    m = mu.reshape(G, T * P)
    var = (sigma ** 2).reshape(G, T * P)
    ata = env.beta ** 2 * np.einsum('gik,gil->gkl', A, A)
    atsa = np.einsum('gik,gi,gil->gkl', A, var, A)
    middle = ata + atsa
    start = np.einsum('gi,gik->gk', m, A)
    e_arg = -0.5 * np.einsum(
        'gk,gk->g', start, np.linalg.solve(middle, start[..., None])[..., 0])
    s_arg = np.linalg.det(ata) / np.linalg.det(middle)
    return np.exp(e_arg) * np.sqrt(s_arg)


# ---------------------------------------------------------------------------
# list based API
# ---------------------------------------------------------------------------

def pack(matches, weights=None, env=None):
    """Packs a list of matches into padded arrays.

    Matches are grouped by the number of teams.

    :param matches: a list of ``rating_groups``, as :meth:`TrueSkill.rate`
                    takes them (tuples or dicts of :class:`Rating`).
    :returns: a dict mapping the number of teams ``T`` to
              ``(indices, mu, sigma, weights, mask, keys)``: the positions
              of the matches in ``matches``, the ``(G, T, P)`` arrays and
              the dictionary keys of every match (or ``None``).
    """
    if env is None:
        from . import global_env
        env = global_env()
    if weights is None:
        weights = [None] * len(matches)
    buckets = {}
    for x, (groups, w) in enumerate(zip(matches, weights)):
        groups, keys = env.validate_rating_groups(groups)
        w = env.validate_weights(w, groups, keys)
        buckets.setdefault(len(groups), []).append((x, groups, w, keys))
    packed = {}
    for T, items in buckets.items():
        G = len(items)
        P = max(len(g) for __, groups, __, __ in items for g in groups)
        mu = np.zeros((G, T, P))
        sigma = np.ones((G, T, P))
        wts = np.zeros((G, T, P))
        mask = np.zeros((G, T, P), dtype=bool)
        indices, all_keys = [], []
        for g, (x, groups, w, keys) in enumerate(items):
            indices.append(x)
            all_keys.append(keys)
            for t, group in enumerate(groups):
                for p, rating in enumerate(group):
                    mu[g, t, p] = rating.mu
                    sigma[g, t, p] = rating.sigma
                    wts[g, t, p] = w[t][p]
                    mask[g, t, p] = True
        packed[T] = (indices, mu, sigma, wts, mask, all_keys)
    return packed


def rate_many(matches, ranks=None, weights=None, env=None, min_delta=DELTA,
              max_iter=10):
    """Rates a list of independent matches.  It returns what
    ``[env.rate(m, r, w) for m, r, w in zip(matches, ranks, weights)]``
    returns.
    """
    if env is None:
        from . import global_env
        env = global_env()
    from . import Rating
    if ranks is None:
        ranks = [None] * len(matches)
    results = [None] * len(matches)
    for T, (indices, mu, sigma, wts, mask, keys) in pack(matches, weights,
                                                         env).items():
        r = np.empty((len(indices), T))
        for g, x in enumerate(indices):
            r[g] = range(T) if ranks[x] is None else ranks[x]
        new_mu, new_sigma = rate_arrays(mu, sigma, r, wts, mask, env,
                                        min_delta, max_iter)
        for g, x in enumerate(indices):
            groups = []
            for t, group in enumerate(matches[x]):
                ratings = tuple(Rating(float(new_mu[g, t, p]),
                                       float(new_sigma[g, t, p]))
                                for p in range(len(group)))
                if keys[g] is not None:
                    groups.append(dict(zip(keys[g][t], ratings)))
                else:
                    groups.append(ratings)
            results[x] = groups
    return results


def quality_many(matches, weights=None, env=None):
    """Returns ``[env.quality(m, w) for m, w in zip(matches, weights)]`` as
    an array.
    """
    out = np.empty(len(matches))
    for T, (indices, mu, sigma, wts, mask, __) in pack(matches, weights,
                                                       env).items():
        out[indices] = quality_arrays(mu, sigma, wts, mask, env)
    return out


def schedule_waves(games):
    """Splits a chronological list of matches into waves.

    Matches in the same wave share no player, and every player meets their
    matches in chronological order.

    :param games: a list of team lists, each team a list of player ids.
    :returns: a list holding the wave number of every match.
    """
    last = {}
    waves = []
    for teams in games:
        players = [p for team in teams for p in team]
        if len(set(players)) != len(players):
            raise ValueError('A player appears twice in one match')
        wave = 1 + max(last.get(p, -1) for p in players)
        for p in players:
            last[p] = wave
        waves.append(wave)
    return waves


def rate_sequence(games, ranks=None, ratings=None, weights=None, env=None,
                  min_delta=DELTA, max_iter=10):
    """Replays a chronological stream of matches between identified players.

    The result is the same as rating the matches one by one with
    :meth:`TrueSkill.rate`, but matches without a common player run in the
    same numpy call.

    :param games: a list of matches.  A match is a list of teams and a team
                  is a list of hashable player ids.
    :param ranks: a list of rank lists.  Defaults to the order of the teams.
    :param ratings: a dict of the initial :class:`Rating` of players.  A
                    missing player starts at ``env.create_rating()``.
    :param weights: a list of ``(T, P)`` partial play weights, or ``None``.
    :returns: a dict mapping every player id to the last :class:`Rating`.
    """
    if env is None:
        from . import global_env
        env = global_env()
    from . import Rating
    ratings = dict(ratings or {})
    ids = {}
    for teams in games:
        for team in teams:
            for p in team:
                ids.setdefault(p, len(ids))
    state_mu = np.full(len(ids), float(env.mu))
    state_sigma = np.full(len(ids), float(env.sigma))
    for p, x in ids.items():
        if p in ratings:
            state_mu[x], state_sigma[x] = ratings[p].mu, ratings[p].sigma
    waves = schedule_waves(games)
    by_wave = {}
    for g, wave in enumerate(waves):
        by_wave.setdefault((wave, len(games[g])), []).append(g)
    for (wave, T), members in sorted(by_wave.items()):
        P = max(len(team) for g in members for team in games[g])
        G = len(members)
        idx = np.zeros((G, T, P), dtype=int)
        wts = np.zeros((G, T, P))
        r = np.empty((G, T))
        for i, g in enumerate(members):
            for t, team in enumerate(games[g]):
                idx[i, t, :len(team)] = [ids[p] for p in team]
                if weights is None or weights[g] is None:
                    wts[i, t, :len(team)] = 1.
                else:
                    wts[i, t, :len(team)] = weights[g][t]
            r[i] = range(T) if ranks is None or ranks[g] is None else ranks[g]
        real = np.zeros((G, T, P), dtype=bool)
        for i, g in enumerate(members):
            for t, team in enumerate(games[g]):
                real[i, t, :len(team)] = True
        new_mu, new_sigma = rate_arrays(state_mu[idx], state_sigma[idx], r,
                                        wts, real, env, min_delta, max_iter)
        state_mu[idx[real]] = new_mu[real]
        state_sigma[idx[real]] = new_sigma[real]
    return dict((p, Rating(float(state_mu[x]), float(state_sigma[x])))
                for p, x in ids.items())
