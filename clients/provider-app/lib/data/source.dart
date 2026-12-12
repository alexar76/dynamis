/// Where the app gets its data. [AgentSource] talks to the local provider agent (`dynamis serve`) on 127.0.0.1;
/// [DemoSource] makes up a believable laptop so the screens can be seen before the agent runs. The UI always says
/// which one it shows: demo numbers are never presented as earnings.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:flutter/foundation.dart';

import 'models.dart';

abstract class ProviderSource extends ChangeNotifier {
  Snapshot get snapshot;
  Future<void> setStatus(ProviderStatus status);
  Future<void> setTariff(Tariff tariff);
  Future<void> setSchedule(Schedule schedule);
  Future<void> installModel(String id);
  Future<void> loadModel(String id);
  /// Register the owner's own model file (read from its GGUF header) for sale.
  Future<void> addOwnModel(RegistryModel model);
  /// How the owner's model may be used and what others pay the owner per 1M output tokens.
  Future<void> setSharing(String id, ShareMode mode, double? royaltyPerM);
}

const _registry = <RegistryModel>[
  RegistryModel(id: 'llama-3.1-8b-instruct', name: 'Llama 3.1 8B Instruct', paramsB: 8.0, layers: 32, kvHeads: 8, headDim: 128, license: 'Llama 3.1', source: 'hf: bartowski/Meta-Llama-3.1-8B-Instruct-GGUF', installed: true, loaded: true),
  RegistryModel(id: 'qwen2.5-7b-instruct', name: 'Qwen2.5 7B Instruct', paramsB: 7.6, layers: 28, kvHeads: 4, headDim: 128, license: 'Apache-2.0', source: 'hf: Qwen/Qwen2.5-7B-Instruct-GGUF', installed: true),
  RegistryModel(id: 'mistral-7b-instruct-v0.3', name: 'Mistral 7B Instruct v0.3', paramsB: 7.2, layers: 32, kvHeads: 8, headDim: 128, license: 'Apache-2.0', source: 'hf: bartowski/Mistral-7B-Instruct-v0.3-GGUF'),
  RegistryModel(id: 'gemma-2-9b-it', name: 'Gemma 2 9B', paramsB: 9.2, layers: 42, kvHeads: 8, headDim: 256, license: 'Gemma', source: 'hf: bartowski/gemma-2-9b-it-GGUF'),
  RegistryModel(id: 'qwen2.5-14b-instruct', name: 'Qwen2.5 14B Instruct', paramsB: 14.8, layers: 48, kvHeads: 8, headDim: 128, license: 'Apache-2.0', source: 'hf: Qwen/Qwen2.5-14B-Instruct-GGUF'),
  RegistryModel(id: 'llama-2-13b-chat', name: 'Llama 2 13B Chat', paramsB: 13.0, layers: 40, kvHeads: 40, headDim: 128, license: 'Llama 2', source: 'hf: TheBloke/Llama-2-13B-chat-GGUF'),
  RegistryModel(id: 'qwen2.5-32b-instruct', name: 'Qwen2.5 32B Instruct', paramsB: 32.8, layers: 64, kvHeads: 8, headDim: 128, license: 'Apache-2.0', source: 'hf: Qwen/Qwen2.5-32B-Instruct-GGUF'),
  RegistryModel(id: 'my-support-ft-8b', name: 'Support assistant 8B (my fine-tune)', paramsB: 8.0, layers: 32, kvHeads: 8, headDim: 128, license: 'Proprietary, inference only', source: 'local: D:\\models\\support-ft-8b.Q5_K_M.gguf', installed: true, mine: true, shareMode: ShareMode.onlyMyGpu, sha256: 'demo-not-a-real-hash', fileGb: 5.3, description: 'Llama 3.1 8B fine-tuned on 40k support dialogues'),
  RegistryModel(id: 'llama-3.1-70b-instruct', name: 'Llama 3.1 70B Instruct', paramsB: 70.6, layers: 80, kvHeads: 8, headDim: 128, license: 'Llama 3.1', source: 'hf: bartowski/Meta-Llama-3.1-70B-Instruct-GGUF'),
];

