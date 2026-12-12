/// Does a model fit this card, and how fast will it run. The same formula as docs/gpu-provider/fit_estimate.py:
/// memory = weights + KV cache + runtime overhead (+ what the OS keeps); speed is bandwidth-bound. An estimate,
/// replaced by the measured tokens/s once the hub has probed the card.
library;

import 'models.dart';

const double _gb = 1024 * 1024 * 1024;
const Map<String, double> bitsPerWeight = {'F16': 16, 'Q8_0': 8.5, 'Q5_K_M': 5.69, 'Q4_K_M': 4.85};
const double runtimeOverheadGb = 0.7;
const double efficiency = 0.6;
const double ramBandwidthGbs = 40;

enum FitMode { full, partial, none }

class FitResult {
  const FitResult(this.mode, this.needGb, this.gpuShare, this.tokPerSec, this.quant);
  final FitMode mode;
  final double needGb;
  final double gpuShare;
  final double tokPerSec;
  final String quant;
}

/// For an own file the quant is fixed: its size on disk is the weights; [fit] then tries no other quant.
double weightsGb(RegistryModel m, String quant) => m.fileGb ?? m.paramsB * 1e9 * bitsPerWeight[quant]! / 8 / _gb;
double kvGb(RegistryModel m, int context) => 2 * m.layers * m.kvHeads * m.headDim * context * 2 / _gb;

FitResult fit(RegistryModel m, {required double freeVramGb, required double bandwidthGbs, String quant = 'Q4_K_M', int context = 8192}) {
  final w = weightsGb(m, quant);
  final kv = kvGb(m, context);
  final need = w + kv + runtimeOverheadGb;
  if (need <= freeVramGb) return FitResult(FitMode.full, need, 1, bandwidthGbs / w * efficiency, quant);
  final room = freeVramGb - kv - runtimeOverheadGb;
  final share = (room / w).clamp(0.0, 1.0);
  if (share < 0.5) return FitResult(FitMode.none, need, share, 0, quant);
  final seconds = w * share / (bandwidthGbs * efficiency) + w * (1 - share) / (ramBandwidthGbs * efficiency);
  return FitResult(FitMode.partial, need, share, 1 / seconds, quant);
}

/// The best quant that fits fully, else the Q4_K_M result (partial or none).
FitResult bestFit(RegistryModel m, {required double freeVramGb, required double bandwidthGbs, int context = 8192}) {
  if (m.fileGb != null) return fit(m, freeVramGb: freeVramGb, bandwidthGbs: bandwidthGbs, quant: 'file', context: context);
  for (final q in const ['F16', 'Q8_0', 'Q5_K_M', 'Q4_K_M']) {
    final r = fit(m, freeVramGb: freeVramGb, bandwidthGbs: bandwidthGbs, quant: q, context: context);
    if (r.mode == FitMode.full) return r;
  }
  return fit(m, freeVramGb: freeVramGb, bandwidthGbs: bandwidthGbs, context: context);
}
