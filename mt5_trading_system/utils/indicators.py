"""Technical indicators on OHLC candle lists. Shared by FeatureAgent (M5) and LazyTrader (H1)."""
import numpy as np
import pandas as pd


def to_frame(candles) -> pd.DataFrame:
    df = pd.DataFrame(list(candles))
    for col in ("open", "high", "low", "close"):
        df[col] = df[col].astype(float)
    return df


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Adds ema20/50/200, atr, rsi, macd(+signal/hist), adx, bollinger bands and squeeze flag."""
    close, high, low = df["close"], df["high"], df["low"]
    n = len(df)

    df["ema20"] = close.ewm(span=20, adjust=False).mean()
    df["ema50"] = close.ewm(span=50, adjust=False).mean()
    df["ema200"] = close.ewm(span=200, adjust=False).mean() if n >= 200 else close.ewm(span=max(n, 1), adjust=False).mean()

    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(window=min(14, n)).mean().bfill().fillna(0.0)
    df["candle_range"] = high - low

    w = max(min(14, n - 1), 1)
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(com=w - 1, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(com=w - 1, adjust=False).mean()
    df["rsi"] = (100 - 100 / (1 + gain / loss.replace(0, 1e-9))).fillna(50.0)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_signal"]

    up, down = high.diff(), -low.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    tr_s = tr.ewm(com=w - 1, adjust=False).mean().replace(0, 1e-9)
    plus_di = 100 * plus_dm.ewm(com=w - 1, adjust=False).mean() / tr_s
    minus_di = 100 * minus_dm.ewm(com=w - 1, adjust=False).mean() / tr_s
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)
    df["adx"] = dx.ewm(com=w - 1, adjust=False).mean().fillna(0.0)
    df["plus_di"], df["minus_di"] = plus_di, minus_di

    bw = min(20, n)
    df["bb_middle"] = close.rolling(window=bw).mean()
    std = close.rolling(window=bw).std().fillna(0.0)
    df["bb_upper"] = df["bb_middle"] + 2 * std
    df["bb_lower"] = df["bb_middle"] - 2 * std
    width = (df["bb_upper"] - df["bb_lower"]) / df["bb_middle"].replace(0, 1e-9)
    df["bb_width"] = width
    df["bb_width_mean"] = width.rolling(window=min(50, n)).mean().bfill().fillna(0.0)
    df["is_consolidating"] = width < df["bb_width_mean"] * 0.85
    return df
