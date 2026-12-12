import 'package:flutter/material.dart';

import '../data/source.dart';
import '../i18n.dart';
import '../ui.dart';

class ScheduleScreen extends StatelessWidget {
  const ScheduleScreen({super.key, required this.source});
  final ProviderSource source;

  static const _dayNames = {
    'en': ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'],
    'ru': ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'],
    'es': ['Lu', 'Ma', 'Mi', 'Ju', 'Vi', 'Sá', 'Do'],
    'fr': ['Lu', 'Ma', 'Me', 'Je', 'Ve', 'Sa', 'Di'],
    'zh': ['一', '二', '三', '四', '五', '六', '日'],
  };

  @override
  Widget build(BuildContext context) {
    final s = source.snapshot;
    final sc = s.schedule;
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final days = _dayNames[Lang.of(context)] ?? _dayNames['en']!;
    return ListView(padding: const EdgeInsets.all(24), children: [
      Section(
        title: t(context, 'sched.hours'),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          SwitchListTile(contentPadding: EdgeInsets.zero, title: Text(t(context, 'sched.always')), value: sc.alwaysOn, onChanged: (v) => source.setSchedule(sc.copyWith(alwaysOn: v))),
          if (!sc.alwaysOn) ...[
            Row(children: [
              DropdownButton<int>(value: sc.startHour, items: [for (var h = 0; h < sc.endHour; h++) DropdownMenuItem(value: h, child: Text('${h.toString().padLeft(2, '0')}:00'))], onChanged: (v) => source.setSchedule(sc.copyWith(startHour: v))),
              const Padding(padding: EdgeInsets.symmetric(horizontal: 12), child: Text('—')),
              DropdownButton<int>(value: sc.endHour, items: [for (var h = sc.startHour + 1; h <= 24; h++) DropdownMenuItem(value: h, child: Text('${h.toString().padLeft(2, '0')}:00'))], onChanged: (v) => source.setSchedule(sc.copyWith(endHour: v))),
            ]),
            const SizedBox(height: 12),
            Text(t(context, 'sched.days'), style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
            const SizedBox(height: 6),
            Wrap(spacing: 8, children: [
              for (var d = 1; d <= 7; d++)
                FilterChip(
                  label: Text(days[d - 1]),
                  selected: sc.days.contains(d),
                  onSelected: (on) => source.setSchedule(sc.copyWith(days: on ? {...sc.days, d} : (sc.days.toSet()..remove(d)))),
                ),
            ]),
          ],
          if (!s.demo) Text(t(context, 'sched.engine_limits')),
        ]),
      ),
      const SizedBox(height: 16),
      Row(children: [Icon(Icons.privacy_tip_outlined, size: 18, color: cs.onSurfaceVariant), const SizedBox(width: 8), Expanded(child: Text(t(context, 'sched.privacy'), style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)))]),
    ]);
  }
}

class ActivityScreen extends StatelessWidget {
  const ActivityScreen({super.key, required this.source});
  final ProviderSource source;
  @override
  Widget build(BuildContext context) {
    final s = source.snapshot;
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    return ListView(padding: const EdgeInsets.all(24), children: [
      Card(
        child: SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: DataTable(
            headingTextStyle: tt.labelMedium?.copyWith(color: cs.onSurfaceVariant),
            columns: [
              DataColumn(label: Text(t(context, 'col.time'))),
              DataColumn(label: Text(t(context, 'col.capability'))),
              DataColumn(label: Text(t(context, 'col.model'))),
              DataColumn(label: Text(t(context, 'col.buyer'))),
              DataColumn(label: Text(t(context, 'col.tokens')), numeric: true),
              DataColumn(label: Text(t(context, 'col.duration')), numeric: true),
              DataColumn(label: Text(t(context, 'col.amount')), numeric: true),
              DataColumn(label: Text(t(context, 'col.receipt'))),
            ],
            rows: [
              for (final j in s.jobs)
                DataRow(cells: [
                  DataCell(Text(hhmm(j.at))),
                  DataCell(Text(t(context, 'cap.${j.capability.name}'))),
                  DataCell(Text(j.model)),
                  DataCell(Text(j.buyer)),
                  DataCell(Text(j.tokens == 0 ? '—' : compact(j.tokens.toDouble()))),
                  DataCell(Text('${j.seconds.toStringAsFixed(1)} s')),
                  DataCell(Text(usd(j.usd))),
                  DataCell(j.receiptOk ? const Icon(Icons.verified_outlined, size: 18, color: accent) : const Text('—')),
                ]),
            ],
          ),
        ),
      ),
    ]);
  }
}

class SettingsScreen extends StatelessWidget {
  const SettingsScreen({super.key, required this.source, required this.lang, required this.onLang, required this.theme, required this.onTheme});
  final ProviderSource source;
  final String lang;
  final ValueChanged<String> onLang;
  final ThemeMode theme;
  final ValueChanged<ThemeMode> onTheme;
  @override
  Widget build(BuildContext context) {
    final s = source.snapshot;
    final cs = Theme.of(context).colorScheme;
    Widget item(String label, Widget value) => ListTile(contentPadding: EdgeInsets.zero, title: Text(label), trailing: value);
    return ListView(padding: const EdgeInsets.all(24), children: [
      Section(
        title: t(context, 'nav.settings'),
        child: Column(children: [
          item(t(context, 'set.language'), DropdownButton<String>(value: lang, underline: const SizedBox(), items: [for (final e in languages.entries) DropdownMenuItem(value: e.key, child: Text(e.value))], onChanged: (v) => onLang(v ?? 'en'))),
          item(
            t(context, 'set.theme'),
            SegmentedButton<ThemeMode>(
              segments: [
                ButtonSegment(value: ThemeMode.system, label: Text(t(context, 'set.theme.system'))),
                ButtonSegment(value: ThemeMode.light, label: Text(t(context, 'set.theme.light'))),
                ButtonSegment(value: ThemeMode.dark, label: Text(t(context, 'set.theme.dark'))),
              ],
              selected: {theme},
              onSelectionChanged: (v) => onTheme(v.first),
            ),
          ),
          item(t(context, 'set.wallet'), SelectableText(s.wallet, style: const TextStyle(fontFamily: 'monospace'))),
          item(t(context, 'set.hub'), Text(s.hub)),
          item(t(context, 'set.electricity'), Text(usd(s.electricityPerKwh))),
          item(t(context, 'set.agent'), Text(s.demo ? t(context, 'set.agent_demo') : '127.0.0.1:7841', style: TextStyle(color: s.demo ? warn : cs.onSurface))),
        ]),
      ),
    ]);
  }
}
