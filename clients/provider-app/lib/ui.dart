/// Theme and the shared pieces: cards, a stat tile, a radial gauge and two charts drawn with CustomPainter
/// (no chart package). Colours: one accent (earning green) plus neutral surfaces; status colours only for status.
library;

import 'dart:math';

import 'package:flutter/material.dart';

const accent = Color(0xFF22C55E);
const warn = Color(0xFFF59E0B);
const danger = Color(0xFFEF4444);

ThemeData buildTheme(Brightness b) {
  final dark = b == Brightness.dark;
  final scheme = ColorScheme.fromSeed(seedColor: accent, brightness: b).copyWith(
    surface: dark ? const Color(0xFF0F1115) : const Color(0xFFF7F8FA),
    surfaceContainerLow: dark ? const Color(0xFF161920) : Colors.white,
    surfaceContainer: dark ? const Color(0xFF1C2029) : const Color(0xFFF0F2F5),
    outlineVariant: dark ? const Color(0xFF2A2F3A) : const Color(0xFFE3E6EB),
  );
  return ThemeData(
    useMaterial3: true,
    colorScheme: scheme,
    scaffoldBackgroundColor: scheme.surface,
    cardTheme: CardThemeData(
      color: scheme.surfaceContainerLow,
      elevation: 0,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16), side: BorderSide(color: scheme.outlineVariant)),
    ),
    dividerTheme: DividerThemeData(color: scheme.outlineVariant, space: 1),
    sliderTheme: const SliderThemeData(showValueIndicator: ShowValueIndicator.onDrag),
  );
}

String usd(double v) {
  if (v < 0) return '−${usd(-v)}';
  return v >= 100 ? '\$${v.toStringAsFixed(0)}' : (v >= 1 ? '\$${v.toStringAsFixed(2)}' : '\$${v.toStringAsFixed(v >= 0.1 ? 2 : 3)}');
}
String compact(double v) => v >= 1e6 ? '${(v / 1e6).toStringAsFixed(1)}M' : (v >= 1e3 ? '${(v / 1e3).toStringAsFixed(1)}K' : v.toStringAsFixed(0));
String hhmm(DateTime d) => '${d.day.toString().padLeft(2, '0')}.${d.month.toString().padLeft(2, '0')} ${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';

class Section extends StatelessWidget {
  const Section({super.key, required this.title, required this.child, this.trailing, this.padding = const EdgeInsets.all(20)});
  final String title;
  final Widget child;
  final Widget? trailing;
  final EdgeInsets padding;
  @override
  Widget build(BuildContext context) {
    final tt = Theme.of(context).textTheme;
    return Card(
      child: Padding(
        padding: padding,
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [Expanded(child: Text(title, style: tt.titleSmall?.copyWith(fontWeight: FontWeight.w600))), if (trailing != null) trailing!]),
          const SizedBox(height: 16),
          child,
        ]),
      ),
    );
  }
}

class StatTile extends StatelessWidget {
  const StatTile({super.key, required this.label, required this.value, this.delta, this.icon});
  final String label;
  final String value;
  final String? delta; // "+12 %" or "-3 %"
  final IconData? icon;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final positive = delta == null || !delta!.startsWith('-');
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(18),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            if (icon != null) ...[Icon(icon, size: 16, color: cs.onSurfaceVariant), const SizedBox(width: 6)],
            Flexible(child: Text(label, style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant), overflow: TextOverflow.ellipsis)),
          ]),
          const SizedBox(height: 10),
          Text(value, style: tt.headlineSmall?.copyWith(fontWeight: FontWeight.w700, fontFeatures: const [FontFeature.tabularFigures()])),
          if (delta != null) ...[
            const SizedBox(height: 4),
            Text(delta!, style: tt.bodySmall?.copyWith(color: positive ? accent : danger, fontWeight: FontWeight.w600)),
          ],
        ]),
      ),
    );
  }
}

