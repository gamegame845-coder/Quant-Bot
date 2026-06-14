from __future__ import annotations

from quantbot.strategies.allocation import (
    CompositeStrategy,
    EqualWeightRebalanceStrategy,
    InverseVolatilityStrategy,
)
from quantbot.strategies.factor import FactorBlendStrategy
from quantbot.strategies.mean_reversion import (
    BollingerMeanReversionStrategy,
    GridTradingStrategy,
    PairsTradingStrategy,
    RsiMeanReversionStrategy,
    ZScoreMeanReversionStrategy,
)
from quantbot.strategies.ml import MlForecastStrategy
from quantbot.strategies.trend import (
    AdaptiveMomentumStrategy,
    BuyAndHoldStrategy,
    DonchianBreakoutStrategy,
    EmaCrossoverStrategy,
    MacdTrendStrategy,
    MomentumRotationStrategy,
    SmaCrossoverStrategy,
    TrendFollowingStrategy,
    VolatilityBreakoutStrategy,
    VolatilityScaledMomentumStrategy,
)

STRATEGIES = {
    BuyAndHoldStrategy.name: BuyAndHoldStrategy,
    SmaCrossoverStrategy.name: SmaCrossoverStrategy,
    EmaCrossoverStrategy.name: EmaCrossoverStrategy,
    MacdTrendStrategy.name: MacdTrendStrategy,
    DonchianBreakoutStrategy.name: DonchianBreakoutStrategy,
    VolatilityBreakoutStrategy.name: VolatilityBreakoutStrategy,
    TrendFollowingStrategy.name: TrendFollowingStrategy,
    MomentumRotationStrategy.name: MomentumRotationStrategy,
    AdaptiveMomentumStrategy.name: AdaptiveMomentumStrategy,
    VolatilityScaledMomentumStrategy.name: VolatilityScaledMomentumStrategy,
    FactorBlendStrategy.name: FactorBlendStrategy,
    MlForecastStrategy.name: MlForecastStrategy,
    RsiMeanReversionStrategy.name: RsiMeanReversionStrategy,
    BollingerMeanReversionStrategy.name: BollingerMeanReversionStrategy,
    ZScoreMeanReversionStrategy.name: ZScoreMeanReversionStrategy,
    PairsTradingStrategy.name: PairsTradingStrategy,
    GridTradingStrategy.name: GridTradingStrategy,
    EqualWeightRebalanceStrategy.name: EqualWeightRebalanceStrategy,
    InverseVolatilityStrategy.name: InverseVolatilityStrategy,
}


def create_strategy(name: str, **kwargs):
    try:
        strategy_type = STRATEGIES[name]
    except KeyError as exc:
        available = ", ".join(sorted(STRATEGIES))
        raise ValueError(f"Unknown strategy '{name}'. Available: {available}") from exc
    return strategy_type(**kwargs)


__all__ = [
    "STRATEGIES",
    "create_strategy",
    "BuyAndHoldStrategy",
    "SmaCrossoverStrategy",
    "EmaCrossoverStrategy",
    "MacdTrendStrategy",
    "DonchianBreakoutStrategy",
    "VolatilityBreakoutStrategy",
    "TrendFollowingStrategy",
    "MomentumRotationStrategy",
    "AdaptiveMomentumStrategy",
    "VolatilityScaledMomentumStrategy",
    "FactorBlendStrategy",
    "MlForecastStrategy",
    "RsiMeanReversionStrategy",
    "BollingerMeanReversionStrategy",
    "ZScoreMeanReversionStrategy",
    "PairsTradingStrategy",
    "GridTradingStrategy",
    "EqualWeightRebalanceStrategy",
    "InverseVolatilityStrategy",
    "CompositeStrategy",
]
