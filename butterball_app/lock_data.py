"""Encrypts the game data and photos, so that they can go on a public website.

It also removes the thief's name during the getaway window. bridge.py sets the folders.
"""
import base64, hashlib, hmac, io, json, os, secrets, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    sys.exit("Missing package. Run: pip install cryptography pillow")

HERE = Path(__file__).resolve().parent
PRIVATE, SITE = HERE / "private", HERE / "site"
OUT, CODE = SITE / "butterball.lock.json", PRIVATE / "passcode.txt"
ITER = 600_000
# Only these fields leave this computer. Anything else in game.json (an address, a note) is dropped.
TOP = ("tz", "start", "end", "now", "night", "hideMinutes", "donate", "banquet", "rules")
b64 = lambda b: base64.b64encode(b).decode()


def passcode():
    if not CODE.exists():
        abc = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alike characters
        CODE.write_text("-".join("".join(secrets.choice(abc) for _ in range(4)) for _ in range(5)) + "\n", encoding="utf-8")
        print("Made a new passcode in private/passcode.txt")
    code = CODE.read_text(encoding="utf-8").strip().lower()
    if len(code) < 16:
        sys.exit("The passcode is too short. Use 16 or more characters, or delete private/passcode.txt to get a new one.")
    return code


def make_key(code, salt):
    return hashlib.pbkdf2_hmac("sha256", code.encode(), salt, ITER, 32)


def when(text):
    t = datetime.fromisoformat(text)
    if t.tzinfo is None:
        sys.exit(f'This time has no UTC offset: {text}. Write it like 2027-11-01T18:00:00-06:00')
    return t


def public_game(g, names):
    now = when(g["now"]) if g.get("now") else datetime.now(timezone.utc)
    window = timedelta(minutes=g.get("hideMinutes", 0))
    ids = {p["id"] for p in g["players"]}
    holds = []
    for i, h in enumerate(g["holds"]):
        if h["p"] not in ids:
            sys.exit(f'Hold {i + 1} uses the id "{h["p"]}", but that id is not in "players".')
        start = when(h["from"])
        if h.get("to"):
            when(h["to"])
        # Getaway window: the name and the photo stay on this computer. The starting house is not secret.
        secret = i > 0 and now < when(g["end"]) and now < start + window
        o = {"p": None if secret else h["p"], "from": h["from"], "to": h.get("to")}
        if h.get("photo") and not secret:
            o["photo"] = names(h["photo"])
        holds.append(o)
    pens = []
    for x in g.get("penalties", []):
        if x["p"] not in ids:
            sys.exit(f'A penalty uses the id "{x["p"]}", but that id is not in "players".')
        when(x["at"])
        pens.append({"p": x["p"], "minutes": float(x["minutes"]), "reason": str(x.get("reason", "")), "at": x["at"]})
    return {**{k: g[k] for k in TOP if k in g}, "penalties": pens,
            "players": [{"id": p["id"], "name": p["name"]} for p in g["players"]], "holds": holds}


def lock(url="", quiet=False):
    """Locks everything. Returns True if the data changed."""
    code = passcode()
    try:
        g = json.loads((PRIVATE / "game.json").read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        sys.exit(f"private/game.json has a typing error at line {e.lineno}: {e.msg}")

    # Reuse the old key if the passcode did not change. This also tells us if the data changed.
    old = key = None
    if OUT.exists():
        try:
            env = json.loads(OUT.read_text(encoding="utf-8"))
            k = make_key(code, base64.b64decode(env["salt"]))
            old = AESGCM(k).decrypt(base64.b64decode(env["iv"]), base64.b64decode(env["data"]), None)
            key, salt = k, base64.b64decode(env["salt"])
        except (InvalidTag, KeyError, ValueError):
            print("The passcode changed. Everything will be locked again with the new one.")
    if key is None:
        salt = os.urandom(16)
        key = make_key(code, salt)

    used = set()
    pics = SITE / "photos"

    def photo(name):
        if name is True:
            return True
        from PIL import Image, ImageOps
        src = (PRIVATE / "photos" / name).resolve()
        if not src.is_relative_to(PRIVATE.resolve()) or not src.is_file():
            sys.exit(f"Photo not found: private/photos/{name}")
        raw = src.read_bytes()
        out = pics / (hmac.new(key, raw, "sha256").hexdigest()[:20] + ".lock")
        used.add(out.name)
        if not out.exists():
            im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
            im.thumbnail((1400, 1400))
            bare = Image.new("RGB", im.size)  # a fresh picture: no GPS position, date or camera data
            bare.paste(im)
            buf = io.BytesIO()
            bare.save(buf, "JPEG", quality=82)
            pics.mkdir(parents=True, exist_ok=True)
            iv = os.urandom(12)
            out.write_bytes(iv + AESGCM(key).encrypt(iv, buf.getvalue(), None))
        return "photos/" + out.name

    new = json.dumps(public_game(g, photo), ensure_ascii=False, separators=(",", ":")).encode()
    if new == old:
        if not quiet:
            print("No change. Nothing written.")
    else:
        iv = os.urandom(12)
        env = {"v": 1, "iter": ITER, "salt": b64(salt), "iv": b64(iv), "data": b64(AESGCM(key).encrypt(iv, new, None))}
        tmp = OUT.with_suffix(".tmp")
        tmp.write_text(json.dumps(env), encoding="utf-8")
        tmp.replace(OUT)
        print("Locked data written to site/butterball.lock.json")
    for f in pics.glob("*.lock") if pics.exists() else []:
        if f.name not in used:
            f.unlink()
    if url or (old is None and not quiet):
        print(f"Player link: {url or 'YOUR-PAGE-ADDRESS/'}#key={code}")
    return new != old