const _tariffs = <Tariff>[
  Tariff(capability: Capability.chat, unitKey: 'unit.per_m_out', price: 0.10, recommendedLow: 0.05, recommendedHigh: 0.15, marketReference: 0.04),
  Tariff(capability: Capability.embed, unitKey: 'unit.per_m_in', price: 0.02, recommendedLow: 0.01, recommendedHigh: 0.03, marketReference: 0.01),
  Tariff(capability: Capability.transcribe, unitKey: 'unit.per_min', price: 0.003, recommendedLow: 0.002, recommendedHigh: 0.004),
  Tariff(capability: Capability.image, unitKey: 'unit.per_image', price: 0.003, recommendedLow: 0.002, recommendedHigh: 0.005, enabled: false),
  Tariff(capability: Capability.session, unitKey: 'unit.per_hour', price: 0.12, recommendedLow: 0.10, recommendedHigh: 0.15, marketReference: 0.07),
  Tariff(capability: Capability.load, unitKey: 'unit.per_load', price: 0.01, recommendedLow: 0.01, recommendedHigh: 0.03),
];

class DemoSource extends ProviderSource {
  DemoSource() {
    _snapshot = _build();
    _timer = Timer.periodic(const Duration(seconds: 2), (_) => _tick());
  }

  final _rng = Random(7);
  late Snapshot _snapshot;
  late final Timer _timer;
  @override
  Snapshot get snapshot => _snapshot;

  Snapshot _build() {
    final now = DateTime.now();
    final history = List.generate(30, (i) {
      final day = DateTime(now.year, now.month, now.day).subtract(Duration(days: 29 - i));
      final tokens = 0.6 + _rng.nextDouble() * 1.4 + (i > 20 ? 0.8 : 0);
      final jobs = 40 + _rng.nextInt(120) + (i > 20 ? 60 : 0);
      return EarningPoint(day, tokens * 0.10 + jobs * 0.0004 + _rng.nextDouble() * 0.05, tokens, jobs);
    });
    const buyers = ['modelmarket.dev', 'hestia.modelmarket.dev', 'hub.attestedmemory.net', 'agent-exec.448c.org'];
    final jobs = List.generate(40, (i) {
      final cap = i % 7 == 3 ? Capability.embed : (i % 11 == 5 ? Capability.session : Capability.chat);
      final tokens = cap == Capability.session ? 0 : 200 + _rng.nextInt(2400);
      final seconds = cap == Capability.session ? 600.0 : tokens / 34 + _rng.nextDouble();
      final usd = cap == Capability.session ? 0.02 : tokens / 1e6 * (cap == Capability.embed ? 0.02 : 0.10);
      return Job(at: now.subtract(Duration(minutes: i * 9 + _rng.nextInt(6))), capability: cap, model: cap == Capability.embed ? 'nomic-embed-text-v1.5' : 'llama-3.1-8b-instruct', buyer: buyers[i % buyers.length], tokens: tokens, seconds: seconds, usd: usd, receiptOk: i != 13);
    });
    final payouts = List.generate(8, (i) => Payout(at: now.subtract(Duration(hours: 6 + i * 23)), usd: 0.05 + _rng.nextDouble() * 0.3, network: 'Base', txHash: '0x${List.generate(64, (_) => '0123456789abcdef'[_rng.nextInt(16)]).join()}', from: buyers[i % buyers.length]));
    return Snapshot(
      demo: true,
      status: ProviderStatus.serving,
      gpu: const GpuStats(name: 'NVIDIA GeForce RTX 4060 Laptop GPU', vramTotalGb: 8, vramUsedGb: 6.2, utilization: 0.72, temperatureC: 71, powerW: 78, powerLimitW: 115, bandwidthGbs: 256),
      history: history,
      tariffs: _tariffs,
      jobs: jobs,
      payouts: payouts,
      models: _registry,
      schedule: const Schedule(alwaysOn: false, startHour: 9, endHour: 23, days: {1, 2, 3, 4, 5, 6, 7}, pauseWhenGaming: true, maxTempC: 83, maxPowerPercent: 0.8, vramShare: 0.9, diskGb: 40, startWithSystem: true),
      reputation: const Reputation(checksPassed: 47, checksTotal: 48, uptime30d: 0.86, deliveries30d: 3120),
      wallet: '0x3f5C…9A21',
      hub: 'hunt.modelmarket.dev',
      publicUrl: 'https://dynamis.modelmarket.dev/p/demo-laptop/',
      measuredTokPerSec: 33.8,
      electricityPerKwh: 0.30,
    );
  }

