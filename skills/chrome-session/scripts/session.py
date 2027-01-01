#!/usr/bin/env python3
"""Signed-in accounts that chrome-record can use, each under a short name.

  session.py open NAME URL    a normal Chrome window, in a profile of its own: the user signs in there, or creates the account,
                              then closes the window. What keeps them signed in is then saved under NAME
  session.py list             the accounts saved, their sites and their age
  session.py forget NAME      deletes an account saved here (the account itself stays on its site)
  session.py --check          self-check on an invented site

Kept in ~/.local/share/chrome-session, readable by this user only. Whoever has these files is signed in: never share or commit them.
"""
import asyncio, json, os, re, shutil, sqlite3, subprocess, sys, tempfile, time
from urllib.parse import urlsplit
try: from playwright.async_api import Error, async_playwright
except ImportError: sys.exit("missing: Playwright for Python")

ROOT = os.path.expanduser("~/.local/share/chrome-session")


def place(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name or ""): sys.exit(f"{name}: an account's name holds only small letters, digits and -")
    return os.path.join(ROOT, name)


def exists(name): return os.path.exists(os.path.join(place(name), "state.json"))


def load(name):
    if not exists(name): sys.exit(f'no account is saved as "{name}". The user signs in once: {os.path.realpath(__file__)} open {name} URL')
    return json.load(open(os.path.join(place(name), "state.json")))


