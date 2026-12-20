"""
24/5 trading calendar (UTC).

The forex week runs from Sunday evening to Friday evening. To keep the bot clear of
thin Sunday opens and the weekend gap we only open new trades between
`week_open` (Mon 00:05) and `entry_cutoff` (Fri 20:00), and flatten agents that ask
for it at `flatten_at` (Fri 20:45).
"""
import datetime as dt

from utils.symbols import classify_symbol

UTC = dt.timezone.utc


def _minutes(weekday: int, hhmm: str) -> int:
    h, m = (int(x) for x in hhmm.split(":"))
    return weekday * 1440 + h * 60 + m


def _week_minute(now: dt.datetime) -> int:
    return now.weekday() * 1440 + now.hour * 60 + now.minute


def utc_now() -> dt.datetime:
    return dt.datetime.now(tz=UTC)


class MarketHours:
    def __init__(self, cfg: dict | None = None, clock=None):
        cfg = cfg or {}
        self._clock = clock  # optional callable -> epoch seconds (replay); default wall clock
        wo = cfg.get("week_open", {"weekday": 0, "time": "00:05"})
        ec = cfg.get("entry_cutoff", {"weekday": 4, "time": "20:00"})
        fl = cfg.get("flatten_at", {"weekday": 4, "time": "20:45"})
        self.open_min = _minutes(wo["weekday"], wo["time"])
        self.cutoff_min = _minutes(ec["weekday"], ec["time"])
        self.flatten_min = _minutes(fl["weekday"], fl["time"])
        self.weekend_poll_seconds = float(cfg.get("weekend_poll_seconds", 60))
        self.trade_weekends = set(cfg.get("trade_weekends", []) or [])

    def _now(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self._clock(), tz=UTC) if self._clock else utc_now()

    def entries_allowed(self, symbol: str | None = None, now: dt.datetime | None = None) -> bool:
        """May a NEW position be opened right now?"""
        if symbol and classify_symbol(symbol) in self.trade_weekends:
            return True
        m = _week_minute(now or self._now())
        return self.open_min <= m < self.cutoff_min

    def is_weekend(self, now: dt.datetime | None = None) -> bool:
        """Outside the trading week entirely (market data is stale; poll slowly)."""
        m = _week_minute(now or self._now())
        return not (self.open_min <= m < self.flatten_min + 60)

    def should_flatten(self, now: dt.datetime | None = None) -> bool:
        """Between Friday flatten time and the Monday open."""
        m = _week_minute(now or self._now())
        return m >= self.flatten_min or m < self.open_min

    def status(self, now: dt.datetime | None = None) -> str:
        now = now or self._now()
        if self.entries_allowed(now=now):
            return "OPEN"
        if self.should_flatten(now):
            return "WEEKEND"
        return "CLOSING"


def trading_day(now: dt.datetime | None = None) -> str:
    """UTC calendar date used for daily limits and the Lazy agent's 1-trade-per-day rule."""
    return (now or utc_now()).date().isoformat()
