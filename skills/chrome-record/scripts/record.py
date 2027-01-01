#!/usr/bin/env python3
"""Play the script of a video (made by video-script) in a hidden Chrome, and film it.

  record.py plan     SCRIPT                          what will be done and checked; opens nothing
  record.py rehearse SCRIPT [--stop-before NAME]     plays it fast, without filming
  record.py record   SCRIPT FOLDER --scene N         plays one scene like a person, from where the last take of the scene before ended:
                                                     FOLDER/scene-N-take-K.mp4, 1920x1080, 30 pictures a second, its bookmarks inside
  record.py join     SCRIPT FOLDER                   the last good take of every scene, as one video: FOLDER/take-K.mp4
  record.py record   SCRIPT FOLDER                   the whole script in one take: FOLDER/take-K.mp4
  record.py --check                                  self-check on invented pages

--stop-before  the name of the first step that must not happen in a rehearsal (sends, pays, creates, asks a real AI)
--save-account when the script creates an account: the name to save it under, for the next recordings
--width        the width of the page: smaller makes everything bigger in the video (1280 if not given, or as the scene before)

Beside each video, .mouse.json holds the path of the mouse. FOLDER/.state holds the browser's state after each scene: it can open the
accounts used in the recording, so it is never shared.

The mouse, keyboard and screen of the laptop are never used. Nothing is ever overwritten.
"""
import argparse, asyncio, base64, json, os, random, re, subprocess, sys, tempfile, time
SKILLS = os.path.join(os.path.expanduser("~"), ".claude/skills")
sys.path[:0] = [f"{SKILLS}/video-script/scripts", f"{SKILLS}/filmcraft-bookmarks/scripts", os.path.join(os.path.dirname(os.path.realpath(__file__)), "../../chrome-session/scripts")]
try:
    import bookmarks, script, session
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


ASKED = {"{password}": "password", "{code}": "code"}  # values the user gives while it plays: never in a script, a message or the picture


class Stop(Exception):
    pass


