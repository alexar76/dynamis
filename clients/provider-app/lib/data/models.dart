/// What the provider app shows. Every value comes from a [ProviderSource]: the local provider agent when it runs,
/// or the demo source (clearly marked in the UI) when it does not.
library;

enum ProviderStatus { serving, idle, paused, offline }

class GpuStats {
  const GpuStats({
    required this.name,
    required this.vramTotalGb,
    required this.vramUsedGb,
    required this.utilization,
    required this.temperatureC,
    required this.powerW,
    required this.powerLimitW,
    required this.bandwidthGbs,
  });
  final String name;
  final double vramTotalGb;
  final double vramUsedGb;
  final double utilization; // 0..1
  final double temperatureC;
  final double powerW;
  final double powerLimitW;
  final double bandwidthGbs;
}

class EarningPoint {
  const EarningPoint(this.day, this.usd, this.tokensM, this.jobs);
  final DateTime day;
  final double usd;
  final double tokensM; // millions of tokens served that day
  final int jobs;
}

enum Capability { chat, embed, transcribe, image, session, load }

extension CapabilityId on Capability {
  String get id => switch (this) {
        Capability.chat => 'gpu.chat@v1',
        Capability.embed => 'gpu.embed@v1',
        Capability.transcribe => 'gpu.transcribe@v1',
        Capability.image => 'gpu.image@v1',
        Capability.session => 'gpu.session@v1',
        Capability.load => 'gpu.load@v1',
      };
}

class Tariff {
  const Tariff({
    required this.capability,
    required this.unitKey,
    required this.price,
    required this.recommendedLow,
    required this.recommendedHigh,
    this.marketReference,
    this.enabled = true,
  });
  final Capability capability;
  final String unitKey; // i18n key of the unit, e.g. 'unit.per_m_out'
  final double price;
  final double recommendedLow;
  final double recommendedHigh;
  final double? marketReference; // a cloud price for the same thing, when one exists
  final bool enabled;

  Tariff copyWith({double? price, bool? enabled}) => Tariff(
        capability: capability,
        unitKey: unitKey,
        price: price ?? this.price,
        recommendedLow: recommendedLow,
        recommendedHigh: recommendedHigh,
        marketReference: marketReference,
        enabled: enabled ?? this.enabled,
      );
}

class Job {
  const Job({
    required this.at,
    required this.capability,
    required this.model,
    required this.buyer,
    required this.tokens,
    required this.seconds,
    required this.usd,
    required this.receiptOk,
  });
  final DateTime at;
  final Capability capability;
  final String model;
  final String buyer; // hub or agent that bought it, as the hub reports it
  final int tokens;
  final double seconds;
  final double usd;
  final bool receiptOk;
}

class Payout {
  const Payout({required this.at, required this.usd, required this.network, required this.txHash, required this.from});
  final DateTime at;
  final double usd;
  final String network; // e.g. 'Base'
  final String txHash;
  final String from;
}

/// How an owner's own model may be used. Registry models are always [anyProvider] under their own licence.
enum ShareMode {
  /// The weights stay on the owner's machine: buyers get answers, never the file.
  onlyMyGpu,
  /// Other providers may run it; every call pays the owner a royalty in the same payment.
  anyProvider,
}

/// A model from the registry or the owner's own file, with its architecture for the fit estimate
/// (registry: from the model's config.json; own file: read from the GGUF header).
class RegistryModel {
  const RegistryModel({
    required this.id,
    required this.name,
    required this.paramsB,
    required this.layers,
    required this.kvHeads,
    required this.headDim,
    required this.license,
    required this.source,
    this.installed = false,
    this.loaded = false,
    this.downloadProgress,
    this.mine = false,
    this.shareMode = ShareMode.anyProvider,
    this.royaltyPerM,
    this.sha256,
    this.fileGb,
    this.path,
    this.description,
  });
  /// The owner's own model (not from the registry).
  final bool mine;
  final ShareMode shareMode;
  /// What the owner takes per 1M output tokens when others run it (USD).
  final double? royaltyPerM;
  final String? sha256;
  /// Size of the weights file: the fit uses it instead of parameters x bits when known.
  final double? fileGb;
  final String? path;
  final String? description;
  final String id;
  final String name;
  final double paramsB;
  final int layers;
  final int kvHeads;
  final int headDim;
  final String license;
  final String source; // Hugging Face repo or our storage
  final bool installed;
  final bool loaded;
  final double? downloadProgress; // 0..1 while downloading
}

class Schedule {
  const Schedule({
    required this.alwaysOn,
    required this.startHour,
    required this.endHour,
    required this.days,
    required this.pauseWhenGaming,
    required this.maxTempC,
    required this.maxPowerPercent,
    required this.vramShare,
    required this.diskGb,
    required this.startWithSystem,
  });
  final bool alwaysOn;
  final int startHour;
  final int endHour;
  final Set<int> days; // 1 = Monday .. 7 = Sunday
  final bool pauseWhenGaming;
  final double maxTempC;
  final double maxPowerPercent;
  final double vramShare; // 0..1 of VRAM the provider may use
  final double diskGb;
  final bool startWithSystem;

  Schedule copyWith({
    bool? alwaysOn,
    int? startHour,
    int? endHour,
    Set<int>? days,
    bool? pauseWhenGaming,
    double? maxTempC,
    double? maxPowerPercent,
    double? vramShare,
    double? diskGb,
    bool? startWithSystem,
  }) =>
      Schedule(
        alwaysOn: alwaysOn ?? this.alwaysOn,
        startHour: startHour ?? this.startHour,
        endHour: endHour ?? this.endHour,
        days: days ?? this.days,
        pauseWhenGaming: pauseWhenGaming ?? this.pauseWhenGaming,
        maxTempC: maxTempC ?? this.maxTempC,
        maxPowerPercent: maxPowerPercent ?? this.maxPowerPercent,
        vramShare: vramShare ?? this.vramShare,
        diskGb: diskGb ?? this.diskGb,
        startWithSystem: startWithSystem ?? this.startWithSystem,
      );
}

class Reputation {
  const Reputation({required this.checksPassed, required this.checksTotal, required this.uptime30d, required this.deliveries30d});
  final int checksPassed;
  final int checksTotal;
  final double uptime30d; // 0..1
  final int deliveries30d;
}

class Snapshot {
  const Snapshot({
    required this.demo,
    required this.status,
    required this.gpu,
    required this.history,
    required this.tariffs,
    required this.jobs,
    required this.payouts,
    required this.models,
    required this.schedule,
    required this.reputation,
    required this.wallet,
    required this.hub,
    required this.publicUrl,
    required this.measuredTokPerSec,
    required this.electricityPerKwh,
  });
  final bool demo;
  final ProviderStatus status;
  final GpuStats gpu;
  final List<EarningPoint> history; // oldest first, one point per day
  final List<Tariff> tariffs;
  final List<Job> jobs; // newest first
  final List<Payout> payouts; // newest first
  final List<RegistryModel> models;
  final Schedule schedule;
  final Reputation reputation;
  final String wallet;
  final String hub;
  final String publicUrl;
  final double? measuredTokPerSec; // set once the hub has probed this card
  final double electricityPerKwh; // the owner's price, for the profit estimate
}
