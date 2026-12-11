"""Stdlib+numpy trainer for the ml/ nets — the owned training path.

Reproduces the torch loops in models.py: same init (U(±1/√fan_in),
torch.nn.Linear's default), same Adam defaults (b1 .9, b2 .999,
eps 1e-8), same losses (BCE-with-logits + pinball on *sorted*
quantile heads; masked MSE). fit() takes a loss factory returning
(loss_scalar, dOut) per batch — the backward pass is closed-form
for a linear-ReLU-linear stack, so no autodiff is needed.

Depth beyond one hidden layer is supported for sweeps, but the
artifact contract (value_model.Predictor) exports exactly two
matrices — ship depth 1.
"""
import numpy as np


def _init(fan_in, fan_out, rng):
    """torch.nn.Linear default: kaiming_uniform(a=sqrt5) ==
    U(±1/√fan_in) for weight AND bias."""
    bound = 1.0 / np.sqrt(fan_in)
    w = rng.uniform(-bound, bound, (fan_out, fan_in))
    b = rng.uniform(-bound, bound, fan_out)
    return w.astype(np.float64), b.astype(np.float64)


class Net:
    def __init__(self, sizes, rng, n_items=0, emb_dim=0):
        # sizes[0] counts features + emb_dim when an embedding table
        # rides the input: forward concatenates emb[item] onto x.
        # Row 0 is the OOV vector — it stays zero so unseen items get
        # exactly the feature-only forward.
        self.nf = sizes[0] - emb_dim
        self.emb = None
        if n_items:
            bound = 1.0 / np.sqrt(emb_dim)
            self.emb = np.zeros((n_items, emb_dim))
            self.emb[1:] = rng.uniform(-bound, bound,
                                       (n_items - 1, emb_dim))
        self.layers = [_init(a, b, rng)
                       for a, b in zip(sizes, sizes[1:])]
        self.params = ([self.emb] if self.emb is not None else []) \
            + [p for w, b in self.layers for p in (w, b)]

    def forward(self, x, items=None):
        a0 = np.concatenate((x, self.emb[items]), 1) \
            if self.emb is not None else x
        acts, pre = [a0], []
        for i, (w, b) in enumerate(self.layers):
            z = acts[-1] @ w.T + b
            pre.append(z)
            acts.append(np.maximum(z, 0.) if i < len(self.layers) - 1
                        else z)
        return acts[-1], acts, pre

    def backward(self, acts, pre, dout, items=None):
        """dout: grad w.r.t. outputs. Returns grads for params in
        self.params order — with an embedding, param 0 is the table
        and its grad is a scatter-add of the input-grad's emb cols."""
        off = 1 if self.emb is not None else 0
        grads = [None] * len(self.params)
        for i in reversed(range(len(self.layers))):
            grads[off + 2 * i] = dout.T @ acts[i]
            grads[off + 2 * i + 1] = dout.sum(0)
            if i:
                dout = dout @ self.layers[i][0]
                dout[pre[i - 1] <= 0] = 0.
        if self.emb is not None:
            g_emb = np.zeros_like(self.emb)
            np.add.at(g_emb, items, (dout @ self.layers[0][0])[:, self.nf:])
            grads[0] = g_emb
        return grads


def _adam(net, x, loss_fn, epochs, batch, lr, rng, items=None):
    m = [np.zeros_like(p) for p in net.params]
    v = [np.zeros_like(p) for p in net.params]
    b1, b2, eps, t = 0.9, 0.999, 1e-8, 0
    n = len(x)
    for _ in range(epochs):
        perm = rng.permutation(n)
        for idx in (perm[o:o + batch] for o in range(0, n, batch)):
            t += 1
            bc = np.sqrt(1 - b2 ** t) / (1 - b1 ** t)
            it = items[idx] if items is not None else None
            out, acts, pre = net.forward(x[idx], it)
            _, dout = loss_fn(out, idx)
            for p, g, pm, pv in zip(net.params,
                                    net.backward(acts, pre, dout, it),
                                    m, v):
                pm *= b1
                pm += (1 - b1) * g
                pv *= b2
                pv += (1 - b2) * g * g
                p -= lr * bc * pm / (np.sqrt(pv) + eps)
    return net


def fit(sizes, x, loss_fn, epochs=24, batch=1024, lr=0.002, seed=42):
    rng = np.random.default_rng(seed)
    return _adam(Net(sizes, rng), x, loss_fn, epochs, batch, lr, rng)


def fit_emb(sizes, x, items, n_items, emb_dim, loss_fn, epochs=24,
            batch=1024, lr=0.002, seed=42):
    """fit() with a (n_items x emb_dim) lookup appended to each row —
    items indexes it per row; row 0 is the frozen OOV vector."""
    rng = np.random.default_rng(seed)
    net = Net(sizes, rng, n_items=n_items, emb_dim=emb_dim)
    return _adam(net, x, loss_fn, epochs, batch, lr, rng, items=items)


