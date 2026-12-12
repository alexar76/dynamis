"""Validate facts and frames received across the provider trust boundary."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Short = Annotated[str, Field(max_length=128)]
ModelID = Annotated[str, Field(min_length=1, max_length=256)]
Magnitude = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)]
Count = Annotated[int, Field(ge=0, le=1_000_000)]


class WireModel(BaseModel):
    model_config = ConfigDict(strict=True)


class Load(WireModel):
    slots: Annotated[int, Field(ge=1, le=1024)] = 1
    running: Count = 0
    heavyRunning: Count = 0
    freeInSec: Magnitude = 0
    heavyFreeInSec: Magnitude = 0
    drainSec: Magnitude = 0


class GPU(WireModel):
    name: Short = ""
    vramTotalGb: Magnitude = 0
    vramFreeGb: Magnitude | None = None
    bandwidthGbs: Magnitude = 0
    unified: bool = False


class Model(WireModel):
    id: ModelID
    name: Short | None = None
    engine: Short | None = None
    kind: Literal["chat", "embed"] = "chat"
    installed: bool = False
    loaded: bool = False
    reasoning: bool = False
    tools: bool | None = None
    contextLength: Count | None = None
    activeContextLength: Count | None = None
    maxContext: Count | None = None
    prefillTokPerSec: Magnitude | None = None
    genTokPerSec: Magnitude | None = None
    paramsB: Magnitude | None = None
    layers: Count | None = None
    kvHeads: Count | None = None
    headDim: Count | None = None
    fileGb: Magnitude | None = None
    mine: bool = False
    shareMode: Literal["onlyMyGpu", "anyProvider"] | None = None
    royaltyPerM: Magnitude | None = None
    arch: Short | None = None
    quant: Short | None = None
    license: Short | None = None
    source: Short | None = None


class Tariff(WireModel):
    capability: Short = ""
    price: Magnitude = 0
    unit: Short | None = None


class State(WireModel):
    status: Literal["serving", "paused", "idle", "offline"] = "idle"
    site: Short | None = None
    region: Short | None = None
    gpu: GPU = Field(default_factory=GPU)
    models: Annotated[list[Model], Field(max_length=256)] = Field(default_factory=list)
    tariffs: Annotated[list[Tariff], Field(max_length=16)] = Field(default_factory=list)
    wallet: Annotated[str, Field(pattern=r"^0x[0-9a-fA-F]{40}$")] | None = None
    measuredTokPerSec: Magnitude | None = None
    os: Short | None = None
    agent: Short | None = None
    pilot: bool = True
    load: Load | None = None


class SessionRequest(WireModel):
    minutes: Annotated[int, Field(ge=1, le=30)] = 10
    minVramGb: Magnitude = 0
    model: ModelID | None = None
