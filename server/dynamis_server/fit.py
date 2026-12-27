"""Does a model fit a card, and how fast: the formula of docs/fit_estimate.py and the provider app's lib/data/fit.dart.

Memory = weights (parameters x bits per weight, or the file size when known) + KV cache (2 x layers x KV heads x head
dim x context x 2 bytes) + runtime overhead. Speed is memory-bandwidth bound. An estimate: the catalogue prefers a
provider's measured tokens/s when the hub has probed that card with that model.
"""
from __future__ import annotations

from dataclasses import dataclass

GB = 1024 ** 3
BITS = {"F16": 16.0, "Q8_0": 8.5, "Q5_K_M": 5.69, "Q4_K_M": 4.85}
RUNTIME_OVERHEAD_GB = 0.7
EFFICIENCY = 0.6
RAM_BANDWIDTH_GBS = 40.0
MIN_GPU_SHARE = 0.5


@dataclass(frozen=True)
class ModelSpec:
    id: str
    params_b: float
    layers: int
    kv_heads: int
    head_dim: int
    file_gb: float | None = None  # an own file: its size is the weights, the quant is fixed

    def weights_gb(self, quant: str) -> float:
        return self.file_gb if self.file_gb is not None else self.params_b * 1e9 * BITS[quant] / 8 / GB

    def kv_gb(self, context: int) -> float:
        return 2 * self.layers * self.kv_heads * self.head_dim * context * 2 / GB


@dataclass(frozen=True)
class Fit:
    mode: str  # "full", "partial" or "none"
    quant: str
    need_gb: float
    gpu_share: float
    tok_s: float

    def as_dict(self) -> dict:
        return {"mode": self.mode, "quant": self.quant, "needGb": round(self.need_gb, 2),
                "gpuShare": round(self.gpu_share, 3), "estTokPerSec": round(self.tok_s, 1)}


def fit(m: ModelSpec, free_gb: float, bandwidth_gbs: float, quant: str = "Q4_K_M", context: int = 8192) -> Fit:
    w = m.weights_gb(quant)
    kv = m.kv_gb(context)
    need = w + kv + RUNTIME_OVERHEAD_GB
    if not w > 0 or not bandwidth_gbs > 0:
        return Fit("none", quant, need, 0.0, 0.0)  # no size or no measured card: nothing to estimate, never a division by zero
    if need <= free_gb:
        return Fit("full", quant, need, 1.0, bandwidth_gbs / w * EFFICIENCY)
    share = max(0.0, min(1.0, (free_gb - kv - RUNTIME_OVERHEAD_GB) / w))
    if share < MIN_GPU_SHARE:
        return Fit("none", quant, need, share, 0.0)
    seconds = w * share / (bandwidth_gbs * EFFICIENCY) + w * (1 - share) / (RAM_BANDWIDTH_GBS * EFFICIENCY)
    return Fit("partial", quant, need, share, 1 / seconds)


def best_fit(m: ModelSpec, free_gb: float, bandwidth_gbs: float, context: int = 8192) -> Fit:
    if m.file_gb is not None:
        return fit(m, free_gb, bandwidth_gbs, "file", context)
    for q in ("F16", "Q8_0", "Q5_K_M", "Q4_K_M"):
        f = fit(m, free_gb, bandwidth_gbs, q, context)
        if f.mode == "full":
            return f
    return fit(m, free_gb, bandwidth_gbs, "Q4_K_M", context)


def combined(m: ModelSpec, cards: list[tuple[float, float]], context: int = 8192) -> Fit | None:
    """A model split across several cards of one site (layer pipeline): memory adds up minus an overhead per card;
    speed is bounded by the slowest card. Only for providers that declared themselves one site (same LAN)."""
    if len(cards) < 2:
        return None
    free = sum(c[0] for c in cards) - RUNTIME_OVERHEAD_GB * (len(cards) - 1)
    slowest = min(c[1] for c in cards)
    f = best_fit(m, free, slowest, context)
    return f if f.mode == "full" else None