  void _tick() {
    final s = _snapshot;
    final serving = s.status == ProviderStatus.serving;
    final util = serving ? (0.55 + _rng.nextDouble() * 0.4) : 0.02;
    _snapshot = Snapshot(
      demo: true,
      status: s.status,
      gpu: GpuStats(name: s.gpu.name, vramTotalGb: s.gpu.vramTotalGb, vramUsedGb: serving ? 6.0 + _rng.nextDouble() * 0.4 : 0.6, utilization: util, temperatureC: serving ? 66 + _rng.nextDouble() * 9 : 45, powerW: serving ? 60 + util * 45 : 12, powerLimitW: s.gpu.powerLimitW, bandwidthGbs: s.gpu.bandwidthGbs),
      history: s.history,
      tariffs: s.tariffs,
      jobs: s.jobs,
      payouts: s.payouts,
      models: s.models,
      schedule: s.schedule,
      reputation: s.reputation,
      wallet: s.wallet,
      hub: s.hub,
      publicUrl: s.publicUrl,
      measuredTokPerSec: s.measuredTokPerSec,
      electricityPerKwh: s.electricityPerKwh,
    );
    notifyListeners();
  }

  Snapshot _with({ProviderStatus? status, List<Tariff>? tariffs, Schedule? schedule, List<RegistryModel>? models}) => Snapshot(
        demo: true,
        status: status ?? _snapshot.status,
        gpu: _snapshot.gpu,
        history: _snapshot.history,
        tariffs: tariffs ?? _snapshot.tariffs,
        jobs: _snapshot.jobs,
        payouts: _snapshot.payouts,
        models: models ?? _snapshot.models,
        schedule: schedule ?? _snapshot.schedule,
        reputation: _snapshot.reputation,
        wallet: _snapshot.wallet,
        hub: _snapshot.hub,
        publicUrl: _snapshot.publicUrl,
        measuredTokPerSec: _snapshot.measuredTokPerSec,
        electricityPerKwh: _snapshot.electricityPerKwh,
      );

  @override
  Future<void> setStatus(ProviderStatus status) async {
    _snapshot = _with(status: status);
    notifyListeners();
  }

  @override
  Future<void> setTariff(Tariff tariff) async {
    _snapshot = _with(tariffs: [for (final t in _snapshot.tariffs) t.capability == tariff.capability ? tariff : t]);
    notifyListeners();
  }

  @override
  Future<void> setSchedule(Schedule schedule) async {
    _snapshot = _with(schedule: schedule);
    notifyListeners();
  }

  RegistryModel _copy(RegistryModel m, {bool? installed, bool? loaded, double? progress, bool clearProgress = false, ShareMode? shareMode, double? royalty, bool setRoyalty = false}) => RegistryModel(
        id: m.id, name: m.name, paramsB: m.paramsB, layers: m.layers, kvHeads: m.kvHeads, headDim: m.headDim, license: m.license, source: m.source,
        installed: installed ?? m.installed, loaded: loaded ?? m.loaded, downloadProgress: clearProgress ? null : (progress ?? m.downloadProgress),
        mine: m.mine, shareMode: shareMode ?? m.shareMode, royaltyPerM: setRoyalty ? royalty : m.royaltyPerM, sha256: m.sha256, fileGb: m.fileGb, path: m.path, description: m.description);