def save(name, state):
    """All or nothing, readable by this user only."""
    os.makedirs(place(name), mode=0o700, exist_ok=True); os.chmod(ROOT, 0o700)
    f = os.path.join(place(name), "state.json")
    with open(os.open(f + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as o: json.dump(state, o)
    os.replace(f + ".part", f)


def refresh(name, now):
    """Many sites replace the key of a session while it is used, and the old one stops working: keep the newest.
    Only what was there at the sign-in: what a recording adds (a cart, a tip already closed) must not be there next time."""
    old = load(name)
    new = {(c["name"], c["domain"], c["path"]): c for c in now["cookies"]}
    old["cookies"] = [new.get((c["name"], c["domain"], c["path"]), c) for c in old["cookies"]]
    kept = {o["origin"]: {x["name"]: x["value"] for x in o["localStorage"]} for o in now["origins"]}
    for o in old["origins"]:
        for x in o["localStorage"]: x["value"] = kept.get(o["origin"], {}).get(x["name"], x["value"])
    save(name, old)


async def state_of(context):
    """What a context holds, and a warning if something could not be read."""
    try: return await context.storage_state(indexed_db=True), None
    except Error: return await context.storage_state(), "a part of what the site keeps in the browser (IndexedDB) can't be copied: if it then asks to sign in, this account can't be used"


def profile(name):
    """A profile that keeps a session when its window closes, and does not offer to save the password."""
    d = os.path.join(place(name), "profile"); f = os.path.join(d, "Default/Preferences")
    if not os.path.exists(f):
        os.makedirs(os.path.dirname(f), mode=0o700, exist_ok=True); os.chmod(ROOT, 0o700); os.chmod(place(name), 0o700)
        json.dump({"session": {"restore_on_startup": 1}, "credentials_enable_service": False}, open(f, "w"))
    return d


def sites(d, url):
    """The sites this profile has visited: what each one keeps can be read only from it."""
    out = [url]
    try:
        db = sqlite3.connect(f"file:{d}/Default/History?mode=ro&immutable=1", uri=True)
        out += [u for u, in db.execute("select url from urls order by last_visit_time desc")]; db.close()
    except sqlite3.Error: pass
    return list(dict.fromkeys(f"{u.scheme}://{u.netloc}" for u in map(urlsplit, out) if u.scheme in ("http", "https")))[:30]


async def read(d, url):
    async with async_playwright() as p:
        c = await p.chromium.launch_persistent_context(d, channel="chrome", chromium_sandbox=True, service_workers="block")
        try:
            async def blank(r): await r.fulfill(body="", content_type="text/html")
            await c.route("**/*", blank)  # nothing is asked to the sites
            page = await c.new_page()
            for s in sites(d, url):
                try: await page.goto(s, timeout=10000)
                except Error: pass
            return await state_of(c)
        finally: await c.close()


def running(d):
    """Chrome's lock names its process; the lock itself can stay after a stop."""
    for _ in range(30):
        try: os.kill(int(os.readlink(os.path.join(d, "SingletonLock")).rsplit("-", 1)[1]), 0)
        except (OSError, ValueError): return False
        time.sleep(.1)
    return True


def open_(name, url, hidden=()):
    if urlsplit(url).scheme not in ("http", "https"): sys.exit(f"not a web address: {url}")
    d = profile(name)
    print("a Chrome window is open: sign in there, then close it", flush=True)
    subprocess.run(["google-chrome", f"--user-data-dir={d}", "--password-store=basic", "--no-first-run", "--no-default-browser-check", *hidden, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if running(d): sys.exit("this window was already open: close it, then run this again")
    state, warning = asyncio.run(read(d, url))
    if warning: print("warning: " + warning)
    if not state["cookies"] and not state["origins"]: sys.exit("nothing to save: the site keeps nothing in this browser, so nobody is signed in")
    save(name, state)
    print(f'saved as "{name}": {describe(state)}\nA rehearsal will show if the sign-in is really kept')


def describe(state):
    return ", ".join(sorted({c["domain"].lstrip(".") for c in state["cookies"]} | {urlsplit(o["origin"]).netloc for o in state["origins"]}))


def check():
    import contextlib, http.server, io, signal, threading
    global ROOT
    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Type", "text/html")
            self.send_header("Set-Cookie", "short=1; HttpOnly"); self.send_header("Set-Cookie", "long=1; Max-Age=99999"); self.end_headers()
            self.wfile.write(b"<script>localStorage.token='first'</script>")
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site); threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/login"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t, contextlib.redirect_stdout(io.StringIO()):
        ROOT = os.path.join(t, "sessions")
        def close():  # as a person closing the window
            time.sleep(4); os.kill(int(os.readlink(os.path.join(ROOT, "me/profile/SingletonLock")).rsplit("-", 1)[1]), signal.SIGTERM)
        threading.Thread(target=close, daemon=True).start()
        open_("me", url, ["--headless=new"])
        s = load("me")
        assert {c["name"] for c in s["cookies"]} == {"short", "long"} and s["origins"][0]["localStorage"] == [{"name": "token", "value": "first"}], s
        assert all(os.stat(p).st_mode & 0o77 == 0 for p in (ROOT, ROOT + "/me", ROOT + "/me/state.json"))
        now = json.loads(json.dumps(s)); now["cookies"][0]["value"] = "2"; now["cookies"].append({**now["cookies"][0], "name": "cart"})
        now["origins"][0]["localStorage"] = [{"name": "token", "value": "second"}, {"name": "tip", "value": "closed"}]
        refresh("me", now); r = load("me")
        assert len(r["cookies"]) == 2 and r["cookies"][0]["value"] == "2" and r["origins"][0]["localStorage"] == [{"name": "token", "value": "second"}], r
        for bad in ("../x", "A b", ""):
            try: place(bad)
            except SystemExit: continue
            raise AssertionError(bad)
    print("ok")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a == ["--check"]: check()
    elif len(a) == 3 and a[0] == "open": open_(a[1], a[2])
    elif a == ["list"]:
        names = sorted(n for n in (os.listdir(ROOT) if os.path.isdir(ROOT) else []) if exists(n))
        for n in names: print(f"{n}: {describe(load(n))}, used {round((time.time() - os.path.getmtime(os.path.join(place(n), 'state.json'))) / 86400)} days ago")
        if not names: print("no account saved")
    elif len(a) == 2 and a[0] == "forget":
        if not os.path.isdir(place(a[1])): sys.exit(f"no account is saved as {a[1]}")
        shutil.rmtree(place(a[1])); print(f"{a[1]} is forgotten on this laptop")
    else: sys.exit(__doc__)
