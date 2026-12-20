import time
import unittest
from types import SimpleNamespace

from agents.audit_agent import AuditAgent
from agents.execution_agent import ExecutionAgent
from core.event_bus import EventBus, Event, EventType
from core.state import StateStore
from utils.db_logger import DBLogger
from utils.mt5_client import _MockBroker, C
from tests.helpers import temp_db


class FakeClient:
    """Broker double built on the mock broker, with a switch to simulate a terminal disconnect."""

    def __init__(self):
        self.broker = _MockBroker(commission_per_lot_rt=32.2, seed=1)
        self.connected = True
        self.mock_mode = True
        self.mode = "mock"
        self.next_send_result = None

    def is_ready(self):
        return self.connected

    def get_symbol_info(self, s):
        return self.broker.symbol_info(s) if self.connected else None

    def get_tick(self, s):
        return self.broker.tick(s) if self.connected else None

    def get_filling_mode(self, s):
        return 0

    def order_check(self, r):
        return None

    def last_error(self):
        return None

    def order_send(self, req):
        if self.next_send_result is not None:
            r, self.next_send_result = self.next_send_result, None
            return r
        return self.broker.order_send(req)

    def get_positions(self, symbol=None, magic=None):
        if not self.connected:
            return None
        return [dict(p) for p in self.broker.positions.values()]

    def get_account_info(self):
        return self.broker.account() if self.connected else None

    def get_position_deals(self, ticket):
        return list(self.broker.deals.get(ticket, [])) if self.connected else None

    def close_position(self, ticket, deviation=10, comment=None):
        p = self.broker.positions.get(ticket)
        if not p:
            return None
        t = self.broker.tick(p["symbol"])
        return self.broker.order_send({"action": C.TRADE_ACTION_DEAL, "position": ticket,
                                       "price": t.bid if p["type"] == C.ORDER_TYPE_BUY else t.ask})


def intent(**kw):
    base = {"symbol": "EURUSD_", "action": "BUY", "volume": 0.10, "price": 1.0850, "sl": 1.0830, "tp": 1.0880,
            "agent": "ACTIVE", "magic": 123456}
    base.update(kw)
    return base


class TestExecutionAndAudit(unittest.TestCase):
    def setUp(self):
        self.db_path = temp_db()
        self.bus = EventBus()
        self.state = StateStore(db_path=self.db_path)
        self.client = FakeClient()
        self.db = DBLogger(self.db_path)
        self.audit = AuditAgent(self.bus, db_logger=self.db)
        self.audit.start()
        self.exe = ExecutionAgent(self.bus, self.client, self.state, magic_to_agent={123456: "ACTIVE", 124456: "LAZY"})
        self.exe.is_running = True  # no background thread in tests
        self.statuses = []
        self.bus.subscribe(EventType.ORDER_STATUS, lambda e: self.statuses.append(e.payload))

    def rows(self):
        return self.db.fetch("SELECT status, agent, ticket, close_reason, pnl FROM trades ORDER BY id")

    def test_one_row_per_order_through_full_lifecycle(self):
        self.bus.publish(Event(EventType.ORDER_APPROVED, intent()))
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0][0], "OPEN")
        self.assertEqual(rows[0][1], "ACTIVE")
        ticket = rows[0][2]
        self.assertIn(ticket, self.state.open_positions)

        self.assertTrue(self.exe.close_position(ticket, "PROFIT_LOCK test"))
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0][0], "CLOSED")
        self.assertEqual(rows[0][3], "PROFIT_LOCK test")
        self.assertNotIn(ticket, self.state.open_positions)

    def test_market_closed_10018_gets_final_rejected_status(self):
        self.client.next_send_result = SimpleNamespace(retcode=10018, comment="Market closed", price=0, order=0, deal=0)
        self.bus.publish(Event(EventType.ORDER_APPROVED, intent()))
        self.assertEqual([r[0] for r in self.rows()], ["REJECTED"])
        self.assertEqual([s["status"] for s in self.statuses], ["PENDING", "REJECTED"])

    def test_disconnected_rejects_orders_and_never_closes_positions(self):
        self.bus.publish(Event(EventType.ORDER_APPROVED, intent()))
        ticket = self.rows()[0][2]
        self.client.connected = False

        self.bus.publish(Event(EventType.ORDER_APPROVED, intent(symbol="GBPUSD_", price=1.27, sl=1.268, tp=1.273)))
        self.assertEqual(self.rows()[1][0], "REJECTED")
        self.assertFalse(self.exe._sync_once())
        self.assertIn(ticket, self.state.open_positions, "a disconnect must not close/forget positions")
        self.assertFalse(any(s["status"] == "CLOSED" for s in self.statuses))

        self.client.connected = True
        self.assertTrue(self.exe._sync_once())
        self.assertIn(ticket, self.state.open_positions)

    def test_close_while_offline_is_recorded_with_broker_pnl_on_reconnect(self):
        self.bus.publish(Event(EventType.ORDER_APPROVED, intent()))
        ticket = self.rows()[0][2]
        self.client.connected = False
        t = self.client.broker.tick("EURUSD_")
        self.client.broker.order_send({"action": C.TRADE_ACTION_DEAL, "position": ticket, "price": t.bid})
        self.client.connected = True
        self.exe._sync_once()
        status, _, _, reason, pnl = self.rows()[0]
        self.assertEqual(status, "CLOSED")
        expected = round(sum(d.profit + d.swap + d.commission for d in self.client.broker.deals[ticket]), 2)
        self.assertAlmostEqual(pnl, expected, places=2)

    def test_db_updates_survive_restart(self):
        self.bus.publish(Event(EventType.ORDER_APPROVED, intent()))
        ticket = self.rows()[0][2]
        # simulate a restart: brand new bus/audit/execution, same DB, position recovered from broker
        bus2, state2 = EventBus(), StateStore(db_path=self.db_path)
        audit2 = AuditAgent(bus2, db_logger=DBLogger(self.db_path))
        audit2.start()
        state2.recover_state(self.client, magic_to_agent={123456: "ACTIVE"})
        exe2 = ExecutionAgent(bus2, self.client, state2, magic_to_agent={123456: "ACTIVE"})
        exe2.is_running = True
        self.assertTrue(exe2.close_position(ticket, "PANEL_CLOSE"))
        self.assertEqual(self.rows()[0][0], "CLOSED")

    def test_reconcile_marks_stale_and_untrackable_rows(self):
        old = time.time() - 3600
        self.db.log_trade("EURUSD_", "BUY", 0.1, 1.1, 1.09, 1.12, 0.0, "PENDING", timestamp=old)
        self.db.log_trade("EURUSD_", "BUY", 0.1, 1.1, 1.09, 1.12, 0.0, "OPEN", timestamp=old)  # legacy, no ticket
        res = self.db.reconcile(live_tickets=set())
        self.assertEqual(res["stale"], 1)
        self.assertEqual(res["void"], 1)

    def test_daily_lockout_after_max_loss(self):
        self.state.max_daily_loss_pct = 1.0
        self.state.daily_start_balance = 10000.0
        self.state.record_closed_trade("EURUSD_", -150.0)
        self.assertTrue(self.state.daily_loss_lockout)


if __name__ == "__main__":
    unittest.main()
