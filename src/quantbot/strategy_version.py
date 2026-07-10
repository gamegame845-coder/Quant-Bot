"""Version marker for behavior that must earn fresh forward-validation evidence."""


# Bump this whenever signal generation, portfolio sizing, risk controls, or order
# policy changes in a way that can alter shadow orders.
SHADOW_STRATEGY_VERSION = "risk-aware-v4"
