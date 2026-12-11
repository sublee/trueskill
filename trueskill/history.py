# -*- coding: utf-8 -*-
"""
   trueskill.history
   ~~~~~~~~~~~~~~~~~

   A persisted TrueSkill factor graph over the whole match history, smoothed
   forward and backward in time like "TrueSkill Through Time" (Dangauthier,
   Herbrich, Minka and Graepel, NIPS 2007).

   :meth:`TrueSkill.rate` is the filter of the original paper (Herbrich,
   Minka and Graepel, NIPS 2006): the posterior of a match is the prior of
   the next one and the factor graph of the match is dropped.  Information
   then only flows forward in time.  Keeping the graph lets later matches
   correct the estimates of earlier ones.

   Storage
   -------

   The graph is stored as flat rows, so it maps onto database tables
   directly.  There is one *appearance* row per player per match.  A row
   holds three Gaussian messages to that skill variable, in natural
   parameters ``(pi, tau)``:

   - ``lik``: from the match (its likelihood).  This is the only state EP
     needs.  It is what TTT stores as the "upward message".
   - ``fwd``: from the player's previous appearance, through the dynamics
     factor (or the prior for the first appearance).
   - ``bwd``: from the player's next appearance (``(0, 0)`` for the last).

   ``fwd`` and ``bwd`` can be rebuilt from ``lik`` with one pass over each
   player's chain; they are cached to make incremental updates cheap.

   Natural parameters make every product of messages a sum, so the
   posterior of a row is ``pi = fwd_pi + lik_pi + bwd_pi`` and
   ``tau = fwd_tau + lik_tau + bwd_tau``: a plain SQL expression.  A neutral
   message is ``(0, 0)``, never an infinity.

   The messages inside a match (team performances, differences and
   truncations) are not stored: given the cavity of each player
   (``fwd * bwd``) the match subgraph is recomputed from scratch, which is
   how TTT treats a game ("dividing out the earlier upward message").

"""
from __future__ import absolute_import, division

import numpy as np

from .batch import DELTA, rate_arrays, schedule_waves


__all__ = ['History']


SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    player_id INTEGER PRIMARY KEY,
    key,
    mu0 REAL NOT NULL,
    sigma0 REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS games (
    game_id INTEGER PRIMARY KEY,
    n_teams INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS teams (
    game_id INTEGER NOT NULL,
    team INTEGER NOT NULL,
    rank REAL NOT NULL,
    PRIMARY KEY (game_id, team)
);
CREATE TABLE IF NOT EXISTS appearances (
    row_id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL,
    team INTEGER NOT NULL,
    slot INTEGER NOT NULL,
    player_id INTEGER NOT NULL,
    weight REAL NOT NULL,
    lik_pi REAL NOT NULL, lik_tau REAL NOT NULL,
    fwd_pi REAL NOT NULL, fwd_tau REAL NOT NULL,
    bwd_pi REAL NOT NULL, bwd_tau REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS appearances_chain
    ON appearances (player_id, game_id);
CREATE VIEW IF NOT EXISTS skills AS
    SELECT row_id, game_id, player_id,
           (fwd_tau + lik_tau + bwd_tau) / (fwd_pi + lik_pi + bwd_pi) AS mu,
           1.0 / sqrt(fwd_pi + lik_pi + bwd_pi) AS sigma
      FROM appearances;
"""


def _convolve(pi, tau, var):
    """Passes a message through the dynamics factor ``N(s'; s, var)``."""
    proper = pi > 0
    safe = np.where(proper, pi, 1.)
    new_pi = np.where(proper, 1. / (1. / safe + var), 0.)
    new_tau = np.where(proper, new_pi * tau / safe, 0.)
    return new_pi, new_tau


class History(object):
    """A chronological match history with its whole factor graph.

    ::

       h = History(env)
       h.add_game([['alice'], ['bob']])          # alice beats bob
       h.add_game([['bob'], ['carol']], [0, 0])  # bob draws with carol
       h.forward()   # the same ratings as TrueSkill.rate one match at a time
       h.smooth()    # forward/backward EP until the messages settle
       h.ratings()   # {'alice': Rating(...), ...}

    :param env: the :class:`TrueSkill` environment.  ``env.tau`` is the
                dynamics variance between two appearances of a player.
    """

    def __init__(self, env=None, min_delta=DELTA):
        if env is None:
            from . import global_env
            env = global_env()
        self.env = env
        self.min_delta = min_delta
        self.player_ids = {}
        self.player_keys = []
        self.mu0, self.sigma0 = [], []
        self.n_teams = []
        self.ranks = []        # per game, a list of ranks
        # appearance columns
        self.row_game, self.row_team, self.row_slot = [], [], []
        self.row_player, self.row_weight = [], []
        self.msg = np.zeros((0, 6))  # lik_pi lik_tau fwd_pi fwd_tau bwd_..
        self._compiled = None
        self._done = 0  # games already covered by forward()

    # -- building --------------------------------------------------------

    def add_player(self, key, rating=None):
        """Registers a player with a prior.  :meth:`add_game` registers
        unknown players with ``env.create_rating()``.
        """
        if key in self.player_ids:
            raise ValueError('%r is already registered' % (key,))
        rating = rating or self.env.create_rating()
        self.player_ids[key] = len(self.player_keys)
        self.player_keys.append(key)
        self.mu0.append(float(rating.mu))
        self.sigma0.append(float(rating.sigma))

    def add_game(self, teams, ranks=None, weights=None):
        """Appends a match.  Matches must be added in chronological order.

        :param teams: a list of teams, each a list of player keys.
        :param ranks: lower is better, equal ranks draw.  Defaults to the
                      order of ``teams``.
        :param weights: partial play weights shaped like ``teams``.
        """
        if len(teams) < 2 or not all(teams):
            raise ValueError('Need multiple non-empty teams')
        players = [p for team in teams for p in team]
        if len(set(players)) != len(players):
            raise ValueError('A player appears twice in one match')
        if ranks is None:
            ranks = list(range(len(teams)))
        if len(ranks) != len(teams):
            raise ValueError('Wrong ranks')
        game = len(self.n_teams)
        self.n_teams.append(len(teams))
        self.ranks.append([float(r) for r in ranks])
        for t, team in enumerate(teams):
            for s, key in enumerate(team):
                if key not in self.player_ids:
                    self.add_player(key)
                self.row_game.append(game)
                self.row_team.append(t)
                self.row_slot.append(s)
                self.row_player.append(self.player_ids[key])
                w = 1. if weights is None else float(weights[t][s])
                self.row_weight.append(w)
        new = len(self.row_game) - self.msg.shape[0]
        self.msg = np.vstack([self.msg, np.zeros((new, 6))])
        self._compiled = None
        return game

    # -- graph structure ---------------------------------------------------

    def _compile(self):
        if self._compiled is not None:
            return self._compiled
        game = np.asarray(self.row_game, dtype=int)
        player = np.asarray(self.row_player, dtype=int)
        n = len(game)
        # each player's chain: rows ordered by game
        order = np.lexsort((game, player))
        prev = np.full(n, -1)
        nxt = np.full(n, -1)
        same = player[order][1:] == player[order][:-1]
        prev[order[1:][same]] = order[:-1][same]
        nxt[order[:-1][same]] = order[1:][same]
        # waves: games of one wave share no player
        rows_of_game = [[] for __ in self.n_teams]
        for r, g in enumerate(self.row_game):
            rows_of_game[g].append(r)
        team_lists = []
        for g, rows in enumerate(rows_of_game):
            teams = [[] for __ in range(self.n_teams[g])]
            for r in rows:
                teams[self.row_team[r]].append(self.row_player[r])
            team_lists.append(teams)
        waves = schedule_waves(team_lists)
        buckets = {}
        for g, wave in enumerate(waves):
            buckets.setdefault((wave, self.n_teams[g]), []).append(g)
        compiled = []
        for (wave, T), games in sorted(buckets.items()):
            P = max(len(team) for g in games for team in team_lists[g])
            G = len(games)
            idx = np.zeros((G, T, P), dtype=int)
            mask = np.zeros((G, T, P), dtype=bool)
            for i, g in enumerate(games):
                for r in rows_of_game[g]:
                    t, s = self.row_team[r], self.row_slot[r]
                    idx[i, t, s] = r
                    mask[i, t, s] = True
            ranks = np.array([self.ranks[g] for g in games])
            compiled.append((wave, np.array(games), idx, mask, ranks))
        self._compiled = (prev, nxt, compiled)
        return self._compiled

    # -- message passing ---------------------------------------------------

    def _prior(self, rows):
        player = np.asarray(self.row_player)[rows]
        mu0 = np.asarray(self.mu0)[player]
        var0 = np.asarray(self.sigma0)[player] ** 2 + self.env.tau ** 2
        return 1. / var0, mu0 / var0

    def _update_fwd(self, rows, prev):
        m = self.msg
        p = prev[rows]
        first = p < 0
        pi, tau = self._prior(rows)
        q = np.where(first, 0, p)
        cpi, ctau = _convolve(m[q, 2] + m[q, 0], m[q, 3] + m[q, 1],
                              self.env.tau ** 2)
        m[rows, 2] = np.where(first, pi, cpi)
        m[rows, 3] = np.where(first, tau, ctau)

    def _update_bwd(self, rows, nxt):
        m = self.msg
        q = nxt[rows]
        last = q < 0
        q = np.where(last, 0, q)
        cpi, ctau = _convolve(m[q, 0] + m[q, 4], m[q, 1] + m[q, 5],
                              self.env.tau ** 2)
        m[rows, 4] = np.where(last, 0., cpi)
        m[rows, 5] = np.where(last, 0., ctau)

    def _update_games(self, idx, mask, ranks):
        """Recomputes the ``lik`` messages of a bucket of matches from
        their cavities ``fwd * bwd``.  Returns the largest change of a
        posterior mean.
        """
        m = self.msg
        rows = idx[mask]
        cav_pi = np.zeros(idx.shape)
        cav_tau = np.zeros(idx.shape)
        cav_pi[mask] = m[rows, 2] + m[rows, 4]
        cav_tau[mask] = m[rows, 3] + m[rows, 5]
        safe = np.where(mask, cav_pi, 1.)
        mu = np.where(mask, cav_tau / safe, 0.)
        sigma = 1. / np.sqrt(safe)
        weights = np.zeros(idx.shape)
        weights[mask] = np.asarray(self.row_weight)[rows]
        old_mu = (m[rows, 1] + cav_tau[mask]) / (m[rows, 0] + cav_pi[mask])
        __, __, info = rate_arrays(mu, sigma, ranks, weights, mask, self.env,
                                   self.min_delta, dynamics=False,
                                   return_info=True)
        m[rows, 0] = info['lik_pi'][mask]
        m[rows, 1] = info['lik_tau'][mask]
        new_mu = (m[rows, 1] + cav_tau[mask]) / (m[rows, 0] + cav_pi[mask])
        return float(np.max(np.abs(new_mu - old_mu), initial=0.))

    def forward(self, since=None):
        """One forward pass.  The first pass over new matches is
        :meth:`TrueSkill.rate` applied one match at a time.

        :param since: the first match to visit.  Defaults to the matches
                      added since the last call (the online update).
        """
        prev, nxt, compiled = self._compile()
        if since is None:
            since = self._done
        change = 0.
        for wave, games, idx, mask, ranks in compiled:
            keep = games >= since
            if not keep.any():
                continue
            idx, mask, ranks = idx[keep], mask[keep], ranks[keep]
            self._update_fwd(idx[mask], prev)
            change = max(change, self._update_games(idx, mask, ranks))
        self._done = len(self.n_teams)
        return change

    def backward(self, since=0):
        """One backward pass: information flows from the future into the
        past.
        """
        prev, nxt, compiled = self._compile()
        change = 0.
        for wave, games, idx, mask, ranks in reversed(compiled):
            keep = games >= since
            if not keep.any():
                continue
            idx, mask, ranks = idx[keep], mask[keep], ranks[keep]
            self._update_bwd(idx[mask], nxt)
            change = max(change, self._update_games(idx, mask, ranks))
        return change

    def smooth(self, max_sweeps=50, tol=1e-3, since=0):
        """Runs forward and backward passes until no posterior mean moves
        more than ``tol``.

        :param since: smooth only the matches from this one on.  Messages
                      of earlier matches are kept as they are, which bounds
                      the work (and the rows to load from a database).
        :returns: the number of sweeps.
        """
        if self._done < len(self.n_teams):
            self.forward()
        for sweep in range(1, max_sweeps + 1):
            change = self.backward(since)
            change = max(change, self.forward(since))
            if change < tol:
                break
        return sweep

    # -- results -------------------------------------------------------------

    def posterior(self):
        """``(mu, sigma)`` arrays of every appearance row."""
        m = self.msg
        pi = m[:, 0] + m[:, 2] + m[:, 4]
        tau = m[:, 1] + m[:, 3] + m[:, 5]
        return tau / pi, 1. / np.sqrt(pi)

    def ratings(self):
        """The skill of every player at their last match."""
        from . import Rating
        mu, sigma = self.posterior()
        last = {}
        for r, p in enumerate(self.row_player):
            last[p] = r
        return dict((self.player_keys[p], Rating(float(mu[r]),
                                                 float(sigma[r])))
                    for p, r in last.items())

    def trajectory(self, key):
        """``[(game, Rating)]`` of a player across their matches."""
        from . import Rating
        mu, sigma = self.posterior()
        p = self.player_ids[key]
        return [(self.row_game[r], Rating(float(mu[r]), float(sigma[r])))
                for r in range(len(self.row_game)) if self.row_player[r] == p]

    # -- storage -------------------------------------------------------------

    def save(self, conn):
        """Writes the graph to a DB-API connection (sqlite3 tested).  The
        tables are replaced.
        """
        cur = conn.cursor()
        for table in ['appearances', 'teams', 'games', 'players']:
            cur.execute('DROP TABLE IF EXISTS %s' % table)
        cur.execute('DROP VIEW IF EXISTS skills')
        for statement in SCHEMA.split(';'):
            if statement.strip():
                cur.execute(statement)
        cur.executemany('INSERT INTO players VALUES (?, ?, ?, ?)',
                        [(i, k, m, s) for i, (k, m, s) in enumerate(
                            zip(self.player_keys, self.mu0, self.sigma0))])
        cur.executemany('INSERT INTO games VALUES (?, ?)',
                        list(enumerate(self.n_teams)))
        cur.executemany('INSERT INTO teams VALUES (?, ?, ?)',
                        [(g, t, r) for g, ranks in enumerate(self.ranks)
                         for t, r in enumerate(ranks)])
        rows = zip(range(len(self.row_game)), self.row_game, self.row_team,
                   self.row_slot, self.row_player, self.row_weight,
                   *[self.msg[:, c].tolist() for c in range(6)])
        cur.executemany('INSERT INTO appearances VALUES '
                        '(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', list(rows))
        cur.execute('CREATE TABLE IF NOT EXISTS history_meta '
                    '(name TEXT PRIMARY KEY, value)')
        cur.execute('INSERT OR REPLACE INTO history_meta VALUES (?, ?)',
                    ('forwarded_games', self._done))
        conn.commit()

    @classmethod
    def load(cls, conn, env=None, min_delta=DELTA):
        """Reads a graph written by :meth:`save`."""
        from . import Rating
        h = cls(env, min_delta)
        cur = conn.cursor()
        for pid, key, mu0, sigma0 in cur.execute(
                'SELECT * FROM players ORDER BY player_id'):
            h.add_player(key, Rating(mu0, sigma0))
        h.n_teams = [n for __, n in cur.execute(
            'SELECT * FROM games ORDER BY game_id')]
        h.ranks = [[] for __ in h.n_teams]
        for g, t, r in cur.execute(
                'SELECT * FROM teams ORDER BY game_id, team'):
            h.ranks[g].append(r)
        msg = []
        for row in cur.execute('SELECT * FROM appearances ORDER BY row_id'):
            h.row_game.append(row[1])
            h.row_team.append(row[2])
            h.row_slot.append(row[3])
            h.row_player.append(row[4])
            h.row_weight.append(row[5])
            msg.append(row[6:12])
        h.msg = np.array(msg, dtype=float).reshape(-1, 6)
        for (value,) in cur.execute("SELECT value FROM history_meta "
                                    "WHERE name = 'forwarded_games'"):
            h._done = int(value)
        return h
