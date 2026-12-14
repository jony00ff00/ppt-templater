"""The ranking models: a shared conditional-logit model over `score.FEATURES`, and per-template biases.

Shared model: P(variant | content) = softmax over the template's candidates of `w · features`.
`w` is fitted to every template's examples by gradient descent on the log-likelihood with an L2
pull towards `score.PRIOR`, so with little data it stays close to the hand-set judgement. Each weight
keeps the sign of its prior (a penalty never becomes a reward), so the weights stay readable ("an empty image slot costs 3.1"). Deterministic: fixed steps, no sampling.

Per-template model: one bias per variant, fitted with `w` fixed, only once the template has at
least `MIN_EXAMPLES` examples and `MIN_PER_VARIANT` for every variant that has any.
"""

from __future__ import annotations

import numpy as np

from pptt.fit.score import FEATURES, PRIOR

LAMBDA = 2.0          # pull towards the prior
BIAS_LAMBDA = 2.0
STEPS = 300
MIN_EXAMPLES = 30
MIN_PER_VARIANT = 3


Row = tuple[np.ndarray, int, list[str]]     # (candidates x features, index of the chosen one, candidate ids)


def _softmax(s: np.ndarray) -> np.ndarray:
    s = s - s.max()
    e = np.exp(s)
    return e / e.sum()


def _nll_grad(w: np.ndarray, rows: list[Row], bias: dict[str, float] | None = None) -> tuple[float, np.ndarray]:
    loss = 0.0
    g = np.zeros_like(w)
    for X, y, ids in rows:
        b = np.array([(bias or {}).get(i, 0.0) for i in ids])
        p = _softmax(X @ w + b)
        loss -= float(np.log(p[y] + 1e-12))
        g -= X[y] - p @ X
    return loss, g


def train_shared(rows: list[Row], prior: dict[str, float] | None = None) -> dict[str, float]:
    prior = prior or PRIOR
    w0 = np.array([prior[k] for k in FEATURES], dtype=float)
    if not rows:
        return dict(prior)
    w = w0.copy()
    scale = np.maximum(1.0, np.abs(np.concatenate([X for X, _, _ in rows])).max(axis=0))
    lr = 1.0 / (len(rows) + LAMBDA)
    for _ in range(STEPS):
        _, g = _nll_grad(w, rows)
        g += 2 * LAMBDA * (w - w0)
        w -= lr * g / scale ** 2
        w = np.where(w0 < 0, np.minimum(w, 0.0), np.where(w0 > 0, np.maximum(w, 0.0), w))   # keep the sign
    return {k: round(float(v), 4) for k, v in zip(FEATURES, w)}


def eligible(counts: dict[str, int]) -> bool:
    return sum(counts.values()) >= MIN_EXAMPLES and all(n >= MIN_PER_VARIANT for n in counts.values() if n)


def train_bias(rows: list[Row], weights: dict[str, float]) -> dict[str, float]:
    w = np.array([weights[k] for k in FEATURES], dtype=float)
    ids = sorted({i for _, _, cand in rows for i in cand})
    b = {i: 0.0 for i in ids}
    lr = 1.0 / (len(rows) + BIAS_LAMBDA)
    for _ in range(STEPS):
        grad = {i: 2 * BIAS_LAMBDA * b[i] for i in ids}
        for X, y, cand in rows:
            p = _softmax(X @ w + np.array([b[i] for i in cand]))
            for j, i in enumerate(cand):
                grad[i] += p[j] - (1.0 if j == y else 0.0)
        for i in ids:
            b[i] -= lr * grad[i]
    return {i: round(v, 4) for i, v in b.items() if abs(v) >= 1e-4}
