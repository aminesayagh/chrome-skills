#!/usr/bin/env python3
"""Play the script of a video (made by video-script) in a hidden Chrome, and film it.

  record.py plan     SCRIPT                          what will be done and checked; opens nothing
  record.py rehearse SCRIPT [--stop-before NAME]     plays it fast, without filming
  record.py record   SCRIPT FOLDER [--width 1280]    plays it like a person: FOLDER/take-N.mp4, 1920x1080, 30 pictures a second,
                                                     with its bookmarks inside, and take-N.mouse.json, the path of the mouse
  record.py --check                                  self-check on an invented page

--stop-before  the name of the first step that must not happen in a rehearsal (sends, pays, creates, asks a real AI)
--width        the width of the page: smaller makes everything bigger in the video (1280, 960...)

The mouse, keyboard and screen of the laptop are never used. Nothing is ever overwritten.
"""
import argparse, asyncio, base64, json, os, random, re, subprocess, sys, tempfile, time
SKILLS = os.path.join(os.path.expanduser("~"), ".claude/skills")
sys.path[:0] = [f"{SKILLS}/video-script/scripts", f"{SKILLS}/filmcraft-bookmarks/scripts"]
try:
    import bookmarks, script
    from playwright.async_api import Error, async_playwright
except ImportError as e:
    sys.exit(f"missing: {e.name}. This needs the skills video-script and filmcraft-bookmarks, and Playwright for Python")

W, H, FPS = 1920, 1080, 30
ACTION, WAIT = 10, 120  # seconds before a step is a failure
ROLES = {"button": ["button"], "link": ["link"], "field": ["textbox", "searchbox", "combobox", "spinbutton"], "checkbox": ["checkbox"], "radio": ["radio"],
         "switch": ["switch"], "tab": ["tab"], "option": ["option"], "menu item": ["menuitem", "menuitemcheckbox", "menuitemradio"], "image": ["img"],
         "heading": ["heading"], "list": ["list", "listbox"], "table": ["table", "grid"], "section": ["region"], "dialog": ["dialog", "alertdialog"],
         "row": ["row"], "item": ["listitem"], "text": []}
ONE = r'([a-z]+(?: [a-z]+)?) "([^"]+)"'
TARGET = re.compile(rf'{ONE}(?: in {ONE})?$')


class Stop(Exception):
    pass


def target(text):
    """'button "Delete" in row "Invoice 12"' -> [("row", "Invoice 12"), ("button", "Delete")]"""
    m = TARGET.match((text or "").strip())
    if not m or m[1] not in ROLES or (m[3] and m[3] not in ROLES): return None
    return ([(m[3], m[4])] if m[3] else []) + [(m[1], m[2])]


def expected(text):
    """What the player can check: [(words, must be seen)]. The words in quotes; `no "words"` means gone."""
    return [(w, not no) for no, w in re.findall(r'(\bno )?"([^"]+)"', text or "", re.I)]


def problems(d):
    out = script.problems(d)
    if out: return out
    if d["script"]["account"]: out.append(f'account "{d["script"]["account"]}": this skill can\'t open a saved session yet')
    for s in d["steps"]:
        bad = lambda m: out.append(f"step {s['id']} ({s['name']}): {m}")
        if s["type"] == 1 and script.kind(s["source"]) != "web": bad(f"not a web page: {s['source']}")
        if s["type"] == 2 and s["target"] and not target(s["target"]): bad(f'target not understood: {s["target"]}. Write: button "Save", or button "Delete" in row "Invoice 12". Kinds: {", ".join(ROLES)}')
        if s["gesture"] == 4 and not target(s["value"]): bad("a drag needs in value the place to drop, written like a target")
        if s["type"] == 3 and not expected(s["expected"]): bad("a wait needs in expected, between quotes, the words that end it")
    return out


