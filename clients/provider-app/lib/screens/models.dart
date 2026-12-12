import 'package:flutter/material.dart';

import '../data/fit.dart';
import '../data/gguf.dart';
import '../data/models.dart';
import '../data/source.dart';
import '../i18n.dart';
import '../ui.dart';

class ModelsScreen extends StatefulWidget {
  const ModelsScreen({super.key, required this.source});
  final ProviderSource source;
  @override
  State<ModelsScreen> createState() => _ModelsScreenState();
}

class _ModelsScreenState extends State<ModelsScreen> {
  bool _fitsOnly = false;
  int _context = 8192;

  @override
  Widget build(BuildContext context) {
    final s = widget.source.snapshot;
    final free = s.gpu.vramTotalGb - 0.5;
    return DefaultTabController(
      length: 2,
      child: Column(children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(24, 16, 24, 0),
          child: Row(children: [
            Expanded(child: TabBar(isScrollable: true, tabAlignment: TabAlignment.start, tabs: [Tab(text: t(context, 'models.tab_registry')), Tab(text: t(context, 'models.tab_mine'))])),
            Text('${t(context, 'models.context')}: '),
            DropdownButton<int>(
              value: _context,
              underline: const SizedBox(),
              items: [for (final c in const [2048, 4096, 8192, 16384, 32768]) DropdownMenuItem(value: c, child: Text('${c ~/ 1024}K'))],
              onChanged: (v) => setState(() => _context = v ?? 8192),
            ),
          ]),
        ),
        Expanded(
          child: TabBarView(children: [
            ListView(padding: const EdgeInsets.all(24), children: [
              Row(children: [
                Switch(value: _fitsOnly, onChanged: (v) => setState(() => _fitsOnly = v)),
                const SizedBox(width: 8),
                Flexible(child: Text(t(context, 'models.fits_only'))),
              ]),
              const SizedBox(height: 12),
              ResponsiveGrid(minWidth: 330, children: [
                for (final m in s.models.where((m) => !m.mine))
                  if (!_fitsOnly || m.layers == 0 || bestFit(m, freeVramGb: free, bandwidthGbs: s.gpu.bandwidthGbs, context: _context).mode != FitMode.none)
                    _ModelCard(model: m, source: widget.source, free: free, bandwidth: s.gpu.bandwidthGbs, contextLen: _context),
              ]),
              const SizedBox(height: 16),
              Text(t(context, 'models.engine_setup'), style: Theme.of(context).textTheme.bodySmall?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant)),
            ]),
            if (s.demo)
              _MineTab(source: widget.source, free: free, contextLen: _context)
            else
              Center(child: Padding(padding: const EdgeInsets.all(24), child: Text(t(context, 'models.engine_setup')))),
          ]),
        ),
      ]),
    );
  }
}

class _FitBadge extends StatelessWidget {
  const _FitBadge(this.f);
  final FitResult f;
  @override
  Widget build(BuildContext context) {
    final (label, color, icon) = switch (f.mode) {
      FitMode.full => (t(context, 'fit.full'), accent, Icons.check_circle_outline),
      FitMode.partial => (t(context, 'fit.partial'), warn, Icons.swap_vert),
      FitMode.none => (t(context, 'fit.none'), danger, Icons.block),
    };
    return Pill(label, color: color, icon: icon);
  }
}