  @override
  Future<void> addOwnModel(RegistryModel model) async {
    _snapshot = _with(models: [model, ..._snapshot.models.where((m) => m.id != model.id)]);
    notifyListeners();
  }

  @override
  Future<void> setSharing(String id, ShareMode mode, double? royaltyPerM) async {
    _snapshot = _with(models: [for (final m in _snapshot.models) m.id == id ? _copy(m, shareMode: mode, royalty: royaltyPerM, setRoyalty: true) : m]);
    notifyListeners();
  }

  @override
  Future<void> installModel(String id) async {
    for (var p = 0.0; p <= 1.0; p += 0.1) {
      _snapshot = _with(models: [for (final m in _snapshot.models) m.id == id ? _copy(m, progress: p) : m]);
      notifyListeners();
      await Future<void>.delayed(const Duration(milliseconds: 250));
    }
    _snapshot = _with(models: [for (final m in _snapshot.models) m.id == id ? _copy(m, installed: true, clearProgress: true) : m]);
    notifyListeners();
  }

  @override
  Future<void> loadModel(String id) async {
    _snapshot = _with(models: [for (final m in _snapshot.models) _copy(m, loaded: m.id == id)]);
    notifyListeners();
  }

  @override
  void dispose() {
    _timer.cancel();
    super.dispose();
  }
}

/// The local provider agent (`dynamis-agent`, 127.0.0.1:7841). The app starts the agent that ships next to it when
/// none is running, reads its token from ~/.dynamis/app-token, and polls one snapshot every 2 s.
class AgentSource extends ProviderSource {
  AgentSource._(this.base, this.token, this._snapshot) {
    _timer = Timer.periodic(const Duration(seconds: 2), (_) => refresh());
  }
  final Uri base;
  final String token;
  Snapshot _snapshot;
  late final Timer _timer;
  final _http = HttpClient()..connectionTimeout = const Duration(seconds: 3);
  bool connected = true;
  bool _refreshing = false;
  bool _disposed = false;

  static String get home => Platform.environment['DYNAMIS_HOME'] ?? '${Platform.environment['HOME'] ?? Platform.environment['USERPROFILE']}${Platform.pathSeparator}.dynamis';

  /// The agent binary shipped with the app: next to the app's executable (Windows, Linux, macOS Contents/MacOS).
  static String? bundledAgent() {
    final dir = File(Platform.resolvedExecutable).parent.path;
    final name = Platform.isWindows ? 'dynamis-agent.exe' : 'dynamis-agent';
    final f = File('$dir${Platform.pathSeparator}$name');
    return f.existsSync() ? f.path : null;
  }

  /// Connect to a running agent, or start the bundled one and wait for it. Null: no agent (the app shows demo data).
  static Future<AgentSource?> connect({Uri? base}) async {
    final uri = base ?? Uri.parse('http://127.0.0.1:7841');
    for (var attempt = 0; attempt < 2; attempt++) {
      final tokenFile = File('$home${Platform.pathSeparator}app-token');
      if (tokenFile.existsSync()) {
        final token = tokenFile.readAsStringSync().trim();
        try {
          final snap = await _fetch(uri, token);
          return AgentSource._(uri, token, snap);
        } catch (_) {/* not running yet */}
      }
      if (attempt == 0) {
        final agent = bundledAgent();
        if (agent == null) return null;
        await Process.start(agent, const [], mode: ProcessStartMode.detached);
        for (var i = 0; i < 20; i++) {
          await Future<void>.delayed(const Duration(milliseconds: 500));
          if (File('$home${Platform.pathSeparator}app-token').existsSync()) {
            try {
              final t = File('$home${Platform.pathSeparator}app-token').readAsStringSync().trim();
              return AgentSource._(uri, t, await _fetch(uri, t));
            } catch (_) {}
          }
        }
      }
    }
    return null;
  }