def plan(d):
    script.show(d); print("\nChecked by the player:")
    for s, inside in script.tree(d):
        for x in [*inside, s]:
            e = expected(x["expected"])
            if e or x["type"] != 1: print(f"   {x['name']}: " + (", ".join(f'{"sees" if y else "no longer sees"} "{w}"' for w, y in e) or "NOT CHECKED, no words in quotes"))


class Player:
    def __init__(self, page, scale, fast):
        self.page, self.scale, self.fast = page, scale, fast
        self.marks, self.trail, self.frames, self.notes = [], [], [], []
        self.hand, self.zero, self.changed = (page.viewport_size["width"] * .6, page.viewport_size["height"] * .6), time.time(), time.time()

    def now(self): return round((time.time() - self.zero) * 1000)

    async def rest(self, seconds): await asyncio.sleep(seconds * (.1 if self.fast else 1))

    async def film(self, folder):
        cdp = await self.page.context.new_cdp_session(self.page)
        def got(e):
            asyncio.ensure_future(self.ack(cdp, e["sessionId"]))
            f = f"{folder}/{len(self.frames):06}.jpg"
            with open(f, "wb") as o: o.write(base64.b64decode(e["data"]))
            self.frames.append((e["metadata"]["timestamp"], f)); self.changed = time.time()
        cdp.on("Page.screencastFrame", got)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92})
        for _ in range(50):
            if self.frames: break
            await asyncio.sleep(.1)
        else: raise Stop("Chrome gives no picture")
        self.zero = self.frames[0][0]  # Chrome and this program read the same clock

    async def ack(self, cdp, n):
        try: await cdp.send("Page.screencastFrameAck", {"sessionId": n})
        except Error: pass  # the page closed

    # --- finding

    async def find(self, where):
        end, why = time.time() + ACTION, ""
        while True:
            try:
                n, one = await self.look(where)
                if n == 1: return one
                why = f"{n} on the screen: say in which one, like: {where[-1][0]} \"{where[-1][1]}\" in row \"...\"" if n else "not on the page"
            except Error as e: why = str(e).splitlines()[0]  # the page is changing
            if time.time() > end: raise Stop(" in ".join(f'{k} "{n}"' for k, n in reversed(where)) + ": " + why)
            await asyncio.sleep(.1)

    async def look(self, where):
        for exact in (True, False):  # the whole name first, then a part of it
            hits = []
            for frame in self.page.frames:
                roots = [frame]
                for kind, name in where:
                    roots = [h for r in roots for h in await self.named(r, kind, name, exact)]
                hits += roots
            if hits: return len(hits), hits[0]
        return 0, None

    async def named(self, root, kind, name, exact):
        ways = [root.get_by_role(r, name=name, exact=exact) for r in ROLES[kind]]
        if kind == "field": ways = [root.get_by_label(name, exact=exact), root.get_by_placeholder(name, exact=exact), *ways]
        if kind == "text": ways = [root.get_by_text(name, exact=exact)]
        if kind in ("row", "item") and not exact: ways += [root.get_by_role(r).filter(has_text=name) for r in ROLES[kind]]
        for way in ways:
            if seen := [x for x in await way.all() if await x.is_visible()]: return seen
        return []

    async def sees(self, words):
        """2: on the screen, 1: on the page but out of the screen, 0: no"""
        best = 0
        for frame in self.page.frames:
            for way in (frame.get_by_text(words), frame.get_by_label(words), frame.get_by_placeholder(words)):
                for x in await way.all():
                    if await x.is_visible() and (b := await x.bounding_box()):
                        best = max(best, 2 if self.inside(b) else 1)
                        if best == 2: return 2
        return best

    def inside(self, b):
        v = self.page.viewport_size
        return b["y"] + min(b["height"], 20) <= v["height"] and b["y"] + b["height"] > 0 and b["x"] < v["width"] and b["x"] + b["width"] > 0

    async def until(self, text, seconds):
        for words, wanted in expected(text):
            end, n = time.time() + seconds, None
            while True:
                try: n = await self.sees(words)
                except Error: n = None  # the page is changing
                if n is not None and (n == 2) == wanted and not (n == 1 and not wanted): break
                if time.time() > end:
                    raise Stop(f'"{words}" ' + ("is still there" if not wanted else "is on the page but out of the screen: add a scroll" if n == 1 else "never appeared"))
                await asyncio.sleep(.1)

    # --- moving like a person

    async def glide(self, x, y):
        (x0, y0), far = self.hand, ((x - self.hand[0]) ** 2 + (y - self.hand[1]) ** 2) ** .5
        last, start = 0 if self.fast else min(.9, .25 + far / 1400), time.time()
        while True:
            k = min(1, (time.time() - start) / last) if last else 1
            e = k * k * (3 - 2 * k); self.hand = (x0 + (x - x0) * e, y0 + (y - y0) * e)
            await self.page.mouse.move(*self.hand)
            self.trail.append([self.now(), round(self.hand[0] * self.scale), round(self.hand[1] * self.scale)])
            if k == 1: return
            await asyncio.sleep(.014)

    async def scroll(self, what, through):
        """Brings it to the middle of the screen; `through`: then goes to its end. Without `what`: to the end of the page."""
        # what is left to scroll, and the middle of the area that scrolls: the mouse must be there
        left = """(e, through) => { const can = x => x.scrollHeight > x.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(x).overflowY);
            let p = e; do p = p.parentElement; while (p && !can(p)); if (p === document.body || p === document.documentElement) p = null;
            const own = through && can(e), r = e.getBoundingClientRect(), a = own ? r : p ? p.getBoundingClientRect() : {left: 0, right: innerWidth, top: 0, bottom: innerHeight};
            const mid = (x, y, most) => (Math.max(x, 0) + Math.min(y, most)) / 2, tall = r.height > a.bottom - a.top;
            return [own ? e.scrollHeight - e.clientHeight - e.scrollTop : tall ? r.bottom - a.bottom + 40 : through ? 0 : (r.top + r.bottom - a.top - a.bottom) / 2,
                    mid(a.left, a.right, innerWidth), mid(a.top, a.bottom, innerHeight)]; }"""
        if what:
            _, x, y = await what.evaluate(left, through)
            await self.glide(x, y)
        begin, before = self.now(), None
        for _ in range(60):  # again when the page moved less than asked, or grew on the way
            d = (await what.evaluate(left, through))[0] if what else await self.page.evaluate("document.documentElement.scrollHeight - innerHeight - scrollY")
            if abs(d) < 2 or (before is not None and abs(d - before) < 1): break  # there, or at the end of what can scroll
            before, done, moves = d, 0, []
            last, start = .01 if self.fast else max(.5, abs(d) / 800), time.time()
            while done != d:  # slow, fast, slow; not waiting for Chrome between two moves keeps it smooth
                k = min(1, (time.time() - start) / last); to = d if k == 1 else d * k * k * (3 - 2 * k)
                moves.append(asyncio.ensure_future(self.page.mouse.wheel(0, to - done))); done = to
                await asyncio.sleep(1 / 60)
            await asyncio.gather(*moves); await asyncio.sleep(.25)  # Chrome finishes its own smoothing
        return begin

    async def reach(self, where):
        """Finds it, brings it on the screen if needed, and puts the mouse on it. Gives its box."""
        one = await self.find(where)
        b = await one.bounding_box()
        v = self.page.viewport_size
        if b and not (0 <= b["y"] and b["y"] + b["height"] <= v["height"]):
            await self.scroll(one, False); await self.rest(.4); b = await one.bounding_box()
        if not b or not self.inside(b): raise Stop(f"{where[-1][0]} \"{where[-1][1]}\" can't be brought on the screen")
        await self.glide(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
        return one, b

    # --- steps

    def mark(self, s, parent, start, box=None, result=1):
        self.marks.append({"id": s["id"], "type": s["type"], "parent_id": parent, "name": s["name"], "start_ms": start, "end_ms": self.now(), "result": result,
                           "gesture": s["gesture"], "target_box": box and [round(box[k] * self.scale) for k in ("x", "y", "width", "height")]})

    async def act(self, s, scene):
        g, where, start, box, one = s["gesture"], target(s["target"]), None, None, None
        mouse, keys = self.page.mouse, self.page.keyboard
        try:
            if g == 3:
                one = await self.find(where) if where else None
                b = await one.bounding_box() if one else None
                v = self.page.viewport_size
                start = await self.scroll(one, bool(b) and b["y"] >= 0 and b["y"] + b["height"] <= v["height"] or bool(b) and b["height"] > v["height"])
                box = one and await one.bounding_box()
            elif g == 5:
                start = self.now(); await keys.press(s["value"])
            else:
                one, box = await self.reach(where); start = self.now()
                await self.rest(.25)  # the hover is seen before the click
                if g == 1: await one.click(delay=80, timeout=ACTION * 1000)
                elif g == 4:
                    to = await self.find(target(s["value"])); b = await to.bounding_box()
                    await mouse.down(); await self.rest(.2); await self.glide(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2); await self.rest(.2); await mouse.up()
                elif await one.evaluate("e => e.tagName") == "SELECT":
                    await one.focus(); await one.select_option(label=s["value"], timeout=ACTION * 1000)  # Chrome draws the open list outside the page: it can't be filmed
                else:
                    await one.click(delay=80, timeout=ACTION * 1000)
                    if await one.evaluate("e => e.value ?? e.textContent"): await keys.press("Control+A")
                    rhythm = random.Random(s["name"])  # uneven, but the same at each take
                    for c in s["value"]:
                        await keys.press("Enter") if c == "\n" else await keys.type(c)
                        await self.rest(rhythm.uniform(.045, .13) + (.09 if c in " ,.@" else 0))
            self.mark(s, scene, start, box)
            await self.until(s["expected"], ACTION)
        except (Stop, Error) as e:
            if start is None: start = self.now(); self.mark(s, scene, start, None, 2)
            elif self.marks and self.marks[-1]["id"] == s["id"]: self.marks[-1]["result"] = 2
            else: self.mark(s, scene, start, box, 2)
            raise Stop(f"{s['name']}: {str(e).splitlines()[0]}")

    async def lines(self):
        try: return set((await self.page.evaluate("document.body.innerText")).splitlines())
        except Error: return set()

    async def settle(self):
        """Until the picture stops changing, 3 seconds at most."""
        end = time.time() + 3
        while not self.fast and time.time() < end and time.time() - self.changed < .3: await asyncio.sleep(.05)

    async def read(self, before, least):
        """The time a person needs to read what has just appeared."""
        await self.settle()
        new = sum(map(len, await self.lines() - before))
        await self.rest(min(6, max(least, .5 + new / 20)))

    async def go(self, url):
        try: r = await self.page.goto(url, wait_until="load", timeout=30000)
        except Error as e: raise Stop(f"{url} does not open: {str(e).splitlines()[0]}")
        if r and r.status >= 400: raise Stop(f"{url} answers with the error {r.status}")
        self.landed = {url: self.page.url}

    async def play(self, d, stop_before):
        for n, (s, inside) in enumerate(script.tree(d)):
            if s["name"] == stop_before: return
            start, before = self.now(), await self.lines()
            try:
                if n and self.landed.get(s["source"], s["source"]) != self.page.url: await self.go(s["source"])
                print(f"{start / 1000:7.1f} s  {s['name']}")
                await self.read(before if n else await self.lines(), 1)
                for x in inside:
                    if x["name"] == stop_before: return
                    before = await self.lines()
                    if x["type"] == 2: await self.act(x, s["id"])
                    else:
                        a = self.now()
                        try: await self.until(x["expected"], WAIT)
                        except Stop as e: self.mark(x, s["id"], a, None, 2); raise Stop(f"{x['name']}: {e}")
                        self.mark(x, s["id"], a)
                    print(f"{self.now() / 1000:7.1f} s     {x['name']}")
                    await self.read(before, .7)
                await self.until(s["expected"], ACTION)
            except Stop as e:
                self.mark(s, None, start, None, 2); raise Stop(f"{s['name']} > {e}")
            self.mark(s, None, start)
        await self.rest(1.5)


async def run(d, folder, width, stop_before, frames):
    """Plays the script. Gives the player, and why it stopped, if it did."""
    scale, why = W / width, None
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome", chromium_sandbox=True, args=[f"--force-device-scale-factor={scale}"])
        try:
            page = await b.new_page(viewport={"width": width, "height": width * H // W}, device_scale_factor=scale)
            me = Player(page, scale, folder is None)
            page.on("dialog", lambda x: (me.notes.append(f"a browser message opened, can't be filmed and was refused: {x.message[:80]}"), asyncio.ensure_future(x.dismiss())))
            page.on("popup", lambda x: me.notes.append("a new tab or window opened: it is not filmed"))
            try:
                await me.go(script.tree(d)[0][0]["source"])
                if folder: await me.film(frames)
                await me.play(d, stop_before)
            except Stop as e:
                why = str(e)
                if any(re.search(r"recaptcha|hcaptcha|challenges\.cloudflare", f.url) for f in page.frames): me.notes.append("this page holds a captcha: only the user may answer it")
                try: me.seen = await page.locator("body").aria_snapshot(timeout=3000)
                except Error: me.seen = ""
            me.end = time.time()
        finally: await b.close()
    return me, why


def movie(me, path):
    """The pictures, each at its time, at a constant rate."""
    for m in me.marks: m["end_ms"] = min(m["end_ms"], round((me.end - me.zero) * 1000))
    marks = sorted(me.marks, key=lambda m: m["id"])
    n = int((me.end - me.zero) * FPS) + 1
    if bad := bookmarks.problems(marks, n / FPS * 1000): sys.exit("the bookmarks are not right, no video written:\n  " + "\n  ".join(bad))
    part = path + ".part.mp4"
    ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-", "-vf", f"scale={W}:{H}:out_range=tv:out_color_matrix=bt709,format=yuv420p",
                           "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
                           "-metadata", "comment=" + json.dumps(marks, ensure_ascii=False), part], stdin=subprocess.PIPE)
    i, was, data = 0, None, b""
    for k in range(n):
        while i + 1 < len(me.frames) and me.frames[i + 1][0] <= me.zero + (k + .5) / FPS: i += 1
        if was != i: was, data = i, open(me.frames[i][1], "rb").read()
        ff.stdin.write(data)
    ff.stdin.close()
    if ff.wait(): sys.exit("ffmpeg could not write the video")
    r = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-count_packets", "-show_streams", "-show_format", "-of", "json", part]))
    v = r["streams"][0]
    if (v["width"], v["height"], int(v["nb_read_packets"]), v["avg_frame_rate"]) != (W, H, n, f"{FPS}/1") or json.loads(r["format"]["tags"]["comment"]) != marks:
        sys.exit(f"check failed: the video or its bookmarks are not what was recorded. Don't use {part}")
    os.rename(part, path)
    with open(path[:-4] + ".mouse.json", "w") as o: json.dump(me.trail, o)


def smooth(me):
    """Pictures a second while something moves: the gaps under 0.1 s."""
    g = sorted(y[0] - x[0] for x, y in zip(me.frames, me.frames[1:]) if y[0] - x[0] < .1)
    return round(len(g) / sum(g)) if g else 0


def main(do, d, folder=None, width=1280, stop_before=None):
    """Gives the video, or None after a rehearsal; exits with the reason when a step fails."""
    if stop_before and stop_before not in [s["name"] for s in d["steps"]]: sys.exit(f"no step is named {stop_before}")
    if do == "record":
        os.makedirs(folder, exist_ok=True)
        k = 1 + max([int(m[1]) for f in os.listdir(folder) if (m := re.match(r"take-(\d+)", f))], default=0)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".filming-") as t:  # beside the video: the pictures can be heavy for a memory disk
        me, why = asyncio.run(run(d, folder, width, stop_before, t))
        path = None
        if do == "record" and me.frames:
            path = os.path.join(os.path.abspath(folder), f"take-{k}{'-stopped' if why else ''}.mp4"); movie(me, path)
            print(f"video: {path}\n{(me.end - me.zero):.1f} s, {len(me.marks)} bookmarks, {smooth(me)} pictures a second while something moves (the video keeps {FPS})")
    for n in dict.fromkeys(me.notes): print("warning: " + n)
    if why: sys.exit(f"STOPPED at {why}\non the page then:\n{me.seen[:3000]}")
    if do == "rehearse": print(f"the rehearsal went well{f', up to the step before: {stop_before}' if stop_before else ''}")
    return path


