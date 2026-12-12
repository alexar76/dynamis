import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';

import 'data/models.dart';
import 'data/source.dart';
import 'i18n.dart';
import 'screens/dashboard.dart';
import 'screens/earnings.dart';
import 'screens/models.dart';
import 'screens/pricing.dart';
import 'screens/schedule.dart';
import 'ui.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  // The provider agent ships next to the app: connect to it, start it if needed; demo data only without one.
  final ProviderSource source = Platform.environment['DYNAMIS_DEMO'] == '1' ? DemoSource() : (await AgentSource.connect() ?? DemoSource());
  runApp(ProviderApp(source: source, initialLang: Platform.environment['DYNAMIS_LANG']));
}

class ProviderApp extends StatefulWidget {
  const ProviderApp({super.key, required this.source, this.initialLang, this.initialPage = 0});
  final ProviderSource source;
  final String? initialLang;
  final int initialPage;
  @override
  State<ProviderApp> createState() => _ProviderAppState();
}

class _ProviderAppState extends State<ProviderApp> {
  late String _lang;
  ThemeMode _theme = ThemeMode.dark;

  @override
  void initState() {
    super.initState();
    final sys = ui.PlatformDispatcher.instance.locale.languageCode;
    _lang = widget.initialLang ?? (languages.containsKey(sys) ? sys : 'en');
  }

  @override
  Widget build(BuildContext context) => Lang(
        code: _lang,
        child: MaterialApp(
          title: 'Dynamis Provider',
          debugShowCheckedModeBanner: false,
          theme: buildTheme(Brightness.light),
          darkTheme: buildTheme(Brightness.dark),
          themeMode: _theme,
          home: Shell(source: widget.source, lang: _lang, onLang: (l) => setState(() => _lang = l), theme: _theme, onTheme: (m) => setState(() => _theme = m), initialPage: widget.initialPage),
        ),
      );
}

class Shell extends StatefulWidget {
  const Shell({super.key, required this.source, required this.lang, required this.onLang, required this.theme, required this.onTheme, this.initialPage = 0});
  final ProviderSource source;
  final String lang;
  final ValueChanged<String> onLang;
  final ThemeMode theme;
  final ValueChanged<ThemeMode> onTheme;
  final int initialPage;
  @override
  State<Shell> createState() => _ShellState();
}

class _ShellState extends State<Shell> {
  late int _page = widget.initialPage;
  final _frame = GlobalKey();

  @override
  void initState() {
    super.initState();
    // DYNAMIS_SCREENSHOTS=<folder>: render every page into PNGs (for the README and visual checks), then quit.
    final dir = Platform.environment['DYNAMIS_SCREENSHOTS'];
    if (dir != null && dir.isNotEmpty) WidgetsBinding.instance.addPostFrameCallback((_) => _screenshots(dir));
  }

