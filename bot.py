#!/usr/bin/env python3
"""Consensus Reader live trading bot (predicted-predictions-week-01).

Derives a YES consensus price for each open Polymarket binary market from the
venue's public trade prints (EW mean of YES fills and 1 - NO fills), buys the
heavy favorite side at or below 0.90, and holds to settlement.

Python 3.12+ stdlib only. Auth key is read from the CT_API_KEY env var and is
never logged.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.utils import parsedate_to_datetime
from pathlib import Path

BASE_URL = "https://api.predicted.gg"
API_KEY_ENV = "CT_API_KEY"
REPO_DIR = Path(__file__).resolve().parent
STATE_PATH = Path(os.environ.get("BOT_STATE_PATH", str(REPO_DIR / "state.json")))
COMMIT8_PATH = Path(os.environ.get("BOT_COMMIT8_PATH", str(REPO_DIR / "commit8")))

CYCLE_SECONDS = 120
EW_WINDOW = 20
EW_ALPHA = 2.0 / (EW_WINDOW + 1)
MIN_PRINTS = 3
ENTRY_LOW = 0.80
ENTRY_HIGH = 0.92
PRICE_OFFSET = 0.01
ORDER_QTY = "50"
NOTIONAL_CAP = 30000.0
MAX_OPEN_ORDERS = 40
HTTP_MAX_RETRIES = 3
TOP_CANDIDATES = 5
EQUITY = 100000.0
STALE_ORDER_SECONDS = 30 * 60
WARM_EVENT_LIMIT = 2000
FEED_PAGE_LIMIT = 100
FEED_MAX_PAGES_PER_CYCLE = 20
REQUEST_TIMEOUT = 20
CLIENT_ID_PREFIX = "mf1."

_COMMIT8 = None


class ApiError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def log(message):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        print(f"{ts} {message}", flush=True)
    except Exception:
        pass


def to_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        try:
            return float(str(value).strip())
        except (TypeError, ValueError):
            return None


def field_from(obj, names):
    if not isinstance(obj, dict):
        return None
    for name in names:
        if name in obj and obj[name] not in (None, ""):
            return obj[name]
    return None


def pick(event, item, names):
    value = field_from(event, names)
    if value is not None:
        return value
    if isinstance(event, dict):
        for key in ("data", "payload", "fill", "order", "details"):
            sub = event.get(key)
            if isinstance(sub, dict):
                value = field_from(sub, names)
                if value is not None:
                    return value
    return field_from(item, names)


def parse_ts(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_commit8():
    global _COMMIT8
    if _COMMIT8:
        return _COMMIT8
    candidates = [COMMIT8_PATH, REPO_DIR / "commit8", Path.cwd() / "commit8"]
    for path in candidates:
        try:
            text = Path(path).read_text(encoding="utf-8").strip()
            if text:
                _COMMIT8 = text.split()[0].strip().lower()[:8]
                return _COMMIT8
        except OSError:
            continue
    log("WARN commit8 file not found; using 00000000")
    _COMMIT8 = "00000000"
    return _COMMIT8


def api_key():
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        raise ApiError("CT_API_KEY is not set", None)
    return key


def retry_after_seconds(exc):
    headers = exc.headers or {}
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())

def api_request(method, path, params=None, body=None):
    key = api_key()
    url = BASE_URL + path
    if params:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "User-Agent": "consensus-reader/1.0",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"

    attempts = HTTP_MAX_RETRIES + 1
    last_error = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                raw = resp.read()
                if not raw:
                    return {}
                try:
                    return json.loads(raw.decode("utf-8"))
                except ValueError:
                    return {"_raw": raw.decode("utf-8", "replace")[:500]}
        except urllib.error.HTTPError as exc:
            status = exc.code
            retry_after = retry_after_seconds(exc)
            try:
                err_body = exc.read().decode("utf-8", "replace")[:500]
            except Exception:
                err_body = ""
            if status in (429, 503):
                last_error = ApiError(f"HTTP {status}: {err_body}", status)
                if attempt >= attempts - 1:
                    break
                wait = retry_after if retry_after is not None else float(min(2 ** attempt * 2, 30))
                wait = max(0.5, float(wait))
                log(
                    f"HTTP {status} {method} {path}; retry {attempt + 1}/{HTTP_MAX_RETRIES} "
                    f"in {wait:.1f}s"
                )
                time.sleep(wait)
                continue
            raise ApiError(f"HTTP {status} {method} {path}: {err_body}", status)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = ApiError(f"{type(exc).__name__}: {exc}", None)
            if attempt < attempts - 1:
                wait = float(min(2 ** attempt, 10))
                log(f"NET ERROR {method} {path}: {exc}; retry in {wait:.0f}s")
                time.sleep(wait)
                continue
            raise last_error
    if last_error is not None:
        raise last_error
    raise ApiError("request failed", None)


def extract_items(data, keys):
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
            if isinstance(value, dict):
                for nested in ("items", "data", "results"):
                    inner = value.get(nested)
                    if isinstance(inner, list):
                        return [x for x in inner if isinstance(x, dict)]
    return []


def normalize_state(raw):
    if not isinstance(raw, dict):
        raw = {}
    state = {}
    state["cursor"] = raw.get("cursor")
    ewma = raw.get("ewma")
    state["ewma"] = ewma if isinstance(ewma, dict) else {}
    try:
        state["order_counter"] = int(raw.get("order_counter", 0) or 0)
    except (TypeError, ValueError):
        state["order_counter"] = 0
    entered = raw.get("entered")
    state["entered"] = [str(x) for x in entered] if isinstance(entered, list) else []
    state["warmed"] = bool(raw.get("warmed", False))
    state["sample_logged"] = bool(raw.get("sample_logged", False))
    cache = raw.get("instruments_cache")
    state["instruments_cache"] = cache if isinstance(cache, dict) else {}
    try:
        state["instruments_cache_ts"] = float(raw.get("instruments_cache_ts", 0) or 0)
    except (TypeError, ValueError):
        state["instruments_cache_ts"] = 0.0
    return state


def load_state():
    if STATE_PATH.exists():
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            return normalize_state(raw)
        except Exception as exc:
            log(f"WARN state load failed: {type(exc).__name__}: {exc}")
    return normalize_state({})


def save_state(state):
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
        tmp.write_text(
            json.dumps(state, separators=(",", ":"), sort_keys=True),
            encoding="utf-8",
        )
        os.replace(tmp, STATE_PATH)
    except Exception as exc:
        log(f"ERROR state save: {type(exc).__name__}: {exc}")


def update_consensus(state, symbol, price):
    book = state["ewma"]
    rec = book.get(symbol)
    if not isinstance(rec, dict):
        rec = None
    if rec is None:
        book[symbol] = {"mean": float(price), "count": 1}
        return
    old_mean = to_float(rec.get("mean"))
    try:
        old_count = int(rec.get("count", 0) or 0)
    except (TypeError, ValueError):
        old_count = 0
    if old_mean is None:
        old_mean = float(price)
        old_count = 0
    new_mean = old_mean + EW_ALPHA * (float(price) - old_mean)
    book[symbol] = {"mean": new_mean, "count": old_count + 1}


def no_symbol_for(yes_symbol):
    if yes_symbol.endswith("_YES.POLYMARKET"):
        return yes_symbol[: -len("_YES.POLYMARKET")] + "_NO.POLYMARKET"
    if yes_symbol.endswith("YES.POLYMARKET"):
        return yes_symbol[: -len("YES.POLYMARKET")] + "NO.POLYMARKET"
    return None


def clamp_prob(value):
    return max(0.0, min(1.0, value))


def consensus_yes(state, yes_symbol, min_prints=MIN_PRINTS):
    book = state["ewma"]
    parts = []
    rec = book.get(yes_symbol)
    if isinstance(rec, dict):
        mean = to_float(rec.get("mean"))
        try:
            count = int(rec.get("count", 0) or 0)
        except (TypeError, ValueError):
            count = 0
        if mean is not None and count > 0:
            parts.append((clamp_prob(mean), count))
    no_sym = no_symbol_for(yes_symbol)
    if no_sym:
        rec_no = book.get(no_sym)
        if isinstance(rec_no, dict):
            mean = to_float(rec_no.get("mean"))
            try:
                count = int(rec_no.get("count", 0) or 0)
            except (TypeError, ValueError):
                count = 0
            if mean is not None and count > 0:
                parts.append((clamp_prob(1.0 - mean), count))
    total = sum(count for _, count in parts)
    if total < min_prints or total <= 0:
        return None, total
    weighted = sum(price * count for price, count in parts)
    return weighted / total, total


def process_feed_item(state, item):
    if not isinstance(item, dict):
        return
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else item
    event_type = item.get("type") or payload.get("type")
    if event_type != "order.filled":
        return
    instrument = payload.get("instrument") if isinstance(payload.get("instrument"), dict) else {}
    symbol = instrument.get("symbol") or payload.get("symbol")
    if not isinstance(symbol, str) or not symbol.upper().endswith(".POLYMARKET"):
        return
    asset_class = instrument.get("asset_class") or payload.get("asset_class")
    if asset_class is not None and str(asset_class).lower() != "prediction":
        return
    order = payload.get("order") if isinstance(payload.get("order"), dict) else {}
    price_f = to_float(order.get("avg_fill_price") or order.get("limit_price") or order.get("price"))
    if price_f is None:
        notional = to_float(order.get("notional"))
        qty_f = to_float(order.get("filled_qty") or order.get("qty"))
        if notional is not None and qty_f and qty_f > 0:
            price_f = notional / qty_f
    if price_f is None or price_f <= 0.0 or price_f > 1.0:
        return
    update_consensus(state, symbol, price_f)


def probe_feed_has_items(after):
    data = api_request("GET", "/v1/feed", params={"after": str(after), "limit": 1})
    items = data.get("items") if isinstance(data, dict) else data
    return bool(items)


def find_recent_start():
    """Binary search the current max feed seq, return start ~2000 events back."""
    lo, hi = 1, 1
    try:
        while probe_feed_has_items(hi) and hi < 100_000_000:
            lo = hi
            hi *= 2
    except Exception:
        return "0"
    # smallest after with no items is > max seq; search between lo and hi
    while lo < hi - 1:
        mid = (lo + hi) // 2
        try:
            if probe_feed_has_items(mid):
                lo = mid
            else:
                hi = mid
        except Exception:
            return str(max(1, lo - 2000))
    return str(max(1, lo - 2000))


def poll_feed(state):
    if not state.get("warmed"):
        if not state.get("cursor"):
            try:
                state["cursor"] = find_recent_start()
                log("WARM_START cursor=" + str(state["cursor"]))
            except Exception as exc:
                log(f"WARM_START failed: {exc}")
                state["cursor"] = "0"
        page_limit = max(1, WARM_EVENT_LIMIT // FEED_PAGE_LIMIT)
        max_items = WARM_EVENT_LIMIT
    else:
        page_limit = FEED_MAX_PAGES_PER_CYCLE
        max_items = FEED_MAX_PAGES_PER_CYCLE * FEED_PAGE_LIMIT

    pages = 0
    processed = 0
    while pages < page_limit and processed < max_items:
        params = {"limit": FEED_PAGE_LIMIT}
        cursor = state.get("cursor")
        if cursor is None or cursor == "":
            params["after"] = "0"
        else:
            params["after"] = cursor
        try:
            data = api_request("GET", "/v1/feed", params=params)
        except ApiError as exc:
            if exc.status == 400 and (cursor is None or cursor == ""):
                params.pop("after", None)
                data = api_request("GET", "/v1/feed", params=params)
            else:
                raise
        items = []
        if isinstance(data, dict):
            raw_items = data.get("items")
            if isinstance(raw_items, list):
                items = raw_items
        elif isinstance(data, list):
            items = data

        if items and not state.get("sample_logged"):
            try:
                log("SAMPLE_FEED_ITEM " + json.dumps(items[0], separators=(",", ":"))[:2000])
            except Exception:
                pass
            state["sample_logged"] = True

        for item in items:
            if processed >= max_items:
                break
            try:
                process_feed_item(state, item)
            except Exception as exc:
                log(f"WARN feed item: {type(exc).__name__}: {exc}")
            processed += 1

        next_cursor = None
        if isinstance(data, dict):
            next_cursor = data.get("next_cursor")
        if next_cursor in (None, ""):
            for item in reversed(items):
                if isinstance(item, dict) and item.get("seq") is not None:
                    next_cursor = item.get("seq")
                    break
        if next_cursor not in (None, ""):
            state["cursor"] = next_cursor

        has_more = bool(data.get("has_more")) if isinstance(data, dict) else False
        pages += 1
        if not has_more or not items:
            break

    if not state.get("warmed"):
        state["warmed"] = True
        log(f"WARMED feed cursor={state.get('cursor')} prints_symbols={len(state['ewma'])}")
    save_state(state)


def is_open_instrument(instrument):
    if not isinstance(instrument, dict):
        return False
    resolution = str(instrument.get("resolution_status", "")).strip().lower()
    if instrument.get("tradable") is False:
        return False
    return resolution == "open" and str(instrument.get("status", "")).strip().lower() in ("open", "active", "")


def fetch_instruments():
    data = api_request("GET", "/v1/instruments", params={"asset_class": "prediction"})
    items = extract_items(data, ("items", "instruments", "data", "results"))
    result = {}
    for inst in items:
        symbol = inst.get("symbol")
        if not isinstance(symbol, str) or not symbol:
            continue
        asset_class = inst.get("asset_class")
        if asset_class is not None and str(asset_class).lower() != "prediction":
            continue
        result[symbol] = inst
    return result


def fetch_open_orders():
    data = api_request("GET", "/v1/orders", params={"status": "open"})
    return extract_items(data, ("items", "orders", "data", "results"))


def fetch_positions():
    data = api_request("GET", "/v1/positions")
    return extract_items(data, ("items", "positions", "data", "results"))


def fetch_account():
    return api_request("GET", "/v1/account")


def order_remaining_qty(order):
    qty = None
    for key in ("qty", "quantity", "size"):
        qty = to_float(order.get(key))
        if qty is not None:
            break
    if qty is None:
        return None
    filled = 0.0
    for key in ("filled_qty", "fill_qty"):
        filled = to_float(order.get(key))
        if filled is not None:
            break
    if filled is None:
        filled = 0.0
    remaining = qty - filled if filled > 0.0 else qty
    return max(remaining, 0.0)


def cancel_stale_orders(open_orders):
    now = datetime.now(timezone.utc)
    remaining_orders = []
    for order in open_orders:
        if not isinstance(order, dict):
            continue
        oid = order.get("id") or order.get("order_id")
        cid = str(order.get("client_order_id") or "")
        ours = (not cid) or cid.startswith(CLIENT_ID_PREFIX)
        rem_qty = order_remaining_qty(order)
        if rem_qty is not None and rem_qty <= 0.0:
            continue
        ts = None
        for key in ("created_at", "accepted_at", "updated_at", "timestamp"):
            ts = parse_ts(order.get(key))
            if ts is not None:
                break
        if ours and oid and ts is not None:
            age = (now - ts).total_seconds()
            if age > STALE_ORDER_SECONDS:
                try:
                    api_request(
                        "DELETE",
                        f"/v1/orders/{urllib.parse.quote(str(oid), safe='')}",
                    )
                    log(f"CANCEL stale order={oid} symbol={order.get('symbol')} age_s={age:.0f}")
                    continue
                except ApiError as exc:
                    if exc.status == 404:
                        log(f"CANCEL stale order={oid} already gone")
                        continue
                    log(f"ERROR cancel order={oid}: {exc}")
        remaining_orders.append(order)
    return remaining_orders


def position_symbol_qty(position):
    if not isinstance(position, dict):
        return None, None
    symbol = position.get("symbol")
    qty = None
    for key in ("qty", "quantity", "size", "position", "balance", "net_qty"):
        qty = to_float(position.get(key))
        if qty is not None:
            break
    return symbol, qty


def position_notional(position, qty):
    for key in ("notional", "market_value", "value"):
        value = to_float(position.get(key))
        if value is not None:
            return abs(value)
    price = None
    for key in (
        "mark_price",
        "current_price",
        "price",
        "last_price",
        "avg_price",
        "average_price",
        "entry_price",
    ):
        price = to_float(position.get(key))
        if price is not None:
            break
    if price is None:
        price = 1.0
    return abs(qty) * abs(price)


def order_notional(order):
    if not isinstance(order, dict):
        return 0.0
    rem = order_remaining_qty(order)
    if rem is None or rem <= 0.0:
        return 0.0
    price = None
    for key in ("limit_price", "price"):
        price = to_float(order.get(key))
        if price is not None:
            break
    if price is None:
        price = 1.0
    return rem * abs(price)


def count_orders_on(open_orders, symbol):
    count = 0
    for order in open_orders:
        if isinstance(order, dict) and order.get("symbol") == symbol:
            count += 1
    return count


def price_increment(instrument):
    for key in ("price_increment", "tick_size", "min_price_increment", "price_tick"):
        value = instrument.get(key)
        if value not in (None, ""):
            try:
                inc = Decimal(str(value))
                if inc > 0:
                    return inc
            except InvalidOperation:
                pass
    return Decimal("0.01")


def compute_limit_price(y, instrument):
    inc = price_increment(instrument)
    raw = Decimal(str(y + PRICE_OFFSET))
    ticks = (raw / inc).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    price = ticks * inc
    one = Decimal("1")
    max_price = one - inc if inc < one else Decimal("0.99")
    if price <= 0:
        price = inc
    if price > max_price:
        price = max_price
    return price


def fmt_decimal(value):
    text = format(value.normalize(), "f")
    return text


def place_order(state, symbol, limit_price):
    commit8 = load_commit8()
    n = int(state.get("order_counter", 0)) + 1
    client_order_id = f"{CLIENT_ID_PREFIX}{commit8}.{n}"
    body = {
        "client_order_id": client_order_id,
        "symbol": symbol,
        "asset_class": "prediction",
        "side": "buy",
        "qty": ORDER_QTY,
        "type": "limit",
        "limit_price": fmt_decimal(limit_price),
        "time_in_force": "gtc",
    }
    try:
        resp = api_request("POST", "/v1/orders", body=body)
    except ApiError as exc:
        log(f"ERROR order symbol={symbol} cid={client_order_id}: {exc}")
        return False

    order = resp.get("order") if isinstance(resp, dict) else None
    status = ""
    if isinstance(order, dict):
        status = str(order.get("status", "")).strip().lower()
    elif isinstance(resp, dict):
        status = str(resp.get("status", "")).strip().lower()
    if status in ("rejected", "failed", "canceled", "cancelled", "error"):
        log(f"REJECTED order symbol={symbol} cid={client_order_id} status={status}")
        return False

    state["order_counter"] = n
    if symbol not in state["entered"]:
        state["entered"].append(symbol)
    save_state(state)
    order_id = ""
    if isinstance(order, dict):
        order_id = order.get("id") or order.get("order_id") or ""
    log(
        f"BUY symbol={symbol} qty={ORDER_QTY} limit={fmt_decimal(limit_price)} "
        f"cid={client_order_id} order_id={order_id} status={status or 'accepted'}"
    )
    return True


def entry_distance(price):
    if price < ENTRY_LOW:
        return ENTRY_LOW - price
    if price > ENTRY_HIGH:
        return price - ENTRY_HIGH
    return 0.0

def log_top_candidates(state, instruments, excluded, open_orders, limit=TOP_CANDIDATES):
    scored = []
    for symbol, instrument in instruments.items():
        if not isinstance(symbol, str) or not symbol.endswith("YES.POLYMARKET"):
            continue
        if not is_open_instrument(instrument):
            continue
        if symbol in excluded or count_orders_on(open_orders, symbol) >= 1:
            continue
        y, nprints = consensus_yes(state, symbol)
        if y is None:
            continue
        scored.append((entry_distance(y), y, nprints, symbol))
    scored.sort(key=lambda row: (row[0], -row[1], row[3]))
    parts = []
    for rank, (distance, y, nprints, symbol) in enumerate(scored[:limit], 1):
        parts.append(
            f"rank={rank} symbol={symbol} y={y:.4f} prints={nprints} "
            f"dist_to_entry={distance:.4f}"
        )
    log("TOP_CANDIDATES " + (" | ".join(parts) if parts else "none"))

def evaluate_entries(state, instruments, positions, open_orders):
    held = set()
    pos_notional = 0.0
    for position in positions:
        symbol, qty = position_symbol_qty(position)
        if symbol and qty is not None and abs(qty) > 1e-12:
            held.add(symbol)
            pos_notional += position_notional(position, qty)

    open_order_notional = 0.0
    for order in open_orders:
        open_order_notional += order_notional(order)
    total_notional = pos_notional + open_order_notional

    entered = set(state.get("entered", []))
    log_top_candidates(state, instruments, held | entered, open_orders)
    open_order_count = len(open_orders)
    candidates = []
    for symbol, instrument in instruments.items():
        if not isinstance(symbol, str):
            continue
        if not symbol.endswith("YES.POLYMARKET"):
            continue
        if not is_open_instrument(instrument):
            continue
        candidates.append(symbol)
    candidates.sort()

    for symbol in candidates:
        try:
            instrument = instruments.get(symbol)
            if not is_open_instrument(instrument):
                continue
            y, nprints = consensus_yes(state, symbol)
            if y is None:
                continue
            if not (ENTRY_LOW <= y <= ENTRY_HIGH):
                continue
            if symbol in held:
                continue
            if symbol in entered:
                continue
            if count_orders_on(open_orders, symbol) >= 1:
                continue
            sibling = no_symbol_for(symbol)
            if sibling and sibling in instruments and not is_open_instrument(instruments[sibling]):
                log(f"SKIP symbol={symbol} reason=sibling_not_open sibling={sibling}")
                continue
            if open_order_count >= MAX_OPEN_ORDERS:
                log(
                    f"BLOCK symbol={symbol} reason=max_open_orders "
                    f"open={open_order_count} cap={MAX_OPEN_ORDERS}"
                )
                continue
            limit_price = compute_limit_price(y, instrument)
            new_notional = float(Decimal(ORDER_QTY) * limit_price)
            if total_notional + new_notional > NOTIONAL_CAP:
                log(
                    f"SKIP symbol={symbol} reason=notional_cap total={total_notional:.2f} "
                    f"new={new_notional:.2f} cap={NOTIONAL_CAP:.0f}"
                )
                continue
            log(
                f"ENTRY signal symbol={symbol} y={y:.4f} prints={nprints} "
                f"limit={fmt_decimal(limit_price)} total_before={total_notional:.2f}"
            )
            if place_order(state, symbol, limit_price):
                total_notional += new_notional
                open_order_notional += new_notional
                open_order_count += 1
                entered.add(symbol)
        except Exception as exc:
            log(f"ERROR evaluate symbol={symbol}: {type(exc).__name__}: {exc}")


def run_cycle(state):
    poll_feed(state)

    instruments_fresh = False
    instruments = {}
    try:
        instruments = fetch_instruments()
        if not isinstance(instruments, dict):
            instruments = {}
        state["instruments_cache"] = instruments
        state["instruments_cache_ts"] = time.time()
        instruments_fresh = True
        open_count = sum(1 for inst in instruments.values() if is_open_instrument(inst))
        log(f"CYCLE instruments_total={len(instruments)} open={open_count}")
    except Exception as exc:
        log(f"ERROR instruments refresh: {type(exc).__name__}: {exc}")

    if not instruments_fresh:
        log("SKIP entries: instruments refresh failed (never buy into unverified state)")
        save_state(state)
        return

    open_orders = None
    try:
        open_orders = fetch_open_orders()
        open_orders = cancel_stale_orders(open_orders)
    except Exception as exc:
        log(f"ERROR open orders: {type(exc).__name__}: {exc}")
        open_orders = None

    positions = None
    try:
        positions = fetch_positions()
    except Exception as exc:
        log(f"ERROR positions: {type(exc).__name__}: {exc}")
        positions = None

    if open_orders is None or positions is None:
        log("SKIP entries: open orders or positions unavailable")
        save_state(state)
        return

    evaluate_entries(state, instruments, positions, open_orders)
    save_state(state)


def main():
    log(f"START consensus-reader pid={os.getpid()} commit8={load_commit8()} state={STATE_PATH}")
    state = load_state()
    while True:
        started = time.monotonic()
        try:
            run_cycle(state)
        except KeyboardInterrupt:
            log("STOP interrupted")
            save_state(state)
            return 0
        except Exception as exc:
            log(f"ERROR cycle: {type(exc).__name__}: {exc}")
            try:
                save_state(state)
            except Exception:
                pass
            time.sleep(10)
            continue
        elapsed = time.monotonic() - started
        sleep_for = max(1.0, CYCLE_SECONDS - elapsed)
        try:
            time.sleep(sleep_for)
        except KeyboardInterrupt:
            log("STOP interrupted")
            save_state(state)
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception as exc:
        log(f"FATAL {type(exc).__name__}: {exc}")
        time.sleep(5)
        sys.exit(0)
