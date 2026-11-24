"""The injection log: JSON Lines, one object per injected change."""

import json
import os
from datetime import datetime, timezone

ENV = "NBS_SIM_INJECTION_LOG"


def now_iso():
    t = datetime.now(timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


class InjectionLog:
    """Appends events to ``path``; with ``path`` None, writes nothing."""

    def __init__(self, path, source, scenario=None):
        self.path = path
        self.source = source
        self.scenario = scenario
        self._file = open(path, "a", buffering=1) if path else None

    @classmethod
    def open(cls, path, source, scenario=None):
        """A log at ``path``, else at $NBS_SIM_INJECTION_LOG, else none."""
        return cls(path or os.environ.get(ENV) or None, source, scenario)

    def event(self, event, *, t_rel=None, step=None, effect=None, values=None,
              pvs=None, ok=True, error=None, **extra):
        record = {
            "t": now_iso(),
            "t_rel": None if t_rel is None else round(t_rel, 3),
            "source": self.source,
            "scenario": self.scenario,
            "step": step,
            "event": event,
            "effect": effect,
            "values": values,
            "pvs": pvs,
            "ok": ok,
            "error": error,
        }
        record.update(extra)
        if self._file is not None:
            self._file.write(json.dumps(record) + "\n")
        return record

    def close(self):
        if self._file is not None:
            self._file.close()
            self._file = None
