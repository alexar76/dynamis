#!/usr/bin/env python3
"""Reference fit estimator for the GPU catalogue: does a model fit a card, how, and how fast (estimate).

Run `python3 fit_estimate.py` to print the tables used in design.ru.md. Standard library only.

Memory: weights (parameters x bits per weight) + KV cache (2 x layers x KV heads x head dim x context x 2 bytes)
+ a fixed runtime overhead + what the OS keeps for the display. Speed: generation reads every weight once per token,
so tokens/s ~ bandwidth / bytes read x efficiency; with partial offload the CPU part is read from system RAM.
These are ESTIMATES: the hub replaces them with each provider's measured tokens/s once it has probed the card.
"""
from __future__ import annotations

from dataclasses import dataclass

GB = 1024 ** 3
BITS = {"Q4_K_M": 4.85, "Q5_K_M": 5.69, "Q8_0": 8.5, "F16": 16.0}
RUNTIME_OVERHEAD_GB = 0.7      # CUDA context and compute buffers of llama.cpp at 8K context, rough
EFFICIENCY = 0.6               # share of peak memory bandwidth reached in generation, rough


@dataclass(frozen=True)
class Model:
    name: str
    params_b: float            # billions of parameters
    layers: int
    kv_heads: int
    head_dim: int

    def weights_gb(self, quant: str) -> float:
        return self.params_b * 1e9 * BITS[quant] / 8 / GB

    def kv_gb(self, context: int) -> float:
        return 2 * self.layers * self.kv_heads * self.head_dim * context * 2 / GB


@dataclass(frozen=True)
class Card:
    name: str
    vram_gb: float
    bandwidth_gbs: float       # GPU memory bandwidth, GB/s
    reserved_gb: float = 0.5   # kept by the OS/display on a laptop without a separate iGPU path
    ram_bandwidth_gbs: float = 40.0  # effective system RAM bandwidth for offloaded layers


MODELS = [
    Model("Llama 3.1 8B", 8.0, 32, 8, 128),
    Model("Llama 2 13B (no GQA)", 13.0, 40, 40, 128),
    Model("Qwen2.5 14B", 14.8, 48, 8, 128),
    Model("Qwen2.5 32B", 32.8, 64, 8, 128),
    Model("Llama 3.1 70B", 70.6, 80, 8, 128),
]
CARDS = [
    Card("RTX 4060 Laptop 8 GB", 8, 256),
    Card("RTX 4070 Laptop 8 GB", 8, 256),
    Card("RTX 3060 12 GB", 12, 360, reserved_gb=0.3),
    Card("RTX 4060 Ti 16 GB", 16, 288, reserved_gb=0.3),
    Card("RTX 3090 24 GB", 24, 936, reserved_gb=0.3),
]


@dataclass(frozen=True)
class Fit:
    mode: str                  # "full", "partial", "none"
    need_gb: float
    gpu_share: float           # share of the weights on the GPU
    tok_s: float


def fit(model: Model, card: Card, quant: str = "Q4_K_M", context: int = 8192, min_gpu_share: float = 0.5) -> Fit:
    weights = model.weights_gb(quant)
    need = weights + model.kv_gb(context) + RUNTIME_OVERHEAD_GB
    free = card.vram_gb - card.reserved_gb
    if need <= free:
        return Fit("full", need, 1.0, card.bandwidth_gbs / weights * EFFICIENCY)
    # KV cache and overhead stay on the GPU; what is left holds part of the weights.
    room = free - model.kv_gb(context) - RUNTIME_OVERHEAD_GB
    share = max(0.0, min(1.0, room / weights))
    if share < min_gpu_share:
        return Fit("none", need, share, 0.0)
    seconds = weights * share / (card.bandwidth_gbs * EFFICIENCY) + weights * (1 - share) / (card.ram_bandwidth_gbs * EFFICIENCY)
    return Fit("partial", need, share, 1 / seconds)


def best_quant(model: Model, card: Card, context: int = 8192) -> str | None:
    """The highest-quality quant that fits fully; None if even Q4_K_M does not."""
    for q in ("F16", "Q8_0", "Q5_K_M", "Q4_K_M"):
        if fit(model, card, q, context).mode == "full":
            return q
    return None


def main() -> None:
    print("Model x card, Q4_K_M, 8K context: mode, memory needed, estimated tokens/s")
    for m in MODELS:
        print(f"\n{m.name}: weights {m.weights_gb('Q4_K_M'):.1f} GB, KV@8K {m.kv_gb(8192):.2f} GB")
        for c in CARDS:
            f = fit(m, c)
            extra = f", {f.gpu_share:.0%} on GPU" if f.mode == "partial" else ""
            speed = f"~{f.tok_s:.0f} tok/s" if f.tok_s else "-"
            print(f"  {c.name:22} {f.mode:7} need {f.need_gb:5.1f} GB  {speed}{extra}  best full quant: {best_quant(m, c)}")


if __name__ == "__main__":
    main()
