#!/usr/bin/env python3
"""Token Cockpit - capability API (mock data, in-memory state, stdlib only).

Run:  DATA_DIR=./mock-data PORT=8080 python3 server.py
Auth (mock): headers X-Role and X-Bank-Id (or ?role=&bankId= for browser testing).
"""
import datetime, glob, json, os, re, threading
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(HERE, "mock-data"))
PORT = int(os.environ.get("PORT", "8080"))
BANKS = ["UBS", "PostFinance", "TopCard"]

# ---------------------------------------------------------------- attribute catalog
# (label, key, description, group, available_today, core, source)
_UI, _CS = "ui_team", "cheat_sheet_provisional"
ATTRS = [
 ("Device name", "device_name", "Name of the device on which the token is installed.", "details", True, True, _UI),
 ("Device type", "device_type", "Type/category of the device (e.g. smartphone, tablet, wearable).", "details", True, True, _UI),
 ("Wallet Service Provider (WSP)", "wsp", "Wallet or token service provider (e.g. Apple Pay, Google Pay).", "details", True, True, _UI),
 ("Token status", "token_status", "Whether the token is active, deleted, or linked to a blocked card.", "details", True, True, _UI),
 ("Activation date", "activation_date", "Date when the token was activated.", "history", True, True, _UI),
 ("Activation method", "activation_method", "How the token was activated (e.g. SMS, in-app, 3DS, call center).", "activation", False, False, _UI),
 ("Activation channel", "activation_channel", "Specific channel used for activation (Apple/Google paths, SMS, in-app, 3DS, contact center call).", "activation", False, False, _UI),
 ("Apple activation path/category", "apple_activation_path", "Apple's internal activation path (e.g. Green Path or other path categories).", "activation", False, False, _UI),
 ("Deletion date", "deletion_date", "Date when the token was deleted.", "history", False, False, _UI),
 ("Activation type", "activation_type", "Additional classification of the activation (e.g. type of flow or process).", "activation", False, False, _UI),
 ("Linked transactions", "linked_transactions_count", "Transactions performed using the token.", "history", True, True, _UI),
 ("SMS destination mobile number", "sms_destination_mobile", "Mobile number to which the activation SMS was sent.", "activation", False, False, _UI),
 ("Activation location", "activation_location", "Country where the activation took place.", "activation", False, False, _CS),
 ("Linked wallets/services", "linked_wallet_services", "Wallets/services linked to the token.", "details", True, False, _CS),
 ("Card status context", "card_status_context", "Status of the underlying card, as context for the token.", "details", True, False, _CS),
 ("Linked merchant identifier", "linked_merchant_id", "Merchant identifier for card-on-file tokens.", "merchant", False, False, _CS),
 ("Linked merchant name (M4M)", "linked_merchant_name", "Merchant name for card-on-file tokens.", "merchant", False, False, _CS),
]
NOT_AVAILABLE = [a[1] for a in ATTRS if not a[4]]
CORE = [a[1] for a in ATTRS if a[5]]

# ---------------------------------------------------------------- permission model (mock auth)
# scope: "all" = every bank, "bank" = only X-Bank-Id's bank
ROLES = {
 "internal-team-lead": {"scope": "all",  "actions": ["view", "history", "block", "reactivate", "delete", "panic"]},
 "internal-intern":    {"scope": "all",  "actions": ["view"]},
 "bank-admin":         {"scope": "bank", "actions": ["view", "history", "block", "panic"]},
 "client-advisor":     {"scope": "bank", "actions": ["view", "history"]},
}

# ---------------------------------------------------------------- data
LOCK = threading.RLock()
S = {}

def _load(name):
    exact = os.path.join(DATA_DIR, name + ".json")
    hits = [exact] if os.path.exists(exact) else sorted(glob.glob(os.path.join(DATA_DIR, "*" + name + ".json")))
    if not hits:
        raise SystemExit(f"Missing {name}.json in {DATA_DIR} (set DATA_DIR)")
    with open(hits[0], encoding="utf-8") as f:
        return json.load(f)