/// A 270° arc gauge: value 0..1, colour turns amber and red above the thresholds.
class Gauge extends StatelessWidget {
  const Gauge({super.key, required this.value, required this.label, required this.center, this.warnAt = 0.8, this.dangerAt = 0.92});
  final double value;
  final String label;
  final String center;
  final double warnAt;
  final double dangerAt;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final color = value >= dangerAt ? danger : (value >= warnAt ? warn : accent);
    return Column(mainAxisSize: MainAxisSize.min, children: [
      SizedBox(
        width: 96,
        height: 96,
        child: TweenAnimationBuilder<double>(
          tween: Tween(end: value.clamp(0, 1)),
          duration: const Duration(milliseconds: 600),
          curve: Curves.easeOutCubic,
          builder: (context, v, _) => CustomPaint(
            painter: _GaugePainter(v, color, cs.surfaceContainer),
            child: Center(child: Text(center, style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700, fontFeatures: const [FontFeature.tabularFigures()]))),
          ),
        ),
      ),
      const SizedBox(height: 8),
      Text(label, style: Theme.of(context).textTheme.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
    ]);
  }
}

class _GaugePainter extends CustomPainter {
  _GaugePainter(this.v, this.color, this.track);
  final double v;
  final Color color;
  final Color track;
  @override
  void paint(Canvas canvas, Size size) {
    final rect = Offset.zero & size;
    const start = pi * 0.75;
    const sweep = pi * 1.5;
    final base = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 10
      ..strokeCap = StrokeCap.round;
    canvas.drawArc(rect.deflate(8), start, sweep, false, base..color = track);
    if (v > 0) canvas.drawArc(rect.deflate(8), start, sweep * v, false, base..color = color);
  }

  @override
  bool shouldRepaint(_GaugePainter old) => old.v != v || old.color != color;
}

/// Bars with a hover/tap tooltip: one bar per value, labels under the first, middle and last bar.
class BarChart extends StatefulWidget {
  const BarChart({super.key, required this.values, required this.labels, required this.format, this.height = 180});
  final List<double> values;
  final List<String> labels;
  final String Function(double) format;
  final double height;
  @override
  State<BarChart> createState() => _BarChartState();
}

class _BarChartState extends State<BarChart> {
  int? _hover;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final maxV = widget.values.fold<double>(0, max);
    return LayoutBuilder(builder: (context, c) {
      final n = widget.values.length;
      final slot = c.maxWidth / n;
      int? at(Offset p) => (p.dx / slot).floor().clamp(0, n - 1);
      return Column(children: [
        SizedBox(
          height: 22,
          child: _hover == null
              ? null
              : Align(alignment: Alignment.centerLeft, child: Text('${widget.labels[_hover!]}  ·  ${widget.format(widget.values[_hover!])}', style: tt.bodySmall?.copyWith(fontWeight: FontWeight.w600))),
        ),
        MouseRegion(
          onHover: (e) => setState(() => _hover = at(e.localPosition)),
          onExit: (_) => setState(() => _hover = null),
          child: GestureDetector(
            onTapDown: (d) => setState(() => _hover = at(d.localPosition)),
            child: SizedBox(
              height: widget.height,
              width: c.maxWidth,
              child: CustomPaint(painter: _BarsPainter(widget.values, maxV, _hover, accent, cs.surfaceContainer, cs.outlineVariant)),
            ),
          ),
        ),
        const SizedBox(height: 6),
        Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
          for (final i in [0, n ~/ 2, n - 1]) Text(widget.labels[i], style: tt.labelSmall?.copyWith(color: cs.onSurfaceVariant)),
        ]),
      ]);
    });
  }
}

