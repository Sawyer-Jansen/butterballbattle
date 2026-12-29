"""Butterball Battle for Home Assistant: Traccar -> game log -> encrypted data -> GitHub Pages."""
import base64, hashlib, json, os, sys, time
import urllib.error, urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import lock_data
import traccar_feed as feed

OPTIONS = Path(os.environ.get("BB_OPTIONS", "/data/options.json"))
DATA, CONF = Path(os.environ.get("BB_DATA", "/data")), Path(os.environ.get("BB_CONFIG", "/config"))
GITHUB = os.environ.get("BB_GITHUB", "https://api.github.com")
EVERY = int(os.environ.get("BB_EVERY", "30"))
# Traccar uses the network of the Home Assistant machine. From an app, that machine is 172.30.32.1.
GUESSES = os.environ.get("BB_GUESSES", "http://172.30.32.1:8082 http://172.30.32.1:8072 https://172.30.32.1:8082 https://172.30.32.1:8072").split()


class Setup(Exception):
    """A setting that the person must fix."""


def say(text):
    print(f"{datetime.now():%b %d %H:%M}  {text}")


def say_once(text, told=set()):
    if text not in told:
        told.add(text)
        say(text)


# ---------- GitHub ----------
def github(opt, method, path, body=None):
    req = urllib.request.Request(f"{GITHUB}/repos/{opt['github_repo']}{path}", method=method, data=json.dumps(body).encode() if body else None, headers={
        "Authorization": f"Bearer {opt['github_token']}", "Accept": "application/vnd.github+json", "User-Agent": "butterball-battle", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def github_problem(e):
    if isinstance(e, urllib.error.HTTPError):
        return {401: "GitHub refused the token. Make a new one and put it in the Configuration tab.",
                403: "The GitHub token cannot write. Give it the permission Contents: read and write.",
                404: "GitHub does not show this repository to the token. Check the repository name, and that the token includes it."
                }.get(e.code, f"GitHub answered with error {e.code}. The app will try again.")
    return f"Could not reach GitHub. The app will try again. ({getattr(e, 'reason', e)})"


def put_file(opt, name, content):
    path = f"/contents/docs/{name}"
    try:
        old = github(opt, "GET", path)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        old = {}
    # GitHub names each file by this hash, so an equal file needs no upload.
    if old.get("sha") == hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest():
        return
    body = {"message": "Update the leaderboard", "content": base64.b64encode(content).decode()}
    if old.get("sha"):
        body["sha"] = old["sha"]
    github(opt, "PUT", path, body)


def upload(opt, site, sent):
    """Sends new or changed files. Photos go first, so that the data never names a photo that is not there."""
    files = sorted(site.glob("photos/*.lock")) + [site / "butterball.lock.json"]
    count = 0
    for f in files:
        name, content = f.relative_to(site).as_posix(), f.read_bytes()
        mark = hashlib.sha256(content).hexdigest()
        if sent.get(name) != mark:
            put_file(opt, name, content)
            sent[name] = mark
            count += 1
    return count


# ---------- settings ----------
def read_options():
    o = json.loads(OPTIONS.read_text(encoding="utf-8"))
    o = {k: v.strip() if isinstance(v, str) else v for k, v in o.items()}
    repo = o.get("github_repo", "").removeprefix("https://").removeprefix("github.com/").removesuffix("/").removesuffix(".git")
    if repo.count("/") != 1:
        raise Setup("Type the GitHub repository like yourname/butterball in the Configuration tab.")
    o["github_repo"] = repo
    for k, label in (("traccar_token", "Traccar token"), ("github_token", "GitHub token")):
        if not o.get(k):
            raise Setup(f"The {label} is empty. Add it in the Configuration tab.")
    return o


def local_time(text, tz, label):
    try:
        return datetime.strptime(text.strip().replace("T", " ")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except ValueError:
        raise Setup(f'{label} is "{text}". Write it like 2027-11-01 18:00') from None


def find_traccar(opt):
    given = opt.get("traccar_url", "").rstrip("/")
    if given:
        return given if given.startswith("http") else "http://" + given
    for url in GUESSES:
        try:
            feed.api({"url": url, "token": opt["traccar_token"]}, "devices")
            return url
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403):
                return url  # this is Traccar; the token problem is reported later
        except Exception:
            pass
    raise Setup("Could not find Traccar. Type its address in the Configuration tab, like http://192.168.1.50:8082")


def prepare(opt):
    """Connects to Traccar, and makes or updates the game file. Returns the settings for the engine."""
    try:
        tz = ZoneInfo(opt["timezone"])
    except Exception:
        raise Setup(f'Unknown time zone: {opt["timezone"]}. Use one like America/Denver') from None
    cfg = {"url": find_traccar(opt), "token": opt["traccar_token"], "confirmMinutes": opt["confirm_minutes"], "maxAccuracy": 60}
    devices, zones = feed.api(cfg, "devices"), [z for z in feed.api(cfg, "geofences") if feed.read_area(z.get("area") or "")]
    say_once(f"Traccar found at {cfg['url']}. Devices: {', '.join(d['name'] for d in devices) or 'none'}. Zones: {', '.join(z['name'] for z in zones) or 'none'}.")
    want = opt.get("device", "")
    pick = [d for d in devices if d["name"].strip().lower() == want.lower()] if want else devices
    if len(pick) != 1:
        raise Setup("Type the tracker's name from the list above in the Configuration tab.")
    cfg["deviceId"] = pick[0]["id"]

    test, rows = opt["test_mode"], opt.get("players") or []
    if not rows and test:
        rows = [{"zone": z["name"], "name": z["name"]} for z in zones]
    if not rows:
        raise Setup("Add the players in the Configuration tab.")
    by_name, players, cfg["zones"] = {z["name"].strip().lower(): z for z in zones}, [], {}
    for p in rows:
        z = by_name.get(p["zone"].strip().lower())
        if not z:
            raise Setup(f'Traccar has no zone named "{p["zone"]}". Use a zone name from the list above.')
        players.append({"id": f"zone{z['id']}", "name": p["name"].strip()})
        cfg["zones"][str(z["id"])] = players[-1]["id"]

    if feed.GAME.exists():
        game = json.loads(feed.GAME.read_text(encoding="utf-8"))
    else:
        game = {"holds": []}
        if test:
            now = datetime.now(tz).replace(microsecond=0)
            game |= {"start": now.isoformat(), "end": (now + timedelta(days=7)).isoformat()}
    if not test:
        game["start"] = local_time(opt["season_start"], tz, "Season start").isoformat()
        game["end"] = local_time(opt["season_end"], tz, "Season end").isoformat()
        if game["end"] <= game["start"]:
            raise Setup("The season must end after it starts.")
    # A player who leaves the list keeps the holds that already happened.
    used, ids = {h["p"] for h in game["holds"]}, {p["id"] for p in players}
    players += [p for p in game.get("players", []) if p["id"] in used - ids]
    who = {p["name"].lower().removeprefix("the "): p["id"] for p in players}
    pens = []
    for x in opt.get("penalties") or []:
        pid = who.get(x["name"].strip().lower().removeprefix("the "))
        if not pid:
            raise Setup(f'A penalty names "{x["name"]}", but no player has that name.')
        pens.append({"p": pid, "minutes": x["minutes"], "reason": x["reason"], "at": local_time(x["when"], tz, "A penalty time").isoformat()})
    game = {"tz": opt["timezone"], "start": game["start"], "end": game["end"], "night": [0, 5], "hideMinutes": 2 if test else opt["getaway_minutes"],
            "donate": opt.get("donation_link") or "", "rules": opt.get("rules_link") or "", "banquet": opt.get("banquet") or "",
            "penalties": pens, "players": players, "holds": game["holds"]}
    feed.save(feed.GAME, game)
    return cfg


def folders(opt):
    """The test game and the real season have separate files. Both use one passcode."""
    kind = "test" if opt["test_mode"] else "season"
    private, site = CONF / kind, DATA / f"site-{kind}"
    (private / "photos").mkdir(parents=True, exist_ok=True)
    site.mkdir(parents=True, exist_ok=True)
    lock_data.PRIVATE, lock_data.SITE = private, site
    lock_data.OUT, lock_data.CODE = site / "butterball.lock.json", CONF / "passcode.txt"
    feed.GAME, feed.STATE = private / "game.json", private / "feed_state.json"
    return site


def main():
    opt = read_options()
    site = folders(opt)
    say("Test game." if opt["test_mode"] else "Real season.")
    cfg, sent, problem, linked = None, {}, "", False
    owner, repo = opt["github_repo"].split("/")
    page = f"https://{owner.lower()}.github.io/" + ("" if repo.lower() == f"{owner.lower()}.github.io" else f"{repo}/")
    while True:
        try:
            if cfg is None:
                cfg = prepare(opt)
            try:
                feed.update(cfg)
                trouble = None
            except Exception as e:  # still show the reveal and upload, even if Traccar is down
                trouble = e
            lock_data.lock(quiet=True)
            try:
                if upload(opt, site, sent):
                    say("Website data sent to GitHub.")
            except (urllib.error.URLError, OSError) as e:
                raise Setup(github_problem(e)) from None
            if not linked:
                say(f"Player link: {page}#key={lock_data.passcode()}")
                linked = True
            if trouble:
                raise trouble
            if problem:
                say("Working again.")
            problem = ""
        except (Exception, SystemExit) as e:
            text = str(e) if isinstance(e, (Setup, SystemExit)) else feed.explain(e)
            if text != problem:
                say(f"PROBLEM: {text}")
            problem = text
        time.sleep(EVERY)


if __name__ == "__main__":
    try:
        main()
    except Setup as e:
        say(f"PROBLEM: {e}")
        sys.exit(1)