  static Future<Snapshot> _fetch(Uri base, String token) async {
    final c = HttpClient()..connectionTimeout = const Duration(seconds: 2);
    try {
      final req = await c.getUrl(base.resolve('/v1/snapshot'));
      req.headers.set(HttpHeaders.authorizationHeader, 'Bearer $token');
      final res = await req.close().timeout(const Duration(seconds: 10));
      final text = await res.transform(utf8.decoder).join().timeout(const Duration(seconds: 4));
      if (res.statusCode != 200) throw HttpException('agent answered ${res.statusCode}');
      return decodeSnapshot(jsonDecode(text) as Map<String, dynamic>);
    } finally {
      c.close(force: true);
    }
  }

  @override
  Snapshot get snapshot => _snapshot;

  Future<void> refresh() async {
    if (_refreshing || _disposed) return;
    _refreshing = true;
    try {
      _snapshot = await _fetch(base, token);
      connected = true;
    } catch (_) {
      connected = false;
    } finally {
      _refreshing = false;
    }
    if (!_disposed) notifyListeners();
  }

  Future<void> _post(String path, Object body) async {
    final req = await _http.postUrl(base.resolve(path));
    req.headers.set(HttpHeaders.authorizationHeader, 'Bearer $token');
    req.headers.contentType = ContentType.json;
    req.write(jsonEncode(body));
    final res = await req.close().timeout(const Duration(seconds: 10));
    await res.drain<void>().timeout(const Duration(seconds: 4));
    if (res.statusCode >= 300) throw HttpException('agent answered ${res.statusCode}');
    await refresh();
  }

  @override
  Future<void> setStatus(ProviderStatus status) => _post('/v1/status', {'status': status.name});
  @override
  Future<void> setTariff(Tariff t) => _post('/v1/tariffs', {'capability': t.capability.id, 'price': t.price, 'enabled': t.enabled});
  @override
  Future<void> setSchedule(Schedule s) => _post('/v1/schedule', {
        'alwaysOn': s.alwaysOn, 'startHour': s.startHour, 'endHour': s.endHour, 'days': s.days.toList()..sort(),
        'pauseWhenGaming': s.pauseWhenGaming, 'maxTempC': s.maxTempC, 'maxPowerPercent': s.maxPowerPercent,
        'vramShare': s.vramShare, 'diskGb': s.diskGb, 'startWithSystem': s.startWithSystem,
      });
  // Downloads, own models and sharing go through the agent in the next agent version; until then they are no-ops here.
  @override
  Future<void> installModel(String id) async {}
  @override
  Future<void> loadModel(String id) async {}
  @override
  Future<void> addOwnModel(RegistryModel model) async {}
  @override
  Future<void> setSharing(String id, ShareMode mode, double? royaltyPerM) async {}

  @override
  void dispose() {
    _disposed = true;
    _timer.cancel();
    _http.close(force: true);
    super.dispose();
  }
}

double _d(Object? v, [double fallback = 0]) => v is num ? v.toDouble() : fallback;