def load_all():
    with LOCK:
        S["cust"] = {r["customer_id"]: r for r in _load("customers")}
        S["cards"] = {r["card_id"]: r for r in _load("cards")}
        S["dev"] = {r["device_id"]: r for r in _load("devices")}
        S["wal"] = {r["wallet_id"]: r for r in _load("wallets")}
        S["tok"] = {r["token_id"]: r for r in _load("tokens")}
        S["tx_count"] = Counter(r["token_id"] for r in _load("transactions"))
        S["ev"] = defaultdict(list)
        for e in _load("token_events"):
            S["ev"][e["token_id"]].append(e)
        S["ntf"] = defaultdict(list)
        for n in _load("notifications"):
            S["ntf"][n["token_event_id"]].append(n)
        S["cards_by_cust"] = defaultdict(list)
        for c in S["cards"].values():
            S["cards_by_cust"][c["customer_id"]].append(c["card_id"])
        S["tok_by_card"] = defaultdict(list)
        S["tok_by_dev"] = defaultdict(list)
        for t in S["tok"].values():
            S["tok_by_card"][t["card_id"]].append(t["token_id"])
            if t["device_id"]:
                S["tok_by_dev"][t["device_id"]].append(t["token_id"])
        S["deleted_at"] = {}
        S["seq"] = 900000

# ---------------------------------------------------------------- helpers
class ApiError(Exception):
    def __init__(self, status, code, message, **extra):
        self.status, self.body = status, {"error": code, "message": message, **extra}

def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def ctx_from(h, qs):
    role = h.headers.get("X-Role") or (qs.get("role") or [None])[0]
    bank = h.headers.get("X-Bank-Id") or (qs.get("bankId") or [None])[0]
    if role not in ROLES:
        raise ApiError(401, "UNAUTHENTICATED", "Send X-Role (one of: %s)." % ", ".join(ROLES))
    r = ROLES[role]
    if r["scope"] == "bank" and bank not in BANKS:
        raise ApiError(401, "UNAUTHENTICATED", "Role %s needs X-Bank-Id (one of: %s)." % (role, ", ".join(BANKS)))
    return {"role": role, "bank": bank if r["scope"] == "bank" else None, "actions": r["actions"], "scope": r["scope"]}

def need(ctx, action):
    if action not in ctx["actions"]:
        raise ApiError(403, "NOT_PERMITTED", f"Role '{ctx['role']}' may not '{action}'.", role=ctx["role"], required_action=action)

def in_scope(ctx, bank):
    return ctx["bank"] is None or ctx["bank"] == bank

def get_card(ctx, card_id):
    c = S["cards"].get(card_id)
    if not c or not in_scope(ctx, c["institution"]):
        raise ApiError(404, "NOT_FOUND", f"Card {card_id} not found.")   # 404, not 403: do not leak other banks' data
    return c

def get_token(ctx, token_id):
    t = S["tok"].get(token_id)
    if not t or not in_scope(ctx, t["institution_visibility"]):
        raise ApiError(404, "NOT_FOUND", f"Token {token_id} not found.")
    return t

def token_actions(ctx, t):
    card_ok = t["card_status_context"] == "CARD_ACTIVE"
    out = []
    if "block" in ctx["actions"] and t["token_status"] == "ACTIVE":
        out.append("suspend")
    if "reactivate" in ctx["actions"] and t["token_status"] == "SUSPENDED" and card_ok:
        out.append("reactivate")
    if "delete" in ctx["actions"] and t["token_status"] != "DELETED":
        out.append("delete")
    return out