async def ask(what, step):
    """A small window of the system, for the user only."""
    subprocess.run(["notify-send", "Recording", f"The {what} is needed: {step}"], check=False)
    p = await asyncio.create_subprocess_exec("zenity", "--entry", "--title=Recording", f"--text=Type the {what} for: {step}", *(["--hide-text"] if what == "password" else []),
                                             "--timeout=300", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    said = (await p.communicate())[0].decode().strip()
    if p.returncode or not said: raise Stop(f"the {what} was not given")
    return said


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
        self.marks, self.trail, self.frames, self.notes, self.secrets, self.state = [], [], [], [], [], None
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
        mouse, keys, text = self.page.mouse, self.page.keyboard, s["value"]
        try:
            if g == 2 and text in ASKED:
                await self.find(where); what = ASKED[text]; print(f"waiting for the user: the {what}", flush=True)
                text = await ask(what, s["name"]); self.secrets.append(text)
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
                elif s["value"] not in ASKED and await one.evaluate("e => e.tagName") == "SELECT":
                    await one.focus(); await one.select_option(label=s["value"], timeout=ACTION * 1000)  # Chrome draws the open list outside the page: it can't be filmed
                else:
                    await one.click(delay=80, timeout=ACTION * 1000)
                    if await one.evaluate("e => e.value ?? e.textContent"): await keys.press("Control+A")
                    if s["value"] in ASKED:  # blurred with its neighbours: a code often has one box for each letter
                        await one.evaluate("""e => { let p = e; while (p.parentElement && p.parentElement !== document.body && p.parentElement.querySelectorAll('input').length > p.querySelectorAll('input').length + (p === e)
                            && ![...p.parentElement.querySelectorAll('input')].some(i => i.maxLength !== 1)) p = p.parentElement; p.style.setProperty('filter', 'blur(9px)', 'important'); }""")
                    rhythm = random.Random(s["name"])  # uneven, but the same at each take
                    for c in text:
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

    async def play(self, scenes, stop_before, last):
        for n, (s, inside) in enumerate(scenes):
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
        await self.rest(1.5 if last else .5)


async def run(scenes, last, filming, width, stop_before, frames, state):
    """Plays the scenes. Gives the player, and why it stopped, if it did."""
    scale, why = W / width, None
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome", chromium_sandbox=True, args=[f"--force-device-scale-factor={scale}"])
        try:
            context = await b.new_context(viewport={"width": width, "height": width * H // W}, device_scale_factor=scale, storage_state=state and state["browser"])
            if state:  # what the site kept for the tab, which Chrome's own state leaves out
                # ponytail: given back whenever the tab holds nothing, so a site that empties it finds it again on its next page
                await context.add_init_script("(([origin, kept]) => { if (location.origin === origin && !sessionStorage.length) for (const k in kept) sessionStorage.setItem(k, kept[k]) })(%s)" % json.dumps(state["tab"]))
            page = await context.new_page()
            me = Player(page, scale, not filming)
            if state and state["hand"]: me.hand = tuple(state["hand"])
            page.on("dialog", lambda x: (me.notes.append(f"a browser message opened, can't be filmed and was refused: {x.message[:80]}"), asyncio.ensure_future(x.dismiss())))
            page.on("popup", lambda x: me.notes.append("a new tab or window opened: it is not filmed"))
            try:
                await me.go(scenes[0][0]["source"])
                if filming: await me.film(frames)
                await me.play(scenes, stop_before, last)
            except Stop as e:
                why = str(e)
                if any(re.search(r"recaptcha|hcaptcha|challenges\.cloudflare", f.url) for f in page.frames): me.notes.append("this page holds a captcha: only the user may answer it")
                try: me.seen = await page.locator("body").aria_snapshot(timeout=3000)
                except Error: me.seen = ""
                for x in me.secrets: me.seen, why = me.seen.replace(x, "***"), why.replace(x, "***")
            me.end = time.time()
            try:
                now, warning = await session.state_of(context)
                if warning: me.notes.append(warning)
                me.state = {"browser": now, "tab": await page.evaluate("[location.origin, {...sessionStorage}]"), "hand": me.hand, "width": width}
            except Error as e: why = why or f"the browser's state can't be read: {str(e).splitlines()[0]}"; me.seen = ""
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
    seal(part, path, n, marks, me.trail)


def seal(part, path, n, marks, trail):
    """Gives the video its name, only if it holds what it must."""
    r = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-count_packets", "-show_streams", "-show_format", "-of", "json", part]))
    v = r["streams"][0]
    if (v["width"], v["height"], int(v["nb_read_packets"]), v["avg_frame_rate"]) != (W, H, n, f"{FPS}/1") or json.loads(r["format"]["tags"]["comment"]) != marks:
        sys.exit(f"check failed: the video or its bookmarks are not what was recorded. Don't use {part}")
    os.rename(part, path)
    with open(path[:-4] + ".mouse.json", "w") as o: json.dump(trail, o)


def smooth(me):
    """Pictures a second while something moves: the gaps under 0.1 s."""
    g = sorted(y[0] - x[0] for x, y in zip(me.frames, me.frames[1:]) if y[0] - x[0] < .1)
    return f"{round(len(g) / sum(g))} pictures a second while something moves (the video keeps {FPS})" if len(g) >= 30 else "too little movement to measure the smoothness"


def takes(folder, base):
    """{number: good or not} of the takes already there"""
    return {int(m[1]): not m[2] for f in os.listdir(folder) if (m := re.fullmatch(rf"{base}take-(\d+)(-stopped)?\.mp4", f))}


def last_take(folder, n):
    """(number, video, state) of the last good take of a scene, or None"""
    k = max([k for k, good in takes(folder, f"scene-{n}-").items() if good], default=None)
    if k is None: return None
    name = f"scene-{n}-take-{k}"
    try: return k, os.path.join(folder, name + ".mp4"), json.load(open(os.path.join(folder, ".state", name + ".json")))
    except OSError: sys.exit(f"the browser's state after {name} is missing in {folder}/.state: record this scene again")


def main(do, d, folder=None, width=None, stop_before=None, scene=None, save_account=None):
    """Gives the video, or None after a rehearsal; exits with the reason when a step fails."""
    if stop_before and stop_before not in [s["name"] for s in d["steps"]]: sys.exit(f"no step is named {stop_before}")
    scenes, filming, before, base = script.tree(d), do == "record", None, ""
    many = len(scenes)
    if filming:
        folder = os.path.abspath(folder); os.makedirs(folder, exist_ok=True)
        if scene:
            if not 1 <= scene <= many: sys.exit(f"the script has {many} scenes")
            if scene > 1 and not (before := last_take(folder, scene - 1)): sys.exit(f"scene {scene - 1} has no good take yet: this one starts where it ends")
            scenes, base = scenes[scene - 1:scene], f"scene-{scene}-"
        path = os.path.join(folder, f"{base}take-{1 + max(takes(folder, base), default=0)}.mp4")
    state, account = before and before[2], d["script"]["account"]
    if save_account and session.exists(save_account): sys.exit(f"{save_account} is already saved: choose another name")
    if account and not session.exists(account): session.load(account)  # says what to do
    if account and not state: state = {"browser": session.load(account), "tab": ["", {}], "hand": None, "width": None}
    with tempfile.TemporaryDirectory(dir=folder, prefix=".filming-") as t:  # beside the video: the pictures can be heavy for a memory disk
        me, why = asyncio.run(run(scenes, scene in (None, many), filming, width or (state and state["width"]) or 1280, stop_before, t, state))
        if account and me.state: session.refresh(account, me.state["browser"])
        if filming and me.frames:
            if why: path = path[:-4] + "-stopped.mp4"
            elif scene:  # before the video, so that a video always has its state
                hidden = os.path.join(folder, ".state"); os.makedirs(hidden, mode=0o700, exist_ok=True)
                with open(os.open(os.path.join(hidden, os.path.basename(path)[:-4] + ".json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as o:
                    json.dump({**me.state, "after": before and before[0], "played": played(*scenes[0])}, o)
            movie(me, path)
            print(f"video: {path}\n{(me.end - me.zero):.1f} s, {len(me.marks)} bookmarks, {smooth(me)}")
    for n in dict.fromkeys(me.notes): print("warning: " + n)
    if why: sys.exit(f"STOPPED at {why}\non the page then:\n{me.seen[:3000]}")
    if save_account: session.save(save_account, me.state["browser"]); print(f"account saved as {save_account}")
    if do == "rehearse": print(f"the rehearsal went well{f', up to the step before: {stop_before}' if stop_before else ''}")
    elif scene and scene < many and last_take(folder, scene + 1): print(f"warning: scene {scene + 1} was recorded after an older take of this one: look at the joined video, or record it again")
    return path if filming else None


def played(s, inside):
    """What a take shows: compared with the script when the scenes are joined."""
    return [{k: v for k, v in x.items() if k != "position"} for x in (s, *inside)]


def join(d, folder):
    folder, parts, bad = os.path.abspath(folder), [], []
    if not os.path.isdir(folder): sys.exit(f"no such folder: {folder}")
    for n, (s, inside) in enumerate(script.tree(d), 1):
        t = last_take(folder, n)
        if not t: bad.append(f"scene {n} ({s['name']}) has no good take")
        elif t[2]["played"] != played(s, inside): bad.append(f"scene {n} ({s['name']}) changed in the script after its last take")
        elif parts and t[2]["after"] != parts[-1][0]: print(f"warning: scene {n} was recorded after take {t[2]['after']} of scene {n - 1}, and take {parts[-1][0]} is used: check that they fit")
        parts.append(t or (None,))
    if bad: sys.exit("not joined:\n  " + "\n  ".join(bad))
    marks, trail, at = [], [], 0
    for _, v, _ in parts:
        r = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-count_packets", "-show_streams", "-show_format", "-of", "json", v]))
        ms = at * 1000 / FPS
        marks += [{**m, "start_ms": round(m["start_ms"] + ms), "end_ms": round(m["end_ms"] + ms)} for m in json.loads(r["format"]["tags"]["comment"])]
        with open(v[:-4] + ".mouse.json") as o: trail += [[round(t + ms), x, y] for t, x, y in json.load(o)]
        at += int(r["streams"][0]["nb_read_packets"])
    if wrong := bookmarks.problems(marks, at / FPS * 1000): sys.exit("the bookmarks are not right, nothing joined:\n  " + "\n  ".join(wrong))
    path = os.path.join(folder, f"take-{1 + max(takes(folder, ''), default=0)}.mp4")
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as l:
        l.write("".join("file '%s'\n" % v.replace("'", "'\\''") for _, v, _ in parts)); l.flush()
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", l.name, "-map", "0:v", "-c", "copy", "-metadata", "comment=" + json.dumps(marks, ensure_ascii=False), path + ".part.mp4"], check=True)
    seal(path + ".part.mp4", path, at, marks, trail)
    print(f"video: {path}\n{at / FPS:.1f} s, {len(parts)} scenes, {len(marks)} bookmarks")
    return path


PAGE = """<!doctype html><title>t</title><style>body{margin:0;font:18px sans-serif;height:2400px}button:hover{background:#fc0}#l{height:120px;overflow:auto;width:300px}#far{position:absolute;top:1700px}</style>
<h1>Tasks</h1><ul id=l aria-label="Tasks">%s</ul><button onclick="f.hidden=false">New task</button><form id=f hidden onsubmit="event.preventDefault();f.hidden=true;setTimeout(()=>{o.textContent='Added: '+t.value+' / '+p.value;document.body.style.background='#0a0'},2500)">
<label>Title <input id=t value=old></label><label>Priority <select id=p><option>Low<option>High</select></label><button>Save</button></form><p id=o></p>
<table><tr><td>First</td><td><button onclick="this.textContent='Gone'">Delete</button></td></tr><tr><td>Second</td><td><button>Delete</button></td></tr></table>
<div role=button aria-label=Card onmousedown="d=1" style="width:90px">Card</div><section aria-label=Done onmouseup="if(window.d)this.textContent='Card is done'" style="height:60px">Empty</section>
<button id=far onclick="this.textContent='Reached'">Far away</button>""" % "".join(f"<li>Task {i}</li>" for i in range(20))


STORE = """<!doctype html><body style="background:%s;font:30px sans-serif"><p id=o></p><button onclick="document.cookie='a=cookie';localStorage.b='local';sessionStorage.c='tab';o.textContent='Kept'">Keep</button>
<script>if (location.search) o.textContent = [document.cookie, localStorage.b, sessionStorage.c].join(' ')</script>"""


SIGNUP = """<!doctype html><body style="background:#fff;font:30px sans-serif"><label>Password <input type=password></label><br><label>Code <input id=c style="font-size:30px"></label>
<button onclick="document.cookie='who=me';location='/home'">Create</button>"""


def serve():
    import http.server, threading
    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path != "/missing" else 404); self.send_header("Content-Type", "text/html"); self.end_headers()
            self.wfile.write((PAGE if self.path == "/" else SIGNUP if self.path == "/signup" else ("<h1>Hello me</h1>" if "who=me" in self.headers.get("Cookie", "") else "<h1>Sign in</h1>") if self.path == "/home" else STORE % ("#0a0" if "?" in self.path else "#fff") if self.path.startswith("/store") else "<h1>Another site</h1>").encode())
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page); threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_port}/"


def steps_maker():
    steps = []
    def step(type, name, parent=None, source=None, gesture=None, target=None, value=None, expected=None):
        steps.append(dict(id=len(steps) + 1, script_id=1, parent_id=parent, position=len(steps) + 1, type=type, name=name, source=source, gesture=gesture, target=target, value=value, expected=expected))
    return steps, step


def color(v, ms, x, y):
    return tuple(subprocess.check_output(["ffmpeg", "-v", "error", "-ss", f"{ms / 1000:.3f}", "-i", v, "-vf", f"crop=2:2:{x}:{y}", "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])[:3])


def far(a, b): return max(abs(x - y) for x, y in zip(a, b))


def inside_of(v):
    return {m["name"]: m for m in json.loads(json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_format", "-of", "json", v]))["format"]["tags"]["comment"])}


def check_scenes():
    import contextlib, copy, io
    (steps, step), home = steps_maker(), serve()
    step(1, "Keep it", source=home + "store"); step(2, "Keep", 1, gesture=1, target='button "Keep"', expected='"Kept"')
    step(1, "Find it again", source=home + "store?2", expected='"a=cookie local tab"')
    d = dict(script=dict(id=1, format=1, title="t", goal="g", account=None), steps=steps)
    def refused(words, f, *a, **k):
        try: f(*a, **k)
        except SystemExit as e: assert words in str(e), e
        else: raise AssertionError(f"not refused: {words}")
    with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()) as said:
        t += "/it's here"
        refused("scene 1 has no good take", main, "record", d, t, scene=2)
        one = main("record", d, t, scene=1, width=960); refused("has no good take", join, d, t)
        two = main("record", d, t, scene=2); assert "warning" not in said.getvalue(), said.getvalue()
        assert [os.path.basename(x) for x in (one, two)] == ["scene-1-take-1.mp4", "scene-2-take-1.mp4"] and last_take(t, 2)[2]["width"] == 960
        assert os.stat(t + "/.state").st_mode & 0o77 == 0 and os.stat(t + "/.state/scene-1-take-1.json").st_mode & 0o77 == 0
        v = join(d, t); m = inside_of(v); first = inside_of(one); limit = m["Find it again"]["start_ms"]
        assert os.path.basename(v) == "take-1.mp4" and m["Keep"] == first["Keep"] and len(m) == 3 and limit > m["Keep it"]["end_ms"]
        assert far(color(v, limit - 250, 1900, 900), (255, 255, 255)) < 12 and far(color(v, limit + 250, 1900, 900), (0, 170, 0)) < 12, "the scenes are not joined where the bookmarks say"
        x = copy.deepcopy(d); x["steps"][1]["expected"] = "Kept"; refused("changed in the script", join, x, t)
        main("record", d, t, scene=1); join(d, t); assert said.getvalue().count("warning") == 2 and os.path.exists(t + "/take-2.mp4")
    return "scenes ok"


def check_account():
    """An account created with a password and a code, saved, then used by another script."""
    import contextlib, io
    global ask
    (steps, step), home = steps_maker(), serve()
    step(1, "Sign up", source=home + "signup"); step(2, "Give the password", 1, gesture=2, target='field "Password"', value="{password}", expected="It is hidden")
    step(2, "Give the code", 1, gesture=2, target='field "Code"', value="{code}", expected="It is blurred"); step(2, "Create it", 1, gesture=1, target='button "Create"', expected='"Hello me"')
    d = dict(script=dict(id=1, format=1, title="t", goal="g", account=None), steps=steps); assert problems(d) == [], problems(d)
    asked = []
    async def ask(what, step): asked.append(what); return {"password": "pa55", "code": "WWWW"}[what]
    with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()) as said:
        session.ROOT = t + "/sessions"
        v = main("record", d, t, save_account="me"); m = inside_of(v)
        x, y, w, h = m["Give the code"]["target_box"]
        box = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", f"{m['Give the code']['end_ms'] / 1000 + .3:.3f}", "-i", v, "-vf", f"crop={w - 40}:{h - 16}:{x + 20}:{y + 8}", "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"])
        assert asked == ["password", "code"] and min(box) > 90, ("the code can be read in the video", min(box))
        again, step2 = steps_maker(); step2(1, "Back", source=home + "home", expected='"Hello me"')
        main("rehearse", dict(script=dict(d["script"], account="me"), steps=again))
        try: main("rehearse", dict(script=dict(d["script"], account="other"), steps=again))
        except SystemExit as e: assert "no account is saved" in str(e), e
        else: raise AssertionError("an unknown account was accepted")
        steps[3]["target"] = 'button "Nowhere"'
        global ACTION; ACTION = 1
        try: main("rehearse", d)
        except SystemExit as e: assert "WWWW" not in str(e) and "pa55" not in str(e) and "***" in str(e), e
        else: raise AssertionError("not stopped")
        assert "WWWW" not in said.getvalue() and "pa55" not in said.getvalue()
    return "account ok"


def check_take():
    import contextlib, copy, io
    (steps, step), home = steps_maker(), serve()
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
        marks = inside_of(v)
        assert sorted(os.listdir(t)) == ["take-1.mouse.json", "take-1.mp4"] and len(marks) == len(steps) and all(m["result"] == 1 for m in marks.values())
        # the page turns green when the wait ends; the button turns yellow under the mouse, and its box is where it is in the video
        assert far(color(v, marks["Saved"]["start_ms"] + 200, 1900, 900), (255, 255, 255)) < 12 and far(color(v, marks["Saved"]["end_ms"] + 200, 1900, 900), (0, 170, 0)) < 12
        x, y, w, h = marks["Open"]["target_box"]
        assert far(color(v, marks["Open"]["start_ms"] + 150, x + 8, y + h // 2), (255, 204, 0)) < 20 and far(color(v, marks["Open"]["start_ms"] - 700, x + 8, y + h // 2), (255, 204, 0)) > 60
        rate = re.search(r"(\d+) pictures a second", said.getvalue())[1]
    return f"take ok ({rate} pictures a second)"


def check():
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(3) as p: print(", ".join(f.result() for f in [p.submit(check_take), p.submit(check_scenes), p.submit(check_account)]))


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]: sys.exit(check())
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = a.add_subparsers(dest="do", required=True)
    for n in ("plan", "rehearse", "record", "join"):
        x = s.add_parser(n); x.add_argument("script")
        if n in ("rehearse", "record"): x.add_argument("--save-account")
        if n == "rehearse": x.add_argument("--stop-before")
        if n in ("record", "join"): x.add_argument("folder")
        if n == "record": x.add_argument("--scene", type=int); x.add_argument("--width", type=int, choices=[960, 1280, 1440, 1600, 1920])
    a = vars(a.parse_args()); do, f = a.pop("do"), a.pop("script")
    try: d = json.load(open(f, encoding="utf-8"))
    except (OSError, ValueError) as e: sys.exit(f"can't read {f}: {e}")
    if bad := problems(d): sys.exit("the script can't be played:\n  " + "\n  ".join(bad))
    if do == "plan": plan(d)
    elif do == "join": join(d, a["folder"])
    else: main(do, d, **a)