/// The agent's JSON snapshot into the app's model. Engine models carry no architecture, so they get no fit estimate;
/// catalogue models the engine does not have are listed after them, as in demo mode.
Snapshot decodeSnapshot(Map<String, dynamic> j) {
  final g = (j['gpu'] as Map?)?.cast<String, dynamic>() ?? const {};
  final engineModels = [
    for (final m in (j['models'] as List? ?? const []).cast<Map<String, dynamic>>())
      RegistryModel(
        id: '${m['id']}', name: '${m['name'] ?? m['id']}', paramsB: 0, layers: 0, kvHeads: 0, headDim: 0,
        license: [if (m['arch'] != null) '${m['arch']}', if (m['quant'] != null) '${m['quant']}'].join(' · '),
        source: '${m['engine'] ?? ''}', installed: true, loaded: m['loaded'] == true,
      ),
  ];
  final have = engineModels.map((m) => m.id).toSet();
  final sch = (j['schedule'] as Map?)?.cast<String, dynamic>() ?? const {};
  final rep = (j['reputation'] as Map?)?.cast<String, dynamic>() ?? const {};
  ProviderStatus status = ProviderStatus.values.firstWhere((s) => s.name == j['status'], orElse: () => ProviderStatus.offline);
  return Snapshot(
    demo: false,
    status: status,
    gpu: GpuStats(name: '${g['name'] ?? ''}', vramTotalGb: _d(g['vramTotalGb']), vramUsedGb: _d(g['vramUsedGb']), utilization: _d(g['utilization']),
        temperatureC: _d(g['temperatureC']), powerW: _d(g['powerW']), powerLimitW: _d(g['powerLimitW']), bandwidthGbs: _d(g['bandwidthGbs'], 100)),
    history: [
      for (final h in (j['history'] as List? ?? const []).cast<Map<String, dynamic>>())
        EarningPoint(DateTime.parse('${h['day']}'), _d(h['usd']), _d(h['tokensM']), (h['jobs'] as num? ?? 0).toInt()),
    ],
    tariffs: [
      for (final t in _tariffs)
        if (t.capability == Capability.chat) () {
          final live = (j['tariffs'] as List? ?? const []).cast<Map<String, dynamic>>().where((x) => x['capability'] == 'chat').firstOrNull;
          return live == null ? t : t.copyWith(price: _d(live['price'], t.price));
        }() else t.copyWith(enabled: false),
    ],
    jobs: [
      for (final x in (j['jobs'] as List? ?? const []).cast<Map<String, dynamic>>())
        Job(at: DateTime.parse('${x['at']}').toLocal(), capability: x['capability'] == 'embed' ? Capability.embed : Capability.chat, model: '${x['model']}',
            buyer: '${x['buyer']}', tokens: (x['tokens'] as num? ?? 0).toInt(), seconds: _d(x['seconds']), usd: _d(x['usd']), receiptOk: x['receiptOk'] == true),
    ],
    payouts: const [],
    models: [...engineModels, ..._registry.where((m) => !m.mine && !have.contains(m.id)).map((m) => RegistryModel(
        id: m.id, name: m.name, paramsB: m.paramsB, layers: m.layers, kvHeads: m.kvHeads, headDim: m.headDim, license: m.license, source: m.source))],
    schedule: Schedule(
      alwaysOn: sch['alwaysOn'] == true, startHour: (sch['startHour'] as num? ?? 9).toInt(), endHour: (sch['endHour'] as num? ?? 23).toInt(),
      days: {for (final d in (sch['days'] as List? ?? const [1, 2, 3, 4, 5, 6, 7])) (d as num).toInt()},
      pauseWhenGaming: sch['pauseWhenGaming'] == true, maxTempC: _d(sch['maxTempC'], 83), maxPowerPercent: _d(sch['maxPowerPercent'], 0.8),
      vramShare: _d(sch['vramShare'], 0.9), diskGb: _d(sch['diskGb'], 40), startWithSystem: sch['startWithSystem'] == true,
    ),
    reputation: Reputation(checksPassed: (rep['checksPassed'] as num? ?? 0).toInt(), checksTotal: (rep['checksTotal'] as num? ?? 0).toInt(),
        uptime30d: _d(rep['uptime30d']), deliveries30d: (rep['deliveries30d'] as num? ?? 0).toInt()),
    wallet: '${j['wallet'] ?? ''}',
    hub: '${j['hub'] ?? ''}',
    publicUrl: '${j['publicUrl'] ?? ''}',
    measuredTokPerSec: (j['measuredTokPerSec'] as num?)?.toDouble(),
    electricityPerKwh: _d(j['electricityPerKwh'], 0.30),
  );
}