def token_view(ctx, t, mode):
    w = S["wal"].get(t["wallet_id"]) if t["wallet_id"] else None
    d = S["dev"].get(t["device_id"]) if t["device_id"] else None
    name_missing = bool(d) and not d["device_name"]
    full = {
        "device_name": (d["device_name"] or f"Unnamed {d['device_type'].lower()} ({d['device_id']})") if d else None,
        "device_type": d["device_type"] if d else None,
        "wsp": w["wallet_service_provider"] if w else None,
        "token_status": t["token_status"],
        "activation_date": t["activation_date"],
        "activation_method": t["activation_method"],
        "activation_channel": t["activation_channel"],
        "apple_activation_path": t["apple_activation_path"],
        "deletion_date": S["deleted_at"].get(t["token_id"]),     # not in source data; only set by actions in this session
        "activation_type": t["activation_type"],
        "linked_transactions_count": S["tx_count"].get(t["token_id"], 0),
        "sms_destination_mobile": t["sms_destination_mobile_number"],
        "activation_location": t["activation_location_country"],
        "linked_wallet_services": t["linked_wallet_services"],
        "card_status_context": t["card_status_context"],
        "linked_merchant_id": t["linked_merchant_id"],
        "linked_merchant_name": t["linked_merchant_name"],
    }
    keys = CORE if mode == "core" else list(full)
    out = {"token_id": t["token_id"], "token_type": t["token_type"], "card_id": t["card_id"],
           "wallet_id": t["wallet_id"], "device_id": t["device_id"],
           "device_name_missing": name_missing, "allowed_actions": token_actions(ctx, t)}
    out.update({k: full[k] for k in keys})
    return out

def parse_filters(qs):
    status = {s for s in (qs.get("status") or [""])[0].split(",") if s}
    ttype = (qs.get("type") or [None])[0]
    mode = (qs.get("view") or ["core"])[0]
    if mode not in ("core", "extended"):
        raise ApiError(400, "BAD_REQUEST", "view must be core or extended.")
    return status, ttype, mode

def tokens_for(ctx, ids, qs):
    status, ttype, mode = parse_filters(qs)
    ts = [S["tok"][i] for i in ids if in_scope(ctx, S["tok"][i]["institution_visibility"])]
    if status: ts = [t for t in ts if t["token_status"] in status]
    if ttype:  ts = [t for t in ts if t["token_type"] == ttype]
    ts.sort(key=lambda t: (t["activation_date"] is None, t["activation_date"] or ""), reverse=False)
    return [token_view(ctx, t, mode) for t in ts], mode

def meta(ctx, mode):
    return {"view": mode, "role": ctx["role"], "bank": ctx["bank"], "allowed_actions": ctx["actions"],
            "not_available_today": NOT_AVAILABLE}

def card_summary(c):
    cu = S["cust"][c["customer_id"]]
    return {"card_id": c["card_id"], "masked_pan": c["masked_pan"], "scheme": c["scheme"],
            "card_status": c["card_status"], "card_status_since": c["card_status_since"],
            "card_product": c["card_product"], "institution": c["institution"],
            "customer_id": c["customer_id"], "customer_name": f"{cu['first_name']} {cu['last_name']}"}

# ---------------------------------------------------------------- endpoints
def ep_attributes(ctx, qs, body):
    return 200, [{"label": a[0], "key": a[1], "description": a[2], "group": a[3],
                  "available_today": a[4], "core": a[5], "source": a[6]} for a in ATTRS]

def ep_card(ctx, qs, body, card_id):
    need(ctx, "view")
    c = get_card(ctx, card_id)
    toks, mode = tokens_for(ctx, S["tok_by_card"][card_id], qs)
    return 200, {"card": card_summary(c), "tokens": toks, "count": len(toks), "meta": meta(ctx, mode)}

def ep_client(ctx, qs, body, cust_id):
    need(ctx, "view")
    cu = S["cust"].get(cust_id)
    cards = [S["cards"][i] for i in S["cards_by_cust"].get(cust_id, []) if in_scope(ctx, S["cards"][i]["institution"])]
    if not cu or not cards:
        raise ApiError(404, "NOT_FOUND", f"Client {cust_id} not found.")
    out, mode = [], "core"
    for c in cards:
        toks, mode = tokens_for(ctx, S["tok_by_card"][c["card_id"]], qs)
        out.append({"card": card_summary(c), "tokens": toks})
    client = {k: cu[k] for k in ("customer_id", "first_name", "last_name", "customer_type", "institution", "language", "city")}
    return 200, {"client": client, "cards": out, "meta": meta(ctx, mode)}

