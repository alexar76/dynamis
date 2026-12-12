/// Reads what the catalogue needs from an owner's GGUF file without loading the weights: architecture, layer count,
/// KV heads, head size, parameter count (from the tensor table) and the file's SHA-256. GGUF v2/v3, little-endian.
/// Spec: https://github.com/ggml-org/ggml/blob/master/docs/gguf.md
library;

import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

class GgufInfo {
  const GgufInfo({required this.architecture, required this.name, required this.layers, required this.heads, required this.kvHeads, required this.headDim, required this.params, required this.fileBytes, required this.fileType});
  final String architecture;
  final String? name;
  final int layers;
  final int heads;
  final int kvHeads;
  final int headDim;
  final int params;
  final int fileBytes;
  final int? fileType; // general.file_type: llama.cpp's quantisation id
}

class GgufFormatException implements Exception {
  GgufFormatException(this.message);
  final String message;
  @override
  String toString() => 'GGUF: $message';
}

/// Sequential little-endian reader over a file, in 1 MiB chunks: the tokenizer arrays in the header can hold
/// hundreds of thousands of strings, so the header is streamed, never read whole.
class _Reader {
  _Reader(this._f);
  final RandomAccessFile _f;
  Uint8List _buf = Uint8List(0);
  int _pos = 0;

  void _need(int n) {
    if (_pos + n <= _buf.length) return;
    final rest = _buf.sublist(_pos);
    final chunk = _f.readSync(n > 1 << 20 ? n : 1 << 20);
    if (rest.length + chunk.length < n) throw GgufFormatException('file ends inside the header');
    _buf = Uint8List.fromList([...rest, ...chunk]);
    _pos = 0;
  }

  ByteData _take(int n) {
    _need(n);
    final d = ByteData.sublistView(_buf, _pos, _pos + n);
    _pos += n;
    return d;
  }

  int u32() => _take(4).getUint32(0, Endian.little);
  int u64() => _take(8).getUint64(0, Endian.little);
  String str() {
    final n = u64();
    if (n > 1 << 24) throw GgufFormatException('string of $n bytes');
    _need(n);
    final s = utf8.decode(_buf.sublist(_pos, _pos + n), allowMalformed: true);
    _pos += n;
    return s;
  }

  static const _size = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8};

  Object? value(int type) {
    switch (type) {
      case 8:
        return str();
      case 9:
        final itemType = u32();
        final n = u64();
        if (itemType == 8) {
          for (var i = 0; i < n; i++) {
            str();
          }
        } else {
          final size = _size[itemType] ?? (throw GgufFormatException('array of type $itemType'));
          var left = n * size;
          while (left > 0) {
            final step = left > 1 << 20 ? 1 << 20 : left;
            _take(step);
            left -= step;
          }
        }
        return null; // arrays are skipped: nothing the catalogue needs is an array
      case 4:
        return u32();
      case 5:
        return _take(4).getInt32(0, Endian.little);
      case 10:
        return u64();
      case 11:
        return _take(8).getInt64(0, Endian.little);
      case 6:
        return _take(4).getFloat32(0, Endian.little);
      case 12:
        return _take(8).getFloat64(0, Endian.little);
      case 0 || 7:
        return _take(1).getUint8(0);
      case 1:
        return _take(1).getInt8(0);
      case 2:
        return _take(2).getUint16(0, Endian.little);
      case 3:
        return _take(2).getInt16(0, Endian.little);
      default:
        throw GgufFormatException('value type $type');
    }
  }
}

/// SHA-256 of a (multi-gigabyte) file with the system's own tool, so the app needs no crypto package.
Future<String> sha256File(String path) async {
  final ProcessResult r;
  if (Platform.isWindows) {
    r = await Process.run('certutil', ['-hashfile', path, 'SHA256']);
    // certutil prints the hash on the second line, sometimes with spaces between byte pairs.
    final lines = (r.stdout as String).split(RegExp(r'\r?\n'));
    if (r.exitCode == 0 && lines.length > 1) return lines[1].replaceAll(' ', '').toLowerCase();
  } else {
    r = Platform.isMacOS ? await Process.run('shasum', ['-a', '256', path]) : await Process.run('sha256sum', [path]);
    if (r.exitCode == 0) return (r.stdout as String).split(RegExp(r'\s+')).first.toLowerCase();
  }
  throw ProcessException('sha256', [path], '${r.stderr}', r.exitCode);
}

GgufInfo readGguf(String path) {
  final file = File(path);
  final f = file.openSync();
  try {
    final r = _Reader(f);
    final m = r._take(4);
    if (String.fromCharCodes([m.getUint8(0), m.getUint8(1), m.getUint8(2), m.getUint8(3)]) != 'GGUF') {
      throw GgufFormatException('not a GGUF file');
    }
    final version = r.u32();
    if (version < 2 || version > 3) throw GgufFormatException('version $version');
    final tensors = r.u64();
    final kvCount = r.u64();
    final kv = <String, Object?>{};
    for (var i = 0; i < kvCount; i++) {
      final key = r.str();
      kv[key] = r.value(r.u32());
    }
    var params = 0;
    for (var i = 0; i < tensors; i++) {
      r.str();
      final dims = r.u32();
      var count = 1;
      for (var d = 0; d < dims; d++) {
        count *= r.u64();
      }
      r.u32(); // tensor type
      r.u64(); // offset
      params += count;
    }
    final arch = kv['general.architecture'];
    if (arch is! String) throw GgufFormatException('no general.architecture');
    int num(String k, [int? fallback]) {
      final v = kv['$arch.$k'];
      if (v is int) return v;
      if (fallback != null) return fallback;
      throw GgufFormatException('no $arch.$k');
    }
    final heads = num('attention.head_count');
    final embed = num('embedding_length');
    return GgufInfo(
      architecture: arch,
      name: kv['general.name'] as String?,
      layers: num('block_count'),
      heads: heads,
      kvHeads: num('attention.head_count_kv', heads),
      headDim: num('attention.key_length', embed ~/ heads),
      params: params,
      fileBytes: file.lengthSync(),
      fileType: kv['general.file_type'] as int?,
    );
  } finally {
    f.closeSync();
  }
}
