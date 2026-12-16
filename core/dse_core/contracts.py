from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class ModelOutput:
    """Standard Trading Model output (proposal section 4.1); stored in trading_model_signals."""

    model_name: str
    timeframe_used: str
    detected_setup: bool
    bias: str  # bullish | bearish | neutral
    confidence: float  # 0-100
    key_levels: dict = field(default_factory=dict)
    rationale_tags: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)
