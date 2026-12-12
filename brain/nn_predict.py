"""Shared stdlib inference scaffold for the frozen MLP artifacts.

value_model.py and demand_model.py each carried a private copy of
this scaffold — finite checks, matrix validation, the relu+linear
forward pass. This module is the single home; it ships in the bundle
alongside the models and must stay pure stdlib.
"""
import math


def finite(v):
    return ((type(v) is int and v.bit_length() <= 53)
            or (type(v) is float and math.isfinite(v)))


MAX_HIDDEN = 64


def matrix(rows, height, width, name):
    if (not isinstance(rows, list) or len(rows) != height
            or any(not isinstance(row, list) or len(row) != width
                   or any(not finite(v) for v in row) for row in rows)):
        raise ValueError('invalid %s model matrix' % name)
    return rows


def linear(layer, inputs):
    return sum(w * x for w, x in zip(layer[1:], inputs)) + layer[0]


class Net:
    """Validated weight matrices + the shared forward pass.

    `n_feat` is the input width (bias is implicit — each row carries
    it as index 0); `n_heads` is the row count of `last` (value: one
    move-logit + len(taus) quantiles, demand: units + price).
    """

    def __init__(self, model, name, n_feat, n_heads):
        hidden = model['hidden']
        if type(hidden) is not int or not 1 <= hidden <= MAX_HIDDEN:
            raise ValueError('invalid %s model hidden size' % name)
        self.first = matrix(model['first'], hidden, n_feat + 1, name)
        self.last = matrix(model['last'], n_heads, hidden + 1, name)

    def hidden(self, x):
        """relu(W1 x + b) — one activation per hidden unit."""
        return [max(0., linear(layer, x)) for layer in self.first]

    def head(self, h, i):
        return linear(self.last[i], h)
