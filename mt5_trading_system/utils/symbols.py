"""
Single source of truth for "what kind of instrument is this symbol?".

Brokers decorate symbol names (EURUSD_, EURUSD.r, EURUSDm, XAUUSD.pro ...), so
substring checks like `"US" in symbol` silently mis-classify instruments
(EURUSD contains "US"). Everything that needs an asset class must call
classify_symbol() instead of doing its own substring matching.
"""
import re

FX = "FX"
FX_JPY = "FX_JPY"
METAL = "METAL"
ENERGY = "ENERGY"
INDEX = "INDEX"
CRYPTO = "CRYPTO"
UNKNOWN = "UNKNOWN"

ASSET_CLASSES = (FX, FX_JPY, METAL, ENERGY, INDEX, CRYPTO)

_CURRENCIES = {"USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF",
               "SGD", "HKD", "NOK", "SEK", "DKK", "ZAR", "MXN", "TRY", "PLN", "CNH"}
_METALS = ("XAU", "XAG", "XPT", "XPD", "GOLD", "SILVER")
_ENERGY = ("XTI", "XBR", "WTI", "BRENT", "USOIL", "UKOIL", "OIL", "NGAS", "XNG")
_CRYPTO = ("BTC", "ETH", "LTC", "XRP", "SOL", "BCH", "ADA", "DOGE")
_INDICES = ("NAS100", "US100", "USTEC", "NDX", "US30", "DJ30", "DJI", "WS30",
            "SPX500", "US500", "SP500", "GER40", "DE40", "DAX", "GER30", "UK100",
            "FTSE", "JP225", "NIK225", "AUS200", "HK50", "FRA40", "EU50", "STOXX50")

# Trailing broker decorations: EURUSD_, EURUSD.r, EURUSD.pro, EURUSD-ECN, EURUSD#
_SUFFIX_RE = re.compile(r"([._\-#+].*)$")
# Lower-case micro/mini markers glued to the name: EURUSDm, EURUSDc
_LOWER_TAIL_RE = re.compile(r"(?<=[A-Z0-9])[a-z]+$")


def base_symbol(symbol: str) -> str:
    """'EURUSD_' -> 'EURUSD', 'XAUUSD.r' -> 'XAUUSD', 'EURUSDm' -> 'EURUSD'."""
    if not symbol:
        return ""
    s = _LOWER_TAIL_RE.sub("", symbol.strip())
    s = _SUFFIX_RE.sub("", s)
    return s.upper()


def classify_symbol(symbol: str) -> str:
    base = base_symbol(symbol)
    if not base:
        return UNKNOWN
    if any(base.startswith(m) for m in _METALS):
        return METAL
    if any(base.startswith(e) for e in _ENERGY):
        return ENERGY
    if any(base.startswith(c) for c in _CRYPTO):
        return CRYPTO
    if any(base.startswith(i) for i in _INDICES):
        return INDEX
    if len(base) == 6 and base[:3] in _CURRENCIES and base[3:] in _CURRENCIES:
        return FX_JPY if "JPY" in base else FX
    return UNKNOWN


def is_fx(symbol: str) -> bool:
    return classify_symbol(symbol) in (FX, FX_JPY)


def currencies(symbol: str) -> tuple[str, str] | None:
    """('EUR', 'USD') for FX pairs and metals quoted in a currency, else None."""
    base = base_symbol(symbol)
    cls = classify_symbol(symbol)
    if cls in (FX, FX_JPY):
        return base[:3], base[3:]
    if cls == METAL and len(base) == 6:
        return base[:3], base[3:]
    return None


def usd_direction(symbol: str, action: str) -> int:
    """
    Net USD exposure sign of a trade: +1 = long USD, -1 = short USD, 0 = no USD leg.
    BUY EURUSD is short USD; BUY USDJPY is long USD.
    """
    ccy = currencies(symbol)
    if not ccy or "USD" not in ccy:
        return 0
    side = 1 if action == "BUY" else -1
    return side if ccy[0] == "USD" else -side


def pick(symbol: str, table: dict, default=None):
    """Look up a per-asset-class value: pick('EURUSD_', {'FX': 20, 'METAL': 40}) -> 20."""
    cls = classify_symbol(symbol)
    if cls in table:
        return table[cls]
    if cls == FX_JPY and FX in table:
        return table[FX]
    return table.get("DEFAULT", default)