class _ModelCard extends StatelessWidget {
  const _ModelCard({required this.model, required this.source, required this.free, required this.bandwidth, required this.contextLen});
  final RegistryModel model;
  final ProviderSource source;
  final double free;
  final double bandwidth;
  final int contextLen;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final known = model.layers > 0;
    final f = known ? bestFit(model, freeVramGb: free, bandwidthGbs: bandwidth, context: contextLen) : const FitResult(FitMode.full, 0, 1, 0, '');
    final m = model;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(18),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(child: Text(m.name, style: tt.titleSmall?.copyWith(fontWeight: FontWeight.w600))),
            if (m.loaded) Pill(t(context, 'models.loaded'), color: accent, icon: Icons.memory) else if (m.installed) Pill(t(context, 'models.installed'), color: cs.primary),
          ]),
          const SizedBox(height: 4),
          Text(known ? '${m.fileGb != null ? '${m.fileGb!.toStringAsFixed(1)} GB' : '${m.paramsB} B'} · ${m.license}' : '${m.source} · ${m.license}', style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          const SizedBox(height: 12),
          if (known) Wrap(spacing: 8, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
            _FitBadge(f),
            if (f.mode != FitMode.none) Text('${f.quant == 'file' ? '' : '${f.quant} · '}${t(context, 'fit.need')} ${f.needGb.toStringAsFixed(1)} GB · ~${f.tokPerSec.round()} ${t(context, 'misc.tok_s')} (${t(context, 'fit.estimate')})', style: tt.bodySmall),
            if (f.mode == FitMode.none) Text('${t(context, 'fit.need')} ${f.needGb.toStringAsFixed(1)} GB', style: tt.bodySmall),
          ]),
          if (m.downloadProgress != null) ...[const SizedBox(height: 12), LinearProgressIndicator(value: m.downloadProgress, color: accent)],
          const SizedBox(height: 12),
          Align(
            alignment: Alignment.centerRight,
            child: Wrap(spacing: 8, children: [
              if (source.snapshot.demo && !m.installed && m.downloadProgress == null)
                OutlinedButton.icon(onPressed: f.mode == FitMode.none ? null : () => source.installModel(m.id), icon: const Icon(Icons.download, size: 18), label: Text(t(context, 'action.install'))),
              if (source.snapshot.demo && m.installed && !m.loaded) FilledButton.icon(onPressed: f.mode == FitMode.none ? null : () => source.loadModel(m.id), icon: const Icon(Icons.memory, size: 18), label: Text(t(context, 'action.load'))),
            ]),
          ),
        ]),
      ),
    );
  }
}

class _MineTab extends StatefulWidget {
  const _MineTab({required this.source, required this.free, required this.contextLen});
  final ProviderSource source;
  final double free;
  final int contextLen;
  @override
  State<_MineTab> createState() => _MineTabState();
}

class _MineTabState extends State<_MineTab> {
  final _path = TextEditingController();
  final _name = TextEditingController();
  final _license = TextEditingController(text: 'Proprietary, inference only');
  GgufInfo? _info;
  String? _sha;
  String? _error;
  bool _busy = false;

  Future<void> _read() async {
    setState(() {
      _busy = true;
      _error = null;
      _info = null;
      _sha = null;
    });
    try {
      final path = _path.text.trim().replaceAll('"', '');
      final info = readGguf(path);
      final sha = await sha256File(path);
      setState(() {
        _info = info;
        _sha = sha;
        if (_name.text.isEmpty) _name.text = info.name ?? path.split(RegExp(r'[\\/]')).last;
      });
    } catch (e) {
      setState(() => _error = '$e');
    } finally {
      setState(() => _busy = false);
    }
  }

  Future<void> _add() async {
    final i = _info!;
    final id = 'my-${_sha!.substring(0, 12)}';
    await widget.source.addOwnModel(RegistryModel(
      id: id, name: _name.text.trim(), paramsB: i.params / 1e9, layers: i.layers, kvHeads: i.kvHeads, headDim: i.headDim,
      license: _license.text.trim(), source: 'local: ${_path.text.trim()}', installed: true, mine: true, shareMode: ShareMode.onlyMyGpu,
      sha256: _sha, fileGb: i.fileBytes / (1024 * 1024 * 1024), path: _path.text.trim(),
    ));
    setState(() {
      _info = null;
      _sha = null;
      _path.clear();
      _name.clear();
    });
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final s = widget.source.snapshot;
    final mine = s.models.where((m) => m.mine).toList();
    final info = _info;
    return ListView(padding: const EdgeInsets.all(24), children: [
      Text(t(context, 'mine.intro'), style: tt.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      const SizedBox(height: 16),
      Section(
        title: t(context, 'mine.add'),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(child: TextField(controller: _path, decoration: InputDecoration(labelText: t(context, 'mine.path'), hintText: r'D:\models\my-model.Q5_K_M.gguf', border: const OutlineInputBorder()))),
            const SizedBox(width: 12),
            FilledButton.tonal(onPressed: _busy ? null : _read, child: Text(t(context, 'mine.read'))),
          ]),
          if (_busy) ...[const SizedBox(height: 12), Row(children: [const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2)), const SizedBox(width: 10), Text(t(context, 'mine.reading'))])],
          if (_error != null) ...[const SizedBox(height: 12), Text(_error!, style: tt.bodySmall?.copyWith(color: danger))],
          if (info != null) ...[
            const SizedBox(height: 16),
            Wrap(spacing: 24, runSpacing: 8, children: [
              Text('${t(context, 'mine.arch')}: ${info.architecture}, ${info.layers} ${t(context, 'mine.layers')}, KV ${info.kvHeads}/${info.heads}'),
              Text('${t(context, 'mine.params')}: ${(info.params / 1e9).toStringAsFixed(2)} B'),
              Text('${(info.fileBytes / (1 << 30)).toStringAsFixed(2)} GB'),
              SelectableText('SHA-256: ${_sha ?? '…'}', style: const TextStyle(fontFamily: 'monospace', fontSize: 12)),
            ]),
            const SizedBox(height: 12),
            Row(children: [
              Expanded(child: TextField(controller: _name, decoration: InputDecoration(labelText: t(context, 'mine.name'), border: const OutlineInputBorder()))),
              const SizedBox(width: 12),
              Expanded(child: TextField(controller: _license, decoration: InputDecoration(labelText: t(context, 'mine.license'), border: const OutlineInputBorder()))),
            ]),
            const SizedBox(height: 12),
            Align(alignment: Alignment.centerRight, child: FilledButton.icon(onPressed: _sha == null ? null : _add, icon: const Icon(Icons.add), label: Text(t(context, 'mine.add')))),
          ],
        ]),
      ),
      const SizedBox(height: 16),
      if (mine.isEmpty) Text(t(context, 'mine.empty'), style: tt.bodyMedium?.copyWith(color: cs.onSurfaceVariant)),
      for (final m in mine) ...[_OwnModelCard(model: m, source: widget.source, free: widget.free, bandwidth: s.gpu.bandwidthGbs, contextLen: widget.contextLen), const SizedBox(height: 16)],
    ]);
  }
}

