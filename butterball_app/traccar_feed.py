"""The game engine: turns Traccar positions into a list of holds.

  - Butterball is "at" a house when its position is inside that house's zone.
  - A move counts only after it stays in the new place for "confirmMinutes".
    So a drive past a house, or one bad GPS point, does not count.
  - The old hold ends at the last position in the old zone.
    The new hold starts at the first position in the new zone.
  - No signal means no change. The real tracker loses power when it is unplugged;
    that needs its own rule, to be added with the tracker.
"""
import functools, json, math, re, ssl
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import lock_data

PRIVATE = Path(__file__).resolve().parent / "private"
CONFIG, STATE, GAME = PRIVATE / "traccar.json", PRIVATE / "feed_state.json", PRIVATE / "game.json"
UTC = timezone.utc


# ---------- Traccar ----------
def api(cfg, path, **query):
    url = f'{cfg["url"]}/api/{path}' + ("?" + urllib.parse.urlencode(query) if query else "")
    req = urllib.request.Request(url, headers={"Authorization": f'Bearer {cfg["token"]}', "Accept": "application/json"})
    # Traccar is on this same machine, where its certificate cannot match the address.
    with urllib.request.urlopen(req, timeout=20, context=ssl._create_unverified_context() if url.startswith("https") else None) as r:
        return json.loads(r.read().decode())


def stamp(text):
    return datetime.fromisoformat(re.sub(r"\.\d+", "", text).replace("Z", "+00:00").replace("+0000", "+00:00"))


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def positions(cfg, start, end):
    """All positions in a time range. A server can limit the size of one answer, so ask again until nothing is new."""
    found = {}
    while True:
        page = api(cfg, "positions", deviceId=cfg["deviceId"], **{"from": iso(start), "to": iso(end)}, offset=len(found))
        new = {p["id"]: p for p in page if p["id"] not in found}
        found.update(new)
        if len(new) < 100:
            return sorted(found.values(), key=lambda p: stamp(p["fixTime"]))


# ---------- zones ----------
def read_area(text):
    """Traccar stores a zone as CIRCLE (lat lon, meters) or POLYGON ((lat lon, lat lon, ...))."""
    n = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text)]
    if text.strip().upper().startswith("CIRCLE") and len(n) == 3:
        return ("circle", n[0], n[1], n[2])
    if text.strip().upper().startswith("POLYGON") and len(n) >= 6:
        return ("polygon", list(zip(n[::2], n[1::2])))
    return None  # a line is not a place


def meters(lat0, lon0, lat, lon):
    return (lon - lon0) * 111320 * math.cos(math.radians(lat0)), (lat - lat0) * 110574


def inside(area, lat, lon):
    if area[0] == "circle":
        return math.hypot(*meters(area[1], area[2], lat, lon)) <= area[3]
    pts, hit = area[1], False
    for (a, b), (c, d) in zip(pts, pts[-1:] + pts[:-1]):
        if (a > lat) != (c > lat) and lon < (d - b) * (lat - a) / (c - a) + b:
            hit = not hit
    return hit


def size(area):
    if area[0] == "circle":
        return math.pi * area[3] ** 2
    p = [meters(*area[1][0], *q) for q in area[1]]
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1]))) / 2


def player_at(zones, lat, lon):
    """The player whose zone holds this point. If zones overlap, the smallest zone wins."""
    hits = [(size(a), p) for a, p in zones if inside(a, lat, lon)]
    return min(hits)[1] if hits else None


# ---------- game log ----------
def step(holds, state, fixes, now, end, confirm, fmt):
    """Adds new positions to the game log. fixes = [(time, player or None)], in time order. Returns True on a change."""
    changed = False

    def settle(t):
        nonlocal changed
        c = state.get("next")
        if not c or t - stamp(c["since"]) < confirm or stamp(c["since"]) >= end:
            return
        cur = holds[-1] if holds and not holds[-1].get("to") else None
        if cur:
            left = max(stamp(state.get("seen") or c["since"]), stamp(cur["from"]))
            cur["to"] = fmt(min(left, stamp(c["since"])))
            changed = True
        if c["p"]:
            holds.append({"p": c["p"], "from": fmt(stamp(c["since"])), "to": None})
            state["seen"] = c["last"]
            changed = True
        elif not cur:
            return
        state["next"] = None

    for t, who in fixes:
        settle(t)  # the time before this position can already confirm the last move
        cur = holds[-1]["p"] if holds and not holds[-1].get("to") else None
        if who and who == cur:
            state["seen"], state["next"] = iso(t), None
        else:
            c = state.get("next")
            if not c or c["p"] != who:
                state["next"] = c = {"p": who, "since": iso(t)}
            c["last"] = iso(t)
            settle(t)
        state["last"] = iso(t)
    settle(now)
    return changed


def save(path, data):
    f = functools.partial(json.dumps, ensure_ascii=False)
    rows = [f' {f(k)}: ' + ("[\n  " + ",\n  ".join(map(f, v)) + "\n ]" if isinstance(v, list) and v and isinstance(v[0], dict) else f(v)) for k, v in data.items()]
    tmp = path.with_suffix(".tmp")
    tmp.write_text("{\n" + ",\n".join(rows) + "\n}\n", encoding="utf-8")
    tmp.replace(path)


def local(tz):
    try:
        from zoneinfo import ZoneInfo
        z = ZoneInfo(tz)
    except Exception:
        z = UTC  # Windows without the tzdata package: the times are still correct, only written in UTC
    return lambda t: t.astimezone(z).isoformat(timespec="seconds")


def update(cfg, now=None):
    now = now or datetime.now(UTC)
    game = json.loads(GAME.read_text(encoding="utf-8"))
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    begin, end = lock_data.when(game["start"]), lock_data.when(game["end"])
    confirm = timedelta(minutes=cfg["confirmMinutes"])
    if now < begin:
        return False
    zones = []
    for g in api(cfg, "geofences"):
        area = read_area(g.get("area") or "")
        if area and str(g["id"]) in cfg["zones"]:
            zones.append((area, cfg["zones"][str(g["id"])]))
    if not zones:
        raise ValueError("Traccar shows none of your player zones. Check the zones in Traccar and the player list.")
    after = stamp(state["last"]) if state.get("last") else begin
    fixes = []
    for p in positions(cfg, after, min(now, end + confirm)):
        t = stamp(p["fixTime"])
        if t <= after or t > now + timedelta(minutes=2) or not p.get("valid", True) or (p.get("accuracy") or 0) > cfg["maxAccuracy"]:
            continue
        fixes.append((t, player_at(zones, p["latitude"], p["longitude"])))
    before = json.dumps(state)
    names = {p["id"]: p["name"] for p in game["players"]}
    changed = step(game["holds"], state, fixes, now, end, confirm, local(game["tz"]))
    if changed:
        save(GAME, game)
        h = game["holds"][-1]
        print(f'{now.astimezone():%b %d %H:%M}  ' + (f'{names[h["p"]]}: hold ended' if h["to"] else f'Butterball is now with: {names[h["p"]]}'))
    if json.dumps(state) != before:
        save(STATE, state)
    return changed


def explain(e):
    if isinstance(e, urllib.error.HTTPError):
        return "Traccar refused the token. Make a new token and put it in the Configuration tab." if e.code in (401, 403) else f"Traccar answered with error {e.code}."
    if isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return f"Could not reach Traccar. Check the address and the port. ({getattr(e, 'reason', e)})"
    if isinstance(e, json.JSONDecodeError):
        return f"A file or an answer is not valid JSON: {e}"
    return f"{type(e).__name__}: {e}"
