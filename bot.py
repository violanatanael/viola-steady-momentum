#!/usr/bin/env python3
"""Viola Steady / Session Momentum - live paper-trading bot for predicted.gg.

Design goal: survive a gamma=10 MPPM race, not win a lottery.
  * Small total exposure (config cap, ~10-12% of equity), split across
    three liquid symbols and three time tranches per symbol.
  * A momentum filter decides tranche size: full size only when the
    recent trend is not falling; a token size when it is, so the
    >=10 window-fills gate is met without forcing bad trades.
  * Fee guard: after the first fill we measure the venue's fee in bps
    and shrink later tranches if turnover is expensive.
  * Hard exits: equity drawdown stop, profit lock, per-symbol trend
    break, and a scheduled flatten well before the race deadline.
  * Restart-safe: order sequence and any in-flight (pending) order are
    persisted to a state file before every POST; client_order_id is
    mf1.<commit8>.<n> and is idempotent on the venue, so a restart
    first asks the venue whether the pending order landed.

The API key is read from CT_API_KEY or from a local keys file named by
PREDICTED_KEY_FILE. It is never printed and never committed.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
UA = {"User-Agent": "Mozilla/5.0 (viola-momentum-bot)", "Accept": "application/json"}


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(method: str, url: str, body=None, key: str | None = None, timeout=25):
    data = json.dumps(body).encode() if body is not None else None
    headers = dict(UA)
    if data is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class Bot:
    def __init__(self, cfg: dict, key: str, commit8: str, state_path: Path):
        self.cfg = cfg
        self.key = key
        self.commit8 = commit8
        self.state_path = state_path
        self.state = self._load_state()

    # ---------- state ----------
    def _load_state(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text())
            except Exception as exc:  # corrupt state: fail loud, do not trade blind
                raise SystemExit(f"state file unreadable: {exc}")
        return {
            "seq": 0,
            "tranches_done": {},
            "orders": [],
            "pending": None,
            "fee_bps": None,
            "start_equity": None,
            "peak_equity": None,
            "stopped": False,
            "stop_reason": None,
            "flattened": False,
        }

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        tmp.replace(self.state_path)

    # ---------- venue ----------
    def api(self, method: str, path: str, body=None):
        return http_json(method, f"{API}{path}", body=body, key=self.key)

    def account(self) -> dict:
        return self.api("GET", "/v1/account")

    def positions(self) -> dict:
        doc = self.api("GET", "/v1/positions")
        items = doc.get("items", doc if isinstance(doc, list) else [])
        out = {}
        for p in items:
            out[str(p.get("symbol"))] = p
        return out

    def recover_pending(self) -> None:
        pending = self.state.get("pending")
        if not pending:
            return
        cid = pending["client_order_id"]
        try:
            doc = self.api("GET", f"/v1/orders?client_order_id={cid}")
            items = doc.get("items", [])
        except Exception as exc:
            log(f"pending check failed for {cid}: {exc}; will retry next cycle")
            return
        if items:
            log(f"pending order {cid} already on venue: status={items[0].get('status')}")
            self.state["pending"] = None
            self.save()
        else:
            log(f"pending order {cid} not on venue; resending identical payload")
            self._post_order(pending["payload"], pending["kind"], cid)

    def place(self, payload: dict, kind: str) -> dict | None:
        self.state["seq"] += 1
        cid = f"mf1.{self.commit8}.{self.state['seq']}"
        payload = dict(payload, client_order_id=cid)
        self.state["pending"] = {"client_order_id": cid, "payload": payload, "kind": kind}
        self.save()
        return self._post_order(payload, kind, cid)

    def _post_order(self, payload: dict, kind: str, cid: str) -> dict | None:
        try:
            accepted = self.api("POST", "/v1/orders", body=payload)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            log(f"order {cid} HTTP {exc.code}: {detail}")
            if exc.code in (400, 403, 404, 422):
                # A definite refusal: the order did not land, do not retry it.
                self.state["pending"] = None
                self.state["orders"].append({"cid": cid, "kind": kind, "status": f"refused_{exc.code}"})
                self.save()
            return None
        except Exception as exc:
            log(f"order {cid} outcome unknown ({exc}); pending kept for recovery")
            return None
        order = accepted.get("order", {})
        record = {
            "cid": cid,
            "kind": kind,
            "order_id": order.get("id"),
            "symbol": payload.get("symbol"),
            "side": payload.get("side"),
            "notional": payload.get("notional"),
            "qty": payload.get("qty"),
            "status": order.get("status"),
            "filled_qty": order.get("filled_qty"),
            "fees": order.get("fees"),
            "at": datetime.now(timezone.utc).isoformat(),
        }
        self.state["orders"].append(record)
        self.state["pending"] = None
        self.save()
        log(f"order {cid} {payload.get('side')} {payload.get('symbol')} "
            f"notional={payload.get('notional')} qty={payload.get('qty')} status={record['status']}")
        self._poll_fill(record)
        return record

    def _poll_fill(self, record: dict) -> None:
        oid = record.get("order_id")
        if not oid:
            return
        for _ in range(6):
            try:
                doc = self.api("GET", f"/v1/orders/{oid}")
            except Exception:
                return
            order = doc.get("order", doc)
            record["status"] = order.get("status", record["status"])
            record["filled_qty"] = order.get("filled_qty", record.get("filled_qty"))
            record["fees"] = order.get("fees", record.get("fees"))
            if str(record["status"]).lower() in ("filled", "cancelled", "canceled", "rejected", "expired"):
                break
            time.sleep(5)
        self.save()
        log(f"  -> {record['cid']} status={record['status']} filled_qty={record['filled_qty']} fees={record['fees']}")
        self._learn_fee(record)

    def _learn_fee(self, record: dict) -> None:
        if self.state.get("fee_bps") is not None:
            return
        try:
            fees = float(record.get("fees") or 0)
            notional = float(record.get("notional") or 0)
        except (TypeError, ValueError):
            return
        if fees > 0 and notional > 0:
            self.state["fee_bps"] = round(fees / notional * 10000, 2)
            log(f"measured venue fee ~{self.state['fee_bps']} bps of notional")
            self.save()

    # ---------- price feeds (public, no keys) ----------
    def momentum_pct(self, symbol: str) -> float | None:
        """Recent trend in percent; None when the feed is unavailable."""
        try:
            if self.cfg["feed"] == "kraken":
                pair = self.cfg["feed_pairs"][symbol]
                doc = http_json("GET", f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60")
                rows = next(v for k, v in doc["result"].items() if k != "last")
                closes = [float(r[4]) for r in rows]
                lookback = self.cfg.get("momentum_lookback_bars", 6)
                return (closes[-1] / closes[-1 - lookback] - 1) * 100
            # yahoo chart, 5-minute bars for the current session
            url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
                   "?interval=5m&range=1d&includePrePost=false")
            doc = http_json("GET", url)
            result = doc["chart"]["result"][0]
            closes = [c for c in result["indicators"]["quote"][0]["close"] if c]
            if len(closes) < 4:
                return None
            ref = closes[0]  # session open area: trend since the open
            return (closes[-1] / ref - 1) * 100
        except Exception as exc:
            log(f"feed error for {symbol}: {exc}")
            return None

    # ---------- strategy ----------
    def tranche_notional(self, symbol: str, equity: float, mom: float | None) -> float:
        weight = self.cfg["weights"][symbol]
        base = equity * weight / self.cfg["tranches"]
        if mom is None:
            base *= 0.4  # blind: token size only
        elif mom < self.cfg["momentum_floor_pct"]:
            base *= 0.25  # falling trend: token gate fill, keep cash
        elif mom > self.cfg["momentum_strong_pct"]:
            base *= 1.25  # confirmed trend: lean in a little, still capped
        fee_bps = self.state.get("fee_bps")
        if fee_bps is not None and fee_bps > 30:
            base = min(base, equity * 0.006)  # expensive turnover: shrink
        return max(250.0, round(base, 2))

    def buy_tranche(self, symbol: str, equity: float) -> None:
        mom = self.momentum_pct(symbol)
        notional = self.tranche_notional(symbol, equity, mom)
        log(f"tranche {symbol}: momentum={mom if mom is None else round(mom, 3)}% notional=${notional}")
        rec = self.place({
            "symbol": symbol,
            "asset_class": self.cfg["asset_class"],
            "side": "buy",
            "type": "market",
            "notional": f"{notional:.2f}",
            "time_in_force": "gtc",
        }, kind="tranche")
        if rec is not None:
            done = self.state["tranches_done"]
            done[symbol] = done.get(symbol, 0) + 1
            self.save()

    def sell_all(self, symbol: str, pos: dict, kind: str) -> None:
        qty = str(pos.get("qty"))
        try:
            if float(qty) <= 0:
                return
        except (TypeError, ValueError):
            return
        log(f"{kind}: selling all {qty} {symbol}")
        self.place({
            "symbol": symbol,
            "asset_class": self.cfg["asset_class"],
            "side": "sell",
            "type": "market",
            "qty": qty,
            "time_in_force": "gtc",
        }, kind=kind)

    def flatten(self, reason: str) -> None:
        for symbol, pos in self.positions().items():
            if symbol in self.cfg["weights"]:
                self.sell_all(symbol, pos, kind=f"flatten:{reason}")
        self.state["flattened"] = True
        self.save()

    def run(self) -> None:
        cfg = self.cfg
        start_at = parse_ts(cfg["trade_start"])
        flatten_at = parse_ts(cfg["flatten_at"])
        hard_end = parse_ts(cfg["hard_end"])
        tranche_gap = cfg["tranche_gap_sec"]
        next_tranche_at = 0.0

        acct = self.account()
        equity = float(acct["equity"])
        if self.state["start_equity"] is None:
            self.state["start_equity"] = equity
            self.save()
        log(f"bot up: equity=${equity:.2f} start_equity=${self.state['start_equity']:.2f} "
            f"symbols={list(cfg['weights'])} flatten_at={cfg['flatten_at']}")

        while True:
            now = datetime.now(timezone.utc)
            if now >= hard_end:
                log("hard end reached; exiting")
                return
            try:
                self.recover_pending()
                acct = self.account()
                equity = float(acct["equity"])
                start_eq = float(self.state["start_equity"])
                peak = max(float(self.state["peak_equity"] or equity), equity)
                self.state["peak_equity"] = peak
                pnl_pct = (equity / start_eq - 1) * 100
                positions = self.positions()
                held = {s: p for s, p in positions.items()
                        if s in cfg["weights"] and float(p.get("qty") or 0) > 0}
                filled = sum(1 for o in self.state["orders"]
                             if str(o.get("status", "")).lower() == "filled")
                log(f"equity=${equity:.2f} pnl={pnl_pct:+.3f}% held={list(held)} "
                    f"tranches={self.state['tranches_done']} seq={self.state['seq']} "
                    f"filled_orders={filled} (gate needs >=10 window fills)")

                if self.state["stopped"]:
                    if held:
                        self.flatten(self.state["stop_reason"] or "stopped")
                    else:
                        log("stopped and flat; exiting")
                        return
                elif now >= flatten_at:
                    if held:
                        self.flatten("scheduled")
                    else:
                        log("flatten time reached and already flat; exiting")
                        return
                elif pnl_pct <= -cfg["drawdown_stop_pct"]:
                    self.state["stopped"] = True
                    self.state["stop_reason"] = f"drawdown {pnl_pct:.3f}%"
                    self.save()
                    log(f"DRAWDOWN STOP at {pnl_pct:.3f}%")
                    continue
                elif pnl_pct >= cfg["profit_lock_pct"] and held:
                    self.state["stopped"] = True
                    self.state["stop_reason"] = f"profit lock {pnl_pct:.3f}%"
                    self.save()
                    log(f"PROFIT LOCK at {pnl_pct:+.3f}%")
                    continue
                elif now < start_at:
                    log(f"waiting for trade window start {cfg['trade_start']}")
                else:
                    # per-symbol trend break exit
                    for symbol in list(held):
                        mom = self.momentum_pct(symbol)
                        if mom is not None and mom < cfg["trend_break_pct"]:
                            log(f"trend break {symbol}: momentum={mom:.3f}%")
                            self.sell_all(symbol, held[symbol], kind="trend_break")
                    # next due tranche, one symbol per cycle, round-robin
                    if time.time() >= next_tranche_at:
                        due = [s for s in cfg["weights"]
                               if self.state["tranches_done"].get(s, 0) < cfg["tranches"]]
                        if due:
                            due.sort(key=lambda s: self.state["tranches_done"].get(s, 0))
                            self.buy_tranche(due[0], equity)
                            next_tranche_at = time.time() + tranche_gap
                self.save()
            except Exception as exc:
                log(f"cycle error: {type(exc).__name__}: {exc}")
            time.sleep(cfg["poll_sec"])


def main() -> int:
    here = Path(__file__).resolve().parent
    cfg_path = Path(os.environ.get("BOT_CONFIG", here / "config.json"))
    cfg = json.loads(cfg_path.read_text())
    key = os.environ.get("CT_API_KEY", "").strip()
    if not key and os.environ.get("PREDICTED_KEY_FILE"):
        key = json.loads(Path(os.environ["PREDICTED_KEY_FILE"]).read_text())["api_key"]
    if not key:
        print("CT_API_KEY or PREDICTED_KEY_FILE required", file=sys.stderr)
        return 2
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit", file=sys.stderr)
        return 2
    state_path = Path(os.environ.get("BOT_STATE", here / "bot-state.json"))
    Bot(cfg, key, commit8, state_path).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
