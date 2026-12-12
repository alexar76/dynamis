import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:gpu_provider/data/fit.dart';
import 'package:gpu_provider/data/gguf.dart';
import 'package:gpu_provider/data/models.dart';
import 'package:gpu_provider/data/source.dart';
import 'package:gpu_provider/i18n.dart';
import 'package:gpu_provider/main.dart';

const llama8b = RegistryModel(id: 'l8', name: 'Llama 3.1 8B', paramsB: 8.0, layers: 32, kvHeads: 8, headDim: 128, license: '', source: '');
const qwen14b = RegistryModel(id: 'q14', name: 'Qwen2.5 14B', paramsB: 14.8, layers: 48, kvHeads: 8, headDim: 128, license: '', source: '');
const llama2_13b = RegistryModel(id: 'l13', name: 'Llama 2 13B', paramsB: 13.0, layers: 40, kvHeads: 40, headDim: 128, license: '', source: '');

/// A minimal GGUF v3 file: the keys the reader needs, one string array to skip, and two tensors.
Uint8List syntheticGguf() {
  final b = BytesBuilder();
  void u32(int v) => b.add((ByteData(4)..setUint32(0, v, Endian.little)).buffer.asUint8List());
  void u64(int v) => b.add((ByteData(8)..setUint64(0, v, Endian.little)).buffer.asUint8List());
  void str(String s) {
    final e = utf8.encode(s);
    u64(e.length);
    b.add(e);
  }
  b.add(ascii.encode('GGUF'));
  u32(3);
  u64(2); // tensors
  u64(7); // kv pairs
  str('general.architecture');
  u32(8);
  str('llama');
  str('general.name');
  u32(8);
  str('Test FT');
  str('llama.block_count');
  u32(4);
  u32(32);
  str('llama.attention.head_count');
  u32(4);
  u32(32);
  str('llama.attention.head_count_kv');
  u32(4);
  u32(8);
  str('llama.embedding_length');
  u32(4);
  u32(4096);
  str('tokenizer.ggml.tokens');
  u32(9);
  u32(8);
  u64(3);
  str('a');
  str('b');
  str('c');
  str('token_embd.weight');
  u32(2);
  u64(4096);
  u64(1000);
  u32(12);
  u64(0);
  str('blk.0.attn_q.weight');
  u32(2);
  u64(4096);
  u64(4096);
  u32(12);
  u64(0);
  return b.toBytes();
}

void main() {
  test('every string is translated into all five languages', () {
    for (final key in allKeys) {
      for (final lang in languages.keys) {
        expect(translation(key, lang), isNotNull, reason: '$key has no $lang');
        expect(translation(key, lang)!.trim(), isNotEmpty, reason: '$key is empty in $lang');
      }
    }
  });

  test('the fit estimate matches docs/fit_estimate.py for an 8 GB laptop', () {
    // fit_estimate.py: Llama 3.1 8B full ~34 tok/s, Qwen2.5 14B partial 63 % ~6 tok/s, Llama 2 13B none (8K context).
    final a = fit(llama8b, freeVramGb: 7.5, bandwidthGbs: 256);
    expect(a.mode, FitMode.full);
    expect(a.tokPerSec.round(), 34);
    expect(bestFit(llama8b, freeVramGb: 7.5, bandwidthGbs: 256).quant, 'Q5_K_M');
    final b = fit(qwen14b, freeVramGb: 7.5, bandwidthGbs: 256);
    expect(b.mode, FitMode.partial);
    expect((b.gpuShare * 100).round(), 63);
    expect(b.tokPerSec.round(), 6);
    expect(fit(llama2_13b, freeVramGb: 7.5, bandwidthGbs: 256).mode, FitMode.none);
  });

  test('an own model is fitted by its file size, not by guessed quants', () {
    const own = RegistryModel(id: 'm', name: 'own', paramsB: 8, layers: 32, kvHeads: 8, headDim: 128, license: '', source: '', mine: true, fileGb: 5.3);
    final f = bestFit(own, freeVramGb: 7.5, bandwidthGbs: 256);
    expect(f.quant, 'file');
    expect(f.needGb, closeTo(5.3 + 1.0 + 0.7, 0.01));
  });

  test('reads architecture and parameter count from a GGUF header', () {
    final dir = Directory.systemTemp.createTempSync('gguf-');
    try {
      final path = '${dir.path}/t.gguf';
      File(path).writeAsBytesSync(syntheticGguf());
      final g = readGguf(path);
      expect(g.architecture, 'llama');
      expect(g.name, 'Test FT');
      expect(g.layers, 32);
      expect(g.kvHeads, 8);
      expect(g.headDim, 128);
      expect(g.params, 4096 * 1000 + 4096 * 4096);
    } finally {
      dir.deleteSync(recursive: true);
    }
  });

  test('a file that is not GGUF is refused', () {
    final dir = Directory.systemTemp.createTempSync('gguf-');
    try {
      final path = '${dir.path}/x.bin';
      File(path).writeAsBytesSync(utf8.encode('PK\u0003\u0004 a pickle zip, not gguf'));
      expect(() => readGguf(path), throwsA(isA<GgufFormatException>()));
    } finally {
      dir.deleteSync(recursive: true);
    }
  });

  test('a real agent snapshot decodes, with honest unknowns', () {
    final j = jsonDecode(File('test/agent_snapshot.json').readAsStringSync()) as Map<String, dynamic>;
    final s = decodeSnapshot(j);
    expect(s.demo, isFalse);
    expect(s.history.length, 30);
    expect(s.gpu.name, isNotEmpty);
    expect(s.models.where((m) => m.installed && m.layers == 0), isNotEmpty); // engine models: no architecture, no fit
    expect(s.payouts, isEmpty);
  });

  testWidgets('every page renders a real agent snapshot', (tester) async {
    tester.view.physicalSize = const Size(1440, 960);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final snap = decodeSnapshot(jsonDecode(File('test/agent_snapshot.json').readAsStringSync()) as Map<String, dynamic>);
    for (var page = 0; page < 7; page++) {
      final source = FixedSource(snap);
      await tester.pumpWidget(ProviderApp(key: UniqueKey(), source: source, initialLang: 'ru', initialPage: page));
      await tester.pump(const Duration(milliseconds: 700));
      expect(tester.takeException(), isNull, reason: 'page $page');
      await tester.pumpWidget(const SizedBox());
    }
  });

  for (final lang in languages.keys) {
    testWidgets('every page renders without layout errors in $lang', (tester) async {
      tester.view.physicalSize = const Size(1440, 960);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.reset);
      for (var page = 0; page < 7; page++) {
        final source = DemoSource();
        await tester.pumpWidget(ProviderApp(key: UniqueKey(), source: source, initialLang: lang, initialPage: page));
        await tester.pump(const Duration(milliseconds: 700));
        expect(tester.takeException(), isNull, reason: 'page $page in $lang');
        await tester.pumpWidget(const SizedBox());
        source.dispose();
      }
    });
  }
}

class FixedSource extends ProviderSource {
  FixedSource(this.snapshot);
  @override
  final Snapshot snapshot;
  @override
  Future<void> setStatus(ProviderStatus status) async {}
  @override
  Future<void> setTariff(Tariff tariff) async {}
  @override
  Future<void> setSchedule(Schedule schedule) async {}
  @override
  Future<void> installModel(String id) async {}
  @override
  Future<void> loadModel(String id) async {}
  @override
  Future<void> addOwnModel(RegistryModel model) async {}
  @override
  Future<void> setSharing(String id, ShareMode mode, double? royaltyPerM) async {}
}