class _BarsPainter extends CustomPainter {
  _BarsPainter(this.values, this.maxV, this.hover, this.color, this.track, this.grid);
  final List<double> values;
  final double maxV;
  final int? hover;
  final Color color;
  final Color track;
  final Color grid;
  @override
  void paint(Canvas canvas, Size size) {
    final g = Paint()..color = grid..strokeWidth = 1;
    for (var i = 1; i <= 3; i++) {
      final y = size.height * i / 4;
      canvas.drawLine(Offset(0, y), Offset(size.width, y), g);
    }
    final slot = size.width / values.length;
    final w = max(2.0, slot * 0.62);
    for (var i = 0; i < values.length; i++) {
      final h = maxV == 0 ? 0.0 : size.height * values[i] / maxV;
      final x = i * slot + (slot - w) / 2;
      final r = RRect.fromRectAndCorners(Rect.fromLTWH(x, size.height - h, w, h), topLeft: const Radius.circular(4), topRight: const Radius.circular(4));
      canvas.drawRRect(r, Paint()..color = hover == null || hover == i ? color : color.withValues(alpha: 0.45));
    }
  }

  @override
  bool shouldRepaint(_BarsPainter old) => old.values != values || old.hover != hover;
}

/// A small line chart with an area fill, for cumulative or per-day series.
class LineChart extends StatelessWidget {
  const LineChart({super.key, required this.values, this.height = 64, this.color = accent});
  final List<double> values;
  final double height;
  final Color color;
  @override
  Widget build(BuildContext context) => SizedBox(height: height, width: double.infinity, child: CustomPaint(painter: _LinePainter(values, color)));
}

class _LinePainter extends CustomPainter {
  _LinePainter(this.values, this.color);
  final List<double> values;
  final Color color;
  @override
  void paint(Canvas canvas, Size size) {
    if (values.length < 2) return;
    final maxV = values.reduce(max), minV = values.reduce(min);
    final span = (maxV - minV) == 0 ? 1 : (maxV - minV);
    Offset p(int i) => Offset(size.width * i / (values.length - 1), size.height - (values[i] - minV) / span * (size.height - 4) - 2);
    final line = Path()..moveTo(p(0).dx, p(0).dy);
    for (var i = 1; i < values.length; i++) {
      line.lineTo(p(i).dx, p(i).dy);
    }
    final area = Path.from(line)
      ..lineTo(size.width, size.height)
      ..lineTo(0, size.height)
      ..close();
    canvas.drawPath(area, Paint()..shader = LinearGradient(begin: Alignment.topCenter, end: Alignment.bottomCenter, colors: [color.withValues(alpha: 0.28), color.withValues(alpha: 0)]).createShader(Offset.zero & size));
    canvas.drawPath(line, Paint()..color = color..style = PaintingStyle.stroke..strokeWidth = 2..strokeJoin = StrokeJoin.round);
  }

  @override
  bool shouldRepaint(_LinePainter old) => old.values != values;
}

class Pill extends StatelessWidget {
  const Pill(this.text, {super.key, required this.color, this.icon});
  final String text;
  final Color color;
  final IconData? icon;
  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
        decoration: BoxDecoration(color: color.withValues(alpha: 0.14), borderRadius: BorderRadius.circular(99)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (icon != null) ...[Icon(icon, size: 14, color: color), const SizedBox(width: 4)],
          Flexible(child: Text(text, overflow: TextOverflow.ellipsis, style: Theme.of(context).textTheme.labelMedium?.copyWith(color: color, fontWeight: FontWeight.w600))),
        ]),
      );
}

/// Lays children in a responsive grid: as many columns of at least [minWidth] as fit.
class ResponsiveGrid extends StatelessWidget {
  const ResponsiveGrid({super.key, required this.children, this.minWidth = 220, this.gap = 16});
  final List<Widget> children;
  final double minWidth;
  final double gap;
  @override
  Widget build(BuildContext context) => LayoutBuilder(builder: (context, c) {
        final cols = max(1, ((c.maxWidth + gap) / (minWidth + gap)).floor());
        final w = (c.maxWidth - gap * (cols - 1)) / cols;
        return Wrap(spacing: gap, runSpacing: gap, children: [for (final ch in children) SizedBox(width: w, child: ch)]);
      });
}
