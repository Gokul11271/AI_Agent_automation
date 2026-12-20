"""Grid spacing per pattern and asset class: gap = clamp(atr_mult * ATR, floor, cap)."""
from utils.symbols import classify_symbol, base_symbol

# pattern -> asset class (or base symbol override) -> (atr_mult, floor, cap or None)
GAP_TABLE = {
    "RANGE": {
        "FX": (1.2, 0.0012, None), "FX_JPY": (1.2, 0.12, None), "METAL": (1.2, 1.5, 3.5),
        "XAGUSD": (1.5, 0.15, 0.50), "ENERGY": (1.5, 0.50, None), "INDEX": (2.0, 10.0, None),
        "CRYPTO": (1.5, 150.0, None),
    },
    "TREND": {
        "FX": (1.8, 0.0020, None), "FX_JPY": (1.8, 0.20, None), "METAL": (1.5, 2.5, 5.0),
        "XAGUSD": (2.0, 0.25, 0.80), "ENERGY": (2.0, 0.80, None), "INDEX": (2.5, 15.0, None),
        "CRYPTO": (2.0, 250.0, None),
    },
    "VOLATILITY": {
        "FX": (2.5, 0.0035, None), "FX_JPY": (2.5, 0.35, None), "METAL": (2.0, 5.0, 12.0),
        "XAGUSD": (3.0, 0.50, 1.50), "ENERGY": (3.0, 1.50, None), "INDEX": (3.5, 30.0, None),
        "CRYPTO": (3.0, 500.0, None),
    },
}


def grid_gap(pattern: str, symbol: str, atr: float) -> float:
    table = GAP_TABLE[pattern]
    mult, floor, cap = table.get(base_symbol(symbol)) or table.get(classify_symbol(symbol)) or table["FX"]
    gap = max(floor, mult * atr) if atr > 0 else floor * 1.5
    return min(gap, cap) if cap else gap