class _OwnModelCard extends StatelessWidget {
  const _OwnModelCard({required this.model, required this.source, required this.free, required this.bandwidth, required this.contextLen});
  final RegistryModel model;
  final ProviderSource source;
  final double free;
  final double bandwidth;
  final int contextLen;

  // Reference cards for "fits on": what a buyer or another provider would need.
  static const _cards = [('8 GB', 7.5, 256.0), ('12 GB', 11.7, 360.0), ('16 GB', 15.7, 288.0), ('24 GB', 23.7, 936.0)];

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final m = model;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          _ModelCard(model: m, source: source, free: free, bandwidth: bandwidth, contextLen: contextLen),
          const SizedBox(height: 16),
          if (m.description != null) Text(m.description!, style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          if (m.sha256 != null) SelectableText('SHA-256: ${m.sha256}', style: tt.bodySmall?.copyWith(fontFamily: 'monospace')),
          const SizedBox(height: 16),
          Text(t(context, 'share.title'), style: tt.titleSmall?.copyWith(fontWeight: FontWeight.w600)),
          const SizedBox(height: 8),
          SegmentedButton<ShareMode>(
            segments: [
              ButtonSegment(value: ShareMode.onlyMyGpu, icon: const Icon(Icons.lock_outline), label: Text(t(context, 'share.only_mine'))),
              ButtonSegment(value: ShareMode.anyProvider, icon: const Icon(Icons.hub_outlined), label: Text(t(context, 'share.any'))),
            ],
            selected: {m.shareMode},
            onSelectionChanged: (v) => source.setSharing(m.id, v.first, v.first == ShareMode.anyProvider ? (m.royaltyPerM ?? 0.20) : null),
          ),
          const SizedBox(height: 8),
          Text(t(context, m.shareMode == ShareMode.onlyMyGpu ? 'share.only_mine_hint' : 'share.any_hint'), style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
          if (m.shareMode == ShareMode.anyProvider) ...[
            const SizedBox(height: 12),
            Row(children: [
              Text('${t(context, 'share.royalty')}: ', style: tt.bodyMedium),
              Text(usd(m.royaltyPerM ?? 0), style: tt.titleMedium?.copyWith(fontWeight: FontWeight.w700, color: accent)),
              Expanded(child: Slider(value: (m.royaltyPerM ?? 0).clamp(0, 2), max: 2, divisions: 40, label: usd(m.royaltyPerM ?? 0), onChanged: (v) => source.setSharing(m.id, m.shareMode, v))),
            ]),
            const SizedBox(height: 8),
            Wrap(spacing: 8, runSpacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
              Text('${t(context, 'share.fits_on')}:', style: tt.bodySmall),
              for (final (label, freeGb, bw) in _cards)
                Builder(builder: (context) {
                  final f = bestFit(m, freeVramGb: freeGb, bandwidthGbs: bw, context: contextLen);
                  final color = switch (f.mode) { FitMode.full => accent, FitMode.partial => warn, FitMode.none => danger };
                  return Pill(f.mode == FitMode.none ? label : '$label ~${f.tokPerSec.round()} ${t(context, 'misc.tok_s')}', color: color);
                }),
            ]),
          ],
        ]),
      ),
    );
  }
}