PAGE = """<!doctype html><title>t</title><style>body{margin:0;font:18px sans-serif;height:2400px}button:hover{background:#fc0}#l{height:120px;overflow:auto;width:300px}#far{position:absolute;top:1700px}</style>
<h1>Tasks</h1><ul id=l aria-label="Tasks">%s</ul><button onclick="f.hidden=false">New task</button><form id=f hidden onsubmit="event.preventDefault();f.hidden=true;setTimeout(()=>{o.textContent='Added: '+t.value+' / '+p.value;document.body.style.background='#0a0'},2500)">
<label>Title <input id=t value=old></label><label>Priority <select id=p><option>Low<option>High</select></label><button>Save</button></form><p id=o></p>
<table><tr><td>First</td><td><button onclick="this.textContent='Gone'">Delete</button></td></tr><tr><td>Second</td><td><button>Delete</button></td></tr></table>
<div role=button aria-label=Card onmousedown="d=1" style="width:90px">Card</div><section aria-label=Done onmouseup="if(window.d)this.textContent='Card is done'" style="height:60px">Empty</section>
<button id=far onclick="this.textContent='Reached'">Far away</button>""" % "".join(f"<li>Task {i}</li>" for i in range(20))


def check():
    import contextlib, copy, http.server, io, threading
    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path != "/missing" else 404); self.send_header("Content-Type", "text/html"); self.end_headers()
            self.wfile.write((PAGE if self.path == "/" else "<h1>Another site</h1>").encode())
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page); threading.Thread(target=srv.serve_forever, daemon=True).start()
    steps = []
    def step(type, name, parent=None, source=None, gesture=None, target=None, value=None, expected=None):
        steps.append(dict(id=len(steps) + 1, script_id=1, parent_id=parent, position=len(steps) + 1, type=type, name=name, source=source, gesture=gesture, target=target, value=value, expected=expected))
    home = f"http://127.0.0.1:{srv.server_port}/"
    step(1, "Tasks", source=home, expected='"Added"')
    step(2, "Scroll the list", 1, gesture=3, target='list "Tasks"', expected='"Task 19" is seen')
    step(2, "Open", 1, gesture=1, target='button "New task"', expected='The field "Title"')
    step(2, "Write", 1, gesture=2, target='field "Title"', value="Call é", expected="The title is there")
    step(2, "Choose", 1, gesture=2, target='field "Priority"', value="High", expected="High is chosen")
    step(2, "Save", 1, gesture=5, target=None, value="Tab", expected='"Save"')
    step(2, "Send", 1, gesture=5, target=None, value="Enter", expected='The form closes: no "Priority"')
    step(3, "Saved", 1, expected='"Added: Call é / High"')
    step(2, "Delete one", 1, gesture=1, target='button "Delete" in row "First"', expected='"Gone"')
    step(2, "Move the card", 1, gesture=4, target='button "Card"', value='section "Done"', expected='"Card is done"')
    step(1, "Same page, lower", source=home)
    step(2, "Far", 11, gesture=1, target='button "Far away"', expected='"Reached"')
    step(1, "Elsewhere", source=home.replace("127.0.0.1", "localhost") + "b", expected='"Another site"')
    d = dict(script=dict(id=1, format=1, title="t", goal="g", account=None), steps=steps)
    assert problems(d) == [], problems(d)
    def broken(i, **k): x = copy.deepcopy(d); x["steps"][i].update(k); return x
    for i, k in ((2, dict(target="the big button")), (2, dict(target='knob "A"')), (7, dict(expected="saved")), (9, dict(value="Done")), (0, dict(source="/a/b.png"))): assert problems(broken(i, **k)), (i, k)
    def stops(x, words, **k):
        global ACTION
        ACTION, was = 1, ACTION
        try:
            with contextlib.redirect_stdout(io.StringIO()): main("rehearse", x, **k)
        except SystemExit as e: assert words in str(e), e
        else: raise AssertionError(f"not stopped: {words}")
        finally: ACTION = was
    with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()) as said:
        main("rehearse", d); main("rehearse", broken(3, target='field "Nowhere"'), stop_before="Write")
        stops(broken(2, target='button "Delete"'), "2 on the screen"); stops(broken(2, target='button "Nowhere"'), "not on the page")
        stops(broken(2, expected='"Far away"'), "out of the screen"); stops(broken(0, source=home + "missing"), "404")
        v = main("record", d, t)
        marks = {m["name"]: m for m in json.loads(json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_format", "-of", "json", v]))["format"]["tags"]["comment"])}
        assert sorted(os.listdir(t)) == ["take-1.mouse.json", "take-1.mp4"] and len(marks) == len(steps) and all(m["result"] == 1 for m in marks.values())
        def color(ms, x, y): return tuple(subprocess.check_output(["ffmpeg", "-v", "error", "-ss", f"{ms / 1000:.3f}", "-i", v, "-vf", f"crop=2:2:{x}:{y}", "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])[:3])
        far = lambda a, b: max(abs(x - y) for x, y in zip(a, b))
        # the page turns green when the wait ends; the button turns yellow under the mouse, and its box is where it is in the video
        assert far(color(marks["Saved"]["start_ms"] + 200, 1900, 900), (255, 255, 255)) < 12 and far(color(marks["Saved"]["end_ms"] + 200, 1900, 900), (0, 170, 0)) < 12
        x, y, w, h = marks["Open"]["target_box"]
        assert far(color(marks["Open"]["start_ms"] + 150, x + 8, y + h // 2), (255, 204, 0)) < 20 and far(color(marks["Open"]["start_ms"] - 700, x + 8, y + h // 2), (255, 204, 0)) > 60
        rate = re.search(r"(\d+) pictures a second", said.getvalue())[1]
    srv.shutdown(); print(f"ok ({rate} pictures a second)")


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]: sys.exit(check())
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = a.add_subparsers(dest="do", required=True)
    for n in ("plan", "rehearse", "record"):
        x = s.add_parser(n); x.add_argument("script")
        if n == "rehearse": x.add_argument("--stop-before")
        if n == "record": x.add_argument("folder"); x.add_argument("--width", type=int, default=1280, choices=[960, 1280, 1440, 1600, 1920])
    a = vars(a.parse_args()); do, f = a.pop("do"), a.pop("script")
    try: d = json.load(open(f, encoding="utf-8"))
    except (OSError, ValueError) as e: sys.exit(f"can't read {f}: {e}")
    if bad := problems(d): sys.exit("the script can't be played:\n  " + "\n  ".join(bad))
    if do == "plan": plan(d)
    else: main(do, d, **a)
