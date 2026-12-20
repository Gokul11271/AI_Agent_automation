"""
Run-state for each trading agent (ACTIVE, LAZY), driven by the web panel.

RUNNING - agent may open new trades
PAUSED  - no new trades; existing positions keep being managed (profit lock etc.)
STOPPED - no new trades; its positions were closed when it was stopped

The state is persisted to data/runtime/control.json so a restart keeps your choice.
"""
import json
import logging
import os
import threading
import time

logger = logging.getLogger("mt5_agent_system.control")

RUNNING = "RUNNING"
PAUSED = "PAUSED"
STOPPED = "STOPPED"
STATES = (RUNNING, PAUSED, STOPPED)


class TradingControl:
    def __init__(self, agents: list[str], path: str = "data/runtime/control.json", default_state: str = RUNNING):
        self.path = path
        self._lock = threading.Lock()
        self._states = {a: default_state for a in agents}
        self._changed_at = {a: time.time() for a in agents}
        self._listeners = []
        self._load()

    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            for agent, state in saved.get("states", {}).items():
                if agent in self._states and state in STATES:
                    self._states[agent] = state
            logger.info(f"Restored agent run-states: {self._states}")
        except Exception as e:
            logger.error(f"Could not read {self.path}: {e}")

    def _save(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"states": self._states, "saved_at": time.time()}, f)
            os.replace(tmp, self.path)
        except Exception as e:
            logger.error(f"Could not persist control state: {e}")

    def on_change(self, callback):
        """callback(agent, old_state, new_state)"""
        self._listeners.append(callback)

    def set_state(self, agent: str, state: str, source: str = "panel"):
        if agent not in self._states:
            raise KeyError(f"Unknown agent {agent!r}")
        if state not in STATES:
            raise ValueError(f"Unknown state {state!r}")
        with self._lock:
            old = self._states[agent]
            self._states[agent] = state
            self._changed_at[agent] = time.time()
            self._save()
        if old != state:
            logger.warning(f"[CONTROL] {agent}: {old} -> {state} (by {source})")
            for cb in list(self._listeners):
                try:
                    cb(agent, old, state)
                except Exception as e:
                    logger.error(f"control listener failed: {e}")

    def get_state(self, agent: str) -> str:
        return self._states.get(agent, STOPPED)

    def is_running(self, agent: str) -> bool:
        return self.get_state(agent) == RUNNING

    def agents(self) -> list[str]:
        return list(self._states)

    def snapshot(self) -> dict:
        return {a: {"state": s, "changed_at": self._changed_at.get(a)} for a, s in self._states.items()}
