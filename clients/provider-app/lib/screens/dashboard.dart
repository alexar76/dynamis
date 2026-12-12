import 'package:flutter/material.dart';

import '../data/models.dart';
import '../i18n.dart';
import '../ui.dart';

class DashboardScreen extends StatelessWidget {
  const DashboardScreen({super.key, required this.s});
  final Snapshot s;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final h = s.history;
    final today = h.last.usd, yesterday = h[h.length - 2].usd;
    double sum(Iterable<EarningPoint> p) => p.fold(0, (a, e) => a + e.usd);
    final d7 = sum(h.skip(h.length - 7)), d30 = sum(h);
    final prev7 = sum(h.skip(h.length - 14).take(7));
    String pct(double now, double before) => before == 0 ? '' : '${now >= before ? '+' : ''}${((now / before - 1) * 100).toStringAsFixed(0)} %';
    // Electricity over 30 days: average power while serving x hours online, at the owner's price.
    final kwh = s.gpu.powerW / 1000 * 24 * 30 * s.reputation.uptime30d;
    final loaded = s.models.where((m) => m.loaded).firstOrNull;

    return ListView(padding: const EdgeInsets.all(24), children: [
      ResponsiveGrid(minWidth: 210, children: [
        StatTile(label: t(context, 'dash.today'), value: usd(today), delta: '${pct(today, yesterday)} ${t(context, 'dash.vs_yesterday')}', icon: Icons.today_outlined),
        StatTile(label: t(context, 'dash.7d'), value: usd(d7), delta: pct(d7, prev7), icon: Icons.date_range_outlined),
        StatTile(label: t(context, 'dash.30d'), value: usd(d30), icon: Icons.calendar_month_outlined),
        StatTile(label: t(context, 'dash.tokens30'), value: compact(h.fold<double>(0, (a, e) => a + e.tokensM) * 1e6), icon: Icons.bolt_outlined),
        StatTile(label: t(context, 'dash.jobs30'), value: compact(h.fold<double>(0, (a, e) => a + e.jobs)), icon: Icons.task_alt_outlined),
      ]),
      const SizedBox(height: 16),
      LayoutBuilder(builder: (context, c) {
        final wide = c.maxWidth > 980;
        final chart = Section(
          title: t(context, 'dash.daily'),
          child: BarChart(values: [for (final p in h) p.usd], labels: [for (final p in h) '${p.day.day}.${p.day.month.toString().padLeft(2, '0')}'], format: usd),
        );
        final gpu = Section(
          title: '${t(context, 'dash.gpu_now')} · ${s.gpu.name.replaceFirst('NVIDIA GeForce ', '')}',
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            ResponsiveGrid(minWidth: 96, gap: 6, children: [
              Gauge(value: s.gpu.utilization, label: t(context, 'dash.util'), center: '${(s.gpu.utilization * 100).round()} %', warnAt: 2, dangerAt: 2),
              Gauge(value: s.gpu.vramTotalGb > 0 ? s.gpu.vramUsedGb / s.gpu.vramTotalGb : 0, label: t(context, 'dash.vram'), center: s.gpu.vramTotalGb > 0 ? '${s.gpu.vramUsedGb.toStringAsFixed(1)}/${s.gpu.vramTotalGb.toStringAsFixed(0)}' : '—'),
              Gauge(value: s.gpu.temperatureC / 95, label: t(context, 'dash.temp'), center: s.gpu.temperatureC > 0 ? '${s.gpu.temperatureC.round()}°' : '—', warnAt: 80 / 95, dangerAt: 87 / 95),
              Gauge(value: s.gpu.powerLimitW > 0 ? s.gpu.powerW / s.gpu.powerLimitW : 0, label: t(context, 'dash.power'), center: s.gpu.powerW > 0 ? '${s.gpu.powerW.round()} W' : '—'),
            ]),
            const SizedBox(height: 8),
            Text(t(context, 'dash.util_note'), style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          ]),
        );
        return wide
            ? Row(crossAxisAlignment: CrossAxisAlignment.start, children: [Expanded(flex: 3, child: chart), const SizedBox(width: 16), Expanded(flex: 2, child: gpu)])
            : Column(children: [chart, const SizedBox(height: 16), gpu]);
      }),
      const SizedBox(height: 16),
      ResponsiveGrid(minWidth: 300, children: [
        Section(
          title: t(context, 'dash.serving_model'),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(loaded?.name ?? '—', style: tt.titleMedium?.copyWith(fontWeight: FontWeight.w600)),
            const SizedBox(height: 6),
            if (s.measuredTokPerSec != null)
              Text('${s.measuredTokPerSec!.toStringAsFixed(1)} ${t(context, 'misc.tok_s')} · ${t(context, 'dash.measured')}', style: tt.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            if (loaded?.mine == true) ...[const SizedBox(height: 8), Pill(t(context, 'models.tab_mine'), color: accent, icon: Icons.person_outline)],
          ]),
        ),
        Section(
          title: t(context, 'dash.reputation'),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(s.reputation.checksTotal == 0 ? t(context, 'dash.no_checks') : '${s.reputation.checksPassed} ${t(context, 'misc.of')} ${s.reputation.checksTotal} ${t(context, 'dash.checks')}', style: tt.bodyMedium),
            const SizedBox(height: 6),
            Text('${(s.reputation.uptime30d * 100).round()} % ${t(context, 'dash.uptime')}', style: tt.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
            const SizedBox(height: 10),
            ClipRRect(borderRadius: BorderRadius.circular(4), child: LinearProgressIndicator(value: s.reputation.checksTotal == 0 ? 0 : s.reputation.checksPassed / s.reputation.checksTotal, minHeight: 6, color: accent, backgroundColor: cs.surfaceContainer)),
          ]),
        ),
        Section(
          title: t(context, 'dash.profit'),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            if (s.gpu.powerW > 0) ...[
              Text(usd(d30 - kwh * s.electricityPerKwh), style: tt.headlineSmall?.copyWith(fontWeight: FontWeight.w700, color: d30 - kwh * s.electricityPerKwh >= 0 ? accent : danger)),
              const SizedBox(height: 6),
              Text('${usd(d30)} − ${kwh.toStringAsFixed(1)} kWh × ${usd(s.electricityPerKwh)}', style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
            ] else ...[
              Text(usd(d30), style: tt.headlineSmall?.copyWith(fontWeight: FontWeight.w700)),
              const SizedBox(height: 6),
              Text(t(context, 'dash.power_unknown'), style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
            ],
          ]),
        ),
        Section(
          title: t(context, 'dash.public'),
          child: SelectableText(s.publicUrl, style: tt.bodyMedium?.copyWith(fontFamily: 'monospace')),
        ),
      ]),
    ]);
  }
}
