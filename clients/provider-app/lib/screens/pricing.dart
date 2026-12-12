import 'package:flutter/material.dart';

import '../data/models.dart';
import '../data/source.dart';
import '../i18n.dart';
import '../ui.dart';

class PricingScreen extends StatefulWidget {
  const PricingScreen({super.key, required this.source});
  final ProviderSource source;
  @override
  State<PricingScreen> createState() => _PricingScreenState();
}

class _PricingScreenState extends State<PricingScreen> {
  double _busy = 0.3;
  double _hours = 14;

  @override
  Widget build(BuildContext context) {
    final s = widget.source.snapshot;
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final chat = s.tariffs.firstWhere((x) => x.capability == Capability.chat);
    final tokS = s.measuredTokPerSec ?? 30;
    // A month of chat at the chosen load: output tokens x price, minus electricity while online.
    final monthTokens = tokS * 3600 * _hours * 30 * _busy;
    final gross = monthTokens / 1e6 * chat.price;
    final powerKw = (s.gpu.powerLimitW * 0.7 * _busy + 15) / 1000;
    final power = powerKw * _hours * 30 * s.electricityPerKwh;
    return ListView(padding: const EdgeInsets.all(24), children: [
      Card(
        color: cs.surfaceContainer,
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Row(children: [Icon(Icons.info_outline, color: cs.onSurfaceVariant), const SizedBox(width: 12), Expanded(child: Text(t(context, 'price.honest'), style: tt.bodyMedium))]),
        ),
      ),
      const SizedBox(height: 16),
      ResponsiveGrid(minWidth: 340, children: [for (final tr in s.tariffs) _TariffCard(tariff: tr, source: widget.source)]),
      const SizedBox(height: 16),
      Section(
        title: '${t(context, 'price.estimator')} · ${t(context, 'cap.chat')} ${usd(chat.price)} ${t(context, chat.unitKey)}, ${tokS.toStringAsFixed(0)} ${t(context, 'misc.tok_s')}',
        child: Column(children: [
          Row(children: [SizedBox(width: 260, child: Text(t(context, 'price.busy'))), Expanded(child: Slider(value: _busy, divisions: 20, label: '${(_busy * 100).round()} %', onChanged: (v) => setState(() => _busy = v))), SizedBox(width: 48, child: Text('${(_busy * 100).round()} %'))]),
          Row(children: [SizedBox(width: 260, child: Text(t(context, 'price.hours'))), Expanded(child: Slider(value: _hours, min: 1, max: 24, divisions: 23, label: '${_hours.round()}', onChanged: (v) => setState(() => _hours = v))), SizedBox(width: 48, child: Text('${_hours.round()} h'))]),
          const SizedBox(height: 12),
          ResponsiveGrid(minWidth: 200, children: [
            StatTile(label: t(context, 'price.month_gross'), value: usd(gross)),
            StatTile(label: t(context, 'price.month_power'), value: usd(power)),
            StatTile(label: t(context, 'price.month_net'), value: usd(gross - power), delta: gross - power < 0 ? '−' : null),
          ]),
        ]),
      ),
    ]);
  }
}

class _TariffCard extends StatelessWidget {
  const _TariffCard({required this.tariff, required this.source});
  final Tariff tariff;
  final ProviderSource source;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final tr = tariff;
    final maxV = tr.recommendedHigh * 3;
    final inRange = tr.price >= tr.recommendedLow && tr.price <= tr.recommendedHigh;
    return Card(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(18, 14, 12, 14),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(child: Text(t(context, 'cap.${tr.capability.name}'), style: tt.titleSmall?.copyWith(fontWeight: FontWeight.w600))),
            Switch(value: tr.enabled, onChanged: (v) => source.setTariff(tr.copyWith(enabled: v))),
          ]),
          Text(tr.capability.id, style: tt.labelSmall?.copyWith(color: cs.onSurfaceVariant, fontFamily: 'monospace')),
          const SizedBox(height: 10),
          Row(crossAxisAlignment: CrossAxisAlignment.baseline, textBaseline: TextBaseline.alphabetic, children: [
            Text(usd(tr.price), style: tt.headlineSmall?.copyWith(fontWeight: FontWeight.w700, color: tr.enabled ? null : cs.onSurfaceVariant)),
            const SizedBox(width: 8),
            Flexible(child: Text(t(context, tr.unitKey), style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant))),
          ]),
          Slider(
            value: tr.price.clamp(0, maxV),
            max: maxV,
            divisions: 60,
            label: usd(tr.price),
            onChanged: tr.enabled ? (v) => source.setTariff(tr.copyWith(price: double.parse(v.toStringAsFixed(4)))) : null,
          ),
          Wrap(spacing: 8, runSpacing: 6, children: [
            Pill('${t(context, 'price.recommended')} ${usd(tr.recommendedLow)}–${usd(tr.recommendedHigh)}', color: inRange ? accent : warn),
            if (tr.marketReference != null) Pill('${t(context, 'price.market')} ${usd(tr.marketReference!)}', color: cs.onSurfaceVariant),
          ]),
        ]),
      ),
    );
  }
}