def ep_device(ctx, qs, body, dev_id):
    need(ctx, "view")
    d = S["dev"].get(dev_id)
    if not d: raise ApiError(404, "NOT_FOUND", f"Device {dev_id} not found.")
    toks, mode = tokens_for(ctx, S["tok_by_dev"].get(dev_id, []), qs)
    if ctx["bank"] and not toks:
        raise ApiError(404, "NOT_FOUND", f"Device {dev_id} not found.")
    rows = []
    for tv in toks:
        c = S["cards"][tv["card_id"]]
        rows.append({"client_id": c["customer_id"], "card": card_summary(c), "token": tv})
    dv = {"device_id": d["device_id"], "device_name": d["device_name"], "device_type": d["device_type"], "os": d["os"]}
    return 200, {"device": dv, "tokens": rows, "count": len(rows), "meta": meta(ctx, mode)}

def ep_clients(ctx, qs, body):
    need(ctx, "view")
    q = (qs.get("q") or [""])[0].strip().lower()
    if len(q) < 2: raise ApiError(400, "BAD_REQUEST", "q needs at least 2 characters (name, customer id, or last 4 of card).")
    res = []
    for cu in S["cust"].values():
        cards = [S["cards"][i] for i in S["cards_by_cust"].get(cu["customer_id"], []) if in_scope(ctx, S["cards"][i]["institution"])]
        if not cards: continue
        hay = f"{cu['customer_id']} {cu['first_name']} {cu['last_name']}".lower()
        if q in hay or any(c["masked_pan"].endswith(q) for c in cards):
            res.append({"customer_id": cu["customer_id"], "name": f"{cu['first_name']} {cu['last_name']}",
                        "customer_type": cu["customer_type"], "cards": [c["card_id"] for c in cards]})
        if len(res) >= 20: break
    return 200, {"results": res, "count": len(res)}

def ep_token(ctx, qs, body, token_id):
    need(ctx, "view")
    t = get_token(ctx, token_id)
    return 200, {"token": token_view(ctx, t, "extended"), "meta": meta(ctx, "extended")}

def ep_history(ctx, qs, body, token_id):
    need(ctx, "history")
    get_token(ctx, token_id)
    evs = sorted(S["ev"].get(token_id, []), key=lambda e: e["event_timestamp"])
    out = [{**e, "notifications": S["ntf"].get(e["token_event_id"], [])} for e in evs]
    return 200, {"token_id": token_id, "events": out, "count": len(out)}

def _add_event(t, etype, reason, ctx):
    S["seq"] += 1
    e = {"token_event_id": f"EVT-{S['seq']}", "token_id": t["token_id"], "event_type": etype, "event_timestamp": now(),
         "event_channel": "CONTACT_CENTER", "event_reason": reason, "triggered_by": "BANK"}
    S["ev"][t["token_id"]].append(e)
    return e

def _reason(body, default):
    r = (body or {}).get("reason", default)
    if r not in ("CUSTOMER_REQUEST", "FRAUD_SUSPECTED", "PANIC_BUTTON"):
        raise ApiError(400, "BAD_REQUEST", "reason must be CUSTOMER_REQUEST, FRAUD_SUSPECTED or PANIC_BUTTON.")
    return r

def ep_action(ctx, qs, body, token_id, action):
    need(ctx, {"suspend": "block", "reactivate": "reactivate", "delete": "delete"}[action])
    t = get_token(ctx, token_id)
    reason = _reason(body, "CUSTOMER_REQUEST")
    with LOCK:
        st = t["token_status"]
        if action == "suspend":
            if st != "ACTIVE": raise ApiError(409, "INVALID_STATE", f"Only ACTIVE tokens can be suspended (is {st}).", current_status=st)
            t["token_status"] = "SUSPENDED"; ev = _add_event(t, "SUSPENDED", reason, ctx)
        elif action == "reactivate":
            if st != "SUSPENDED": raise ApiError(409, "INVALID_STATE", f"Only SUSPENDED tokens can be reactivated (is {st}).", current_status=st)
            if t["card_status_context"] != "CARD_ACTIVE": raise ApiError(409, "CARD_NOT_ACTIVE", "Card is blocked or closed; token cannot be reactivated.", current_status=st)
            t["token_status"] = "ACTIVE"; ev = _add_event(t, "REACTIVATED", reason, ctx)
        else:
            if st == "DELETED": raise ApiError(409, "INVALID_STATE", "Token is already DELETED.", current_status=st)
            t["token_status"] = "DELETED"; S["deleted_at"][token_id] = now(); ev = _add_event(t, "DELETED", reason, ctx)
    return 200, {"token": token_view(ctx, t, "extended"), "event": ev}

