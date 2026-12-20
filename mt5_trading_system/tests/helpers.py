import tempfile
import time

from core.state import MarketState, MarketRegime


def temp_db() -> str:
    f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    f.close()
    return f.name


def make_state(symbol="XAUUSD_", price=2000.0, regime=MarketRegime.SIDEWAYS, atr=2.0, adx=15.0,
               ema_20=None, ema_50=None, ema_200=None, rsi=40.0, bb_mid=None, bb_up=None, bb_low=None,
               spread=0.20, macd_hist=0.0, is_consolidating=False, session="LONDON", ohlc=None,
               timestamp=None, spread_median=0.0):
    return MarketState(
        symbol=symbol, regime=regime, current_price=price, spread=spread, atr=atr, adx=adx,
        ema_20=price if ema_20 is None else ema_20, ema_50=price if ema_50 is None else ema_50,
        ema_200=price if ema_200 is None else ema_200, rsi=rsi, macd=0.0, macd_signal=0.0, macd_hist=macd_hist,
        bb_upper=price + 5 if bb_up is None else bb_up, bb_middle=price + 2 if bb_mid is None else bb_mid,
        bb_lower=price - 5 if bb_low is None else bb_low, is_consolidating=is_consolidating, session=session,
        current_volatility=atr, timestamp=time.time() if timestamp is None else timestamp, ohlc=ohlc or [],
        spread_median=spread_median)
