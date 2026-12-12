import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../data/models.dart';
import '../i18n.dart';
import '../ui.dart';

class EarningsScreen extends StatelessWidget {
  const EarningsScreen({super.key, required this.s});
  final Snapshot s;

  String _csv() {
    final b = StringBuffer('time_utc,from,amount_usd,network,tx\n');
    for (final p in s.payouts) {
      b.writeln('${p.at.toUtc().toIso8601String()},${p.from},${p.usd.toStringAsFixed(6)},${p.network},${p.txHash}');
    }
    return b.toString();
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final h = s.history;
    final total = h.fold<double>(0, (a, e) => a + e.usd);
    final best = h.reduce((a, b) => a.usd >= b.usd ? a : b);
    var running = 0.0;
    final cumulative = [for (final p in h) running += p.usd];
    return ListView(padding: const EdgeInsets.all(24), children: [
      ResponsiveGrid(minWidth: 220, children: [
        StatTile(label: t(context, 'earn.total'), value: usd(total), icon: Icons.account_balance_wallet_outlined),
        StatTile(label: t(context, 'earn.avg'), value: usd(total / h.length), icon: Icons.show_chart),
        StatTile(label: t(context, 'earn.best'), value: usd(best.usd), delta: '${best.day.day}.${best.day.month.toString().padLeft(2, '0')}', icon: Icons.emoji_events_outlined),
      ]),
      const SizedBox(height: 16),
      Section(title: t(context, 'earn.total'), child: LineChart(values: cumulative, height: 160)),
      const SizedBox(height: 16),
      Section(
        title: t(context, 'earn.payouts'),
        trailing: TextButton.icon(
          icon: const Icon(Icons.copy_all_outlined, size: 18),
          label: Text(t(context, 'action.copy_csv')),
          onPressed: () async {
            await Clipboard.setData(ClipboardData(text: _csv()));
            if (context.mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(t(context, 'action.copied')), duration: const Duration(seconds: 2)));
          },
        ),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(t(context, 'earn.payouts_note'), style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          const SizedBox(height: 12),
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: DataTable(
              headingTextStyle: tt.labelMedium?.copyWith(color: cs.onSurfaceVariant),
              columns: [
                DataColumn(label: Text(t(context, 'col.time'))),
                DataColumn(label: Text(t(context, 'col.from'))),
                DataColumn(label: Text(t(context, 'col.amount')), numeric: true),
                DataColumn(label: Text(t(context, 'col.network'))),
                DataColumn(label: Text(t(context, 'col.tx'))),
              ],
              rows: [
                for (final p in s.payouts)
                  DataRow(cells: [
                    DataCell(Text(hhmm(p.at))),
                    DataCell(Text(p.from)),
                    DataCell(Text(usd(p.usd), style: const TextStyle(fontFeatures: [FontFeature.tabularFigures()]))),
                    DataCell(Text(p.network)),
                    DataCell(Text('${p.txHash.substring(0, 10)}…${p.txHash.substring(max(0, p.txHash.length - 6))}', style: const TextStyle(fontFamily: 'monospace'))),
                  ]),
              ],
            ),
          ),
        ]),
      ),
    ]);
  }
}