  Future<void> _screenshots(String dir) async {
    Directory(dir).createSync(recursive: true);
    for (var i = 0; i < _nav.length; i++) {
      setState(() => _page = i);
      await Future<void>.delayed(const Duration(milliseconds: 1200));
      final boundary = _frame.currentContext!.findRenderObject()! as RenderRepaintBoundary;
      final image = await boundary.toImage(pixelRatio: 2);
      final png = await image.toByteData(format: ui.ImageByteFormat.png);
      File('$dir/${widget.lang}-${i + 1}-${_nav[i].$1.substring(4)}.png').writeAsBytesSync(png!.buffer.asUint8List());
    }
    exit(0);
  }
  static const _nav = [
    ('nav.dashboard', Icons.space_dashboard_outlined, Icons.space_dashboard),
    ('nav.earnings', Icons.payments_outlined, Icons.payments),
    ('nav.models', Icons.view_in_ar_outlined, Icons.view_in_ar),
    ('nav.pricing', Icons.sell_outlined, Icons.sell),
    ('nav.schedule', Icons.schedule_outlined, Icons.schedule),
    ('nav.activity', Icons.receipt_long_outlined, Icons.receipt_long),
    ('nav.settings', Icons.settings_outlined, Icons.settings),
  ];

  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: widget.source,
        builder: (context, _) {
          final s = widget.source.snapshot;
          final cs = Theme.of(context).colorScheme;
          final tt = Theme.of(context).textTheme;
          final wide = MediaQuery.sizeOf(context).width > 1100;
          final page = switch (_page) {
            0 => DashboardScreen(s: s),
            1 => EarningsScreen(s: s),
            2 => ModelsScreen(source: widget.source),
            3 => PricingScreen(source: widget.source),
            4 => ScheduleScreen(source: widget.source),
            5 => ActivityScreen(source: widget.source),
            _ => SettingsScreen(source: widget.source, lang: widget.lang, onLang: widget.onLang, theme: widget.theme, onTheme: widget.onTheme),
          };
          final (statusKey, statusColor) = switch (s.status) {
            ProviderStatus.serving => ('status.serving', accent),
            ProviderStatus.idle => ('status.idle', cs.primary),
            ProviderStatus.paused => ('status.paused', warn),
            ProviderStatus.offline => ('status.offline', danger),
          };
          final running = s.status == ProviderStatus.serving || s.status == ProviderStatus.idle;
          return RepaintBoundary(key: _frame, child: Scaffold(
            body: Row(children: [
              NavigationRail(
                extended: wide,
                minExtendedWidth: 232,
                backgroundColor: cs.surfaceContainerLow,
                selectedIndex: _page,
                onDestinationSelected: (i) => setState(() => _page = i),
                leading: Padding(
                  padding: const EdgeInsets.fromLTRB(8, 20, 8, 24),
                  child: Row(mainAxisSize: MainAxisSize.min, children: [
                    Container(
                      width: 36,
                      height: 36,
                      decoration: BoxDecoration(gradient: const LinearGradient(colors: [accent, Color(0xFF0EA5E9)]), borderRadius: BorderRadius.circular(10)),
                      child: const Icon(Icons.bolt, color: Colors.white),
                    ),
                    if (wide) ...[
                      const SizedBox(width: 12),
                      Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Text('Dynamis', style: tt.titleMedium?.copyWith(fontWeight: FontWeight.w800)),
                        Text('Provider', style: tt.labelSmall?.copyWith(color: cs.onSurfaceVariant)),
                      ]),
                    ],
                  ]),
                ),
                destinations: [for (final (key, icon, sel) in _nav) NavigationRailDestination(icon: Icon(icon), selectedIcon: Icon(sel), label: Text(t(context, key)))],
              ),
              VerticalDivider(width: 1, color: cs.outlineVariant),
              Expanded(
                child: Column(children: [
                  if (!s.demo && widget.source is AgentSource && !(widget.source as AgentSource).connected)
                    Container(
                      width: double.infinity,
                      color: danger.withValues(alpha: 0.14),
                      padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 8),
                      child: Row(children: [const Icon(Icons.link_off, size: 18, color: danger), const SizedBox(width: 8), Expanded(child: Text(t(context, 'agent.lost'), style: tt.bodySmall))]),
                    ),
                  if (!s.demo)
                    Container(
                      width: double.infinity,
                      color: cs.primary.withValues(alpha: 0.10),
                      padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 8),
                      child: Row(children: [Icon(Icons.flag_outlined, size: 18, color: cs.primary), const SizedBox(width: 8), Expanded(child: Text(t(context, 'pilot.banner'), style: tt.bodySmall))]),
                    ),
                  if (s.demo)
                    Container(
                      width: double.infinity,
                      color: warn.withValues(alpha: 0.14),
                      padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 8),
                      child: Row(children: [const Icon(Icons.science_outlined, size: 18, color: warn), const SizedBox(width: 8), Expanded(child: Text(t(context, 'demo.banner'), style: tt.bodySmall))]),
                    ),
                  Padding(
                    padding: const EdgeInsets.fromLTRB(24, 18, 24, 6),
                    child: Row(children: [
                      Expanded(
                        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                          Text(t(context, _nav[_page].$1), style: tt.headlineSmall?.copyWith(fontWeight: FontWeight.w700)),
                          Text(t(context, 'app.tagline'), style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
                        ]),
                      ),
                      Pill(t(context, statusKey), color: statusColor, icon: Icons.circle),
                      const SizedBox(width: 12),
                      running
                          ? OutlinedButton.icon(onPressed: () => widget.source.setStatus(ProviderStatus.paused), icon: const Icon(Icons.pause), label: Text(t(context, 'action.pause')))
                          : FilledButton.icon(onPressed: () => widget.source.setStatus(ProviderStatus.serving), icon: const Icon(Icons.play_arrow), label: Text(t(context, 'action.start'))),
                    ]),
                  ),
                  Expanded(child: page),
                ]),
              ),
            ]),
          ));
        },
      );
}
