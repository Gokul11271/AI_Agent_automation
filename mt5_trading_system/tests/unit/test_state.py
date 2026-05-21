# pyrefly: ignore [missing-import]
import os
import sys
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core.state import StateStore, MarketState, MarketRegime

def test_state_store_update():
    store = StateStore()
    state = MarketState(
        symbol="EURUSD",
        regime=MarketRegime.SIDEWAYS,
        current_price=1.1000,
        spread=10.0,
        atr=0.0050,
        adx=15.0,
        ema_20=1.0980,
        ema_50=1.0950,
        ema_200=1.0900,
        rsi=45.0,
        macd=0.0010,
        macd_signal=0.0008,
        macd_hist=0.0002,
        bb_upper=1.1100,
        bb_middle=1.1000,
        bb_lower=1.0900,
        is_consolidating=False,
        session="LONDON",
        current_volatility=0.0050,
        timestamp=1000000.0,
        ohlc=[]
    )
    store.update_market_state("EURUSD", state)
    retrieved = store.get_market_state("EURUSD")
    
    assert retrieved is not None
    assert retrieved.symbol == "EURUSD"
    assert retrieved.regime == MarketRegime.SIDEWAYS

if __name__ == "__main__":
    test_state_store_update()
    print("Unit test passed successfully!")
