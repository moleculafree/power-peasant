"""Journal routes moved out of the Handler god object."""
from __future__ import annotations


class JournalRoutes:
    def __init__(self, *, journal_snapshot, clear_journal, query_int,
                 finite_float, journal_max, log_levels):
        self.journal_snapshot = journal_snapshot
        self.clear_journal = clear_journal
        self.query_int = query_int
        self.finite_float = finite_float
        self.journal_max = journal_max
        self.log_levels = log_levels

    def read(self, handler, query):
        if not handler._require_local():
            return
        handler._reply(self.journal_snapshot(
            after=self.query_int(query, "after", 0, 0, 10 ** 12),
            limit=self.query_int(query, "limit", 200, 1, self.journal_max)))

    def clear(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
        except Exception:
            body = {}
        levels = body.get("levels")
        if isinstance(levels, list):
            levels = {str(item) for item in levels
                      if str(item) in self.log_levels}
            if not levels:
                handler._reply({"ok": True, "removed": 0})
                return
        else:
            levels = None
        from_ts = self.finite_float(body.get("from"))
        to_ts = self.finite_float(body.get("to"))
        if from_ts is not None and to_ts is not None and from_ts > to_ts:
            handler._reply_error("invalid period", 400)
            return
        handler._reply(self.clear_journal(from_ts, to_ts, levels))