def export_matrices(net):
    """Weight rows as the artifact contract wants them: [bias | W]
    per output unit, 'first' and 'last' (depth>1 unsupported —
    artifact is a 2-matrix contract)."""
    if len(net.layers) != 2:
        raise ValueError('artifact contract is one hidden layer')
    return (np.column_stack((net.layers[0][1], net.layers[0][0])).tolist(),
            np.column_stack((net.layers[1][1], net.layers[1][0])).tolist())


def _sigmoid(z):
    return 1. / (1. + np.exp(-np.clip(z, -30., 30.)))


def value_loss(moved, y, taus):
    """Closure over a batch index set's labels: BCE-logits on head 0
    (did the label move) + pinball on heads 1.. over moved rows,
    against the SORTED outputs — heads are unordered; the sort is
    the crossing penalty. dOut rows not in the batch's moved subset
    get zero quantile gradient, matching the torch mask."""
    taus = np.asarray(taus, dtype=np.float64)
    n_taus = len(taus)
    move_mask = moved.astype(bool)

    def loss(out, idx):
        b = len(idx)
        dout = np.zeros_like(out)
        dout[:, 0] = (_sigmoid(out[:, 0]) - moved[idx]) / b
        sel = np.flatnonzero(move_mask[idx])
        if not sel.size:
            return 0., dout
        q = out[sel, 1:]
        order = np.argsort(q, axis=1)
        q_sorted = np.take_along_axis(q, order, 1)
        err = y[idx][sel] - q_sorted                     # (m, n_taus)
        pin = np.maximum(taus * err, (taus - 1.) * err).mean()
        bce = np.maximum(out[:, 0], 0) - out[:, 0] * moved[idx] \
            + np.log1p(np.exp(-np.abs(out[:, 0])))
        g_sorted = np.where(err > 0, -taus, 1. - taus) / b
        inv = np.argsort(order, axis=1)
        g = np.take_along_axis(g_sorted, inv, 1)
        dout[sel, 1:] = g
        return float(bce.mean() + pin), dout
    return loss


def demand_loss(yu, yp, pmask):
    """MSE on log1p(units) head 0 over the whole batch + masked MSE
    on log1p(price) head 1 — the torch loop's two additive terms."""
    def loss(out, idx):
        b = len(idx)
        dout = np.zeros_like(out)
        du = out[:, 0] - yu[idx]
        l = (du ** 2).mean()
        dout[:, 0] = 2. * du / b
        pm = np.flatnonzero(pmask[idx])
        if pm.size:
            dp = out[pm, 1] - yp[idx][pm]
            l = l + float((dp ** 2).mean())
            dout[pm, 1] = 2. * dp / pm.size
        return l, dout
    return loss


def infer_offsets(weights, row):
    """Single-row net forward on exported weights — research-only
    scorer for configs the artifact contract (value_model.Predictor)
    rejects, e.g. ablated non-optional features. Returns the same
    (p10, p50, p90) log-offset triple, or None on bad inputs."""
    import math
    from value_model import FEATURES, finite
    indices = [FEATURES.index(n) for n in weights['features']]
    stats = weights['stats']
    vals = np.empty(len(indices))
    for k, (i, (mean, scale, lo, hi)) in enumerate(zip(indices, stats)):
        v = row[i]
        if not finite(v) or not lo <= v <= hi:
            return None
        vals[k] = (v - mean) / scale
    h = np.maximum(vals @ np.array(weights['first'])[:, 1:].T
                   + np.array(weights['first'])[:, 0], 0.)
    last = np.array(weights['last'])
    out = h @ last[:, 1:].T + last[:, 0]
    p_move = _sigmoid(np.array([out[0]]))[0]
    gs = np.sort(out[1:])
    taus = np.asarray(weights['taus'])
    lo_lim, hi_lim = taus[0], taus[-1]

    def g(tau):
        if tau <= lo_lim:
            return gs[0]
        if tau >= hi_lim:
            return gs[-1]
        i = np.searchsorted(taus, tau) - 1
        w = (tau - taus[i]) / (taus[i + 1] - taus[i])
        return gs[i] + w * (gs[i + 1] - gs[i])

    def invg(z):
        if z <= gs[0]:
            return 0.
        if z >= gs[-1]:
            return 1.
        i = np.searchsorted(gs, z) - 1
        span = gs[i + 1] - gs[i]
        w = (z - gs[i]) / span if span else 0.
        return taus[i] + w * (taus[i + 1] - taus[i])

    stay = 1. - p_move
    lower_tail = p_move * invg(0.)
    upper_tail = p_move - lower_tail
    out_offsets = []
    for a in (0.1, 0.5, 0.9):
        if a < lower_tail:
            off = g(a / p_move)
        elif a < 1. - upper_tail:
            off = 0.
        else:
            off = g((a - stay) / p_move)
        if not math.isfinite(off):
            return None
        out_offsets.append(max(-math.log(25), min(math.log(25), off)))
    return out_offsets