def _panic(ctx, cards, reason):
    blocked, kept = [], Counter()
    with LOCK:
        for c in cards:
            for tid in S["tok_by_card"][c["card_id"]]:
                t = S["tok"][tid]
                if t["token_type"] != "DEVICE": kept["merchant_tokens_untouched"] += 1; continue
                if t["token_status"] != "ACTIVE": kept["device_tokens_not_active_skipped"] += 1; continue
                t["token_status"] = "SUSPENDED"
                _add_event(t, "SUSPENDED", reason, ctx)
                blocked.append(tid)
    return {"blocked_token_ids": blocked, "blocked_count": len(blocked), **kept}

def ep_panic_card(ctx, qs, body, card_id):
    need(ctx, "panic")
    c = get_card(ctx, card_id)
    return 200, {"scope": "card", "card_id": card_id, **_panic(ctx, [c], _reason(body, "PANIC_BUTTON"))}

def ep_panic_client(ctx, qs, body, cust_id):
    need(ctx, "panic")
    cards = [S["cards"][i] for i in S["cards_by_cust"].get(cust_id, []) if in_scope(ctx, S["cards"][i]["institution"])]
    if not cards: raise ApiError(404, "NOT_FOUND", f"Client {cust_id} not found.")
    return 200, {"scope": "client", "customer_id": cust_id, **_panic(ctx, cards, _reason(body, "PANIC_BUTTON"))}

def ep_reset(ctx, qs, body):
    load_all(); return 200, {"status": "reset"}

def ep_health(ctx, qs, body):
    return 200, {"status": "ok", "cards": len(S["cards"]), "tokens": len(S["tok"]), "roles": list(ROLES), "banks": BANKS}

ROUTES = [
 ("GET",  r"/api/health", ep_health, False),
 ("GET",  r"/api/attributes", ep_attributes, False),
 ("GET",  r"/api/clients", ep_clients, True),
 ("GET",  r"/api/cards/([^/]+)/tokens", ep_card, True),
 ("GET",  r"/api/clients/([^/]+)/cards", ep_client, True),
 ("GET",  r"/api/devices/([^/]+)/tokens", ep_device, True),
 ("GET",  r"/api/tokens/([^/]+)", ep_token, True),
 ("GET",  r"/api/tokens/([^/]+)/history", ep_history, True),
 ("POST", r"/api/tokens/([^/]+)/(suspend|reactivate|delete)", ep_action, True),
 ("POST", r"/api/cards/([^/]+)/panic", ep_panic_card, True),
 ("POST", r"/api/clients/([^/]+)/panic", ep_panic_client, True),
 ("POST", r"/api/admin/reset", ep_reset, False),
]

class H(BaseHTTPRequestHandler):
    def _send(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Role, X-Bank-Id")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers(); self.wfile.write(data)

    def do_OPTIONS(self): self._send(204, {})
    def do_GET(self): self._handle("GET")
    def do_POST(self): self._handle("POST")

    def _handle(self, method):
        u = urlparse(self.path); qs = parse_qs(u.query); path = u.path.rstrip("/") or "/"
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            for m, pat, fn, auth in ROUTES:
                mt = re.fullmatch(pat, path)
                if m == method and mt:
                    ctx = ctx_from(self, qs) if auth else None
                    with LOCK:
                        status, obj = fn(ctx, qs, body, *mt.groups())
                    return self._send(status, obj)
            raise ApiError(404, "NOT_FOUND", f"No route {method} {path}.")
        except ApiError as e:
            self._send(e.status, e.body)
        except json.JSONDecodeError:
            self._send(400, {"error": "BAD_REQUEST", "message": "Body must be valid JSON."})
    def log_message(self, fmt, *a): pass

if __name__ == "__main__":
    load_all()
    print(f"Token Cockpit API on http://localhost:{PORT}  (data: {DATA_DIR})")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
