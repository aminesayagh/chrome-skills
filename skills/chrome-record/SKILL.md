---
name: chrome-record
description: Play the script of a video in a hidden Chrome and film it, like a person using the product — hover, click, uneven typing, smooth scrolling, time to read — without taking the user's mouse, keyboard or screen. Gives a 1920x1080 video with its bookmarks inside, ready for FilmCraft. A saved script is replayed or changed without Claude reading the screens again. Use when the user asks to record, film or replay a product experience, demo or tour on a web page, or to change a step of one already recorded. Not for writing the script (video-script), editing the video (the filmcraft skills), native apps, or signing in to an account.
---

# Record an experience in Chrome

Video sources: web (click, type, scroll, drag, key)

`scripts/record.py` is the player, the same for every video. What changes is the script, a JSON file from `video-script`. So a correction is one line changed in the script and a replay, never a new program and never a visit of the screens by Claude.

## Steps

1. **Script.** If there is none, use `video-script` first. `python3 scripts/record.py plan SCRIPT` checks it and prints it, with what the player will really check.
2. **Agree before anything is played.** Show the user: the scenes from the first click to the end, what is on the screen at the start, the personal details that will be seen, and each step that sends, pays, creates, deletes or asks a real AI. Wait for their yes.
3. **Rehearse:** `record.py rehearse SCRIPT --stop-before "NAME"`, with the first of those real steps. Free, fast, nothing filmed. When it stops, it says which step, why, and what is on the page: correct that step only, from this text. Look at a picture only if the text is not enough.
4. **Record one scene:** `record.py record SCRIPT FOLDER --scene 1`. The user keeps working. Look at one picture of it (`ffmpeg -ss`, at the time of a bookmark), then give the user the video's full path, its length and the smoothness printed; under 30 pictures a second, say so.
5. **Wait for their yes**, then record the next scene. If they correct something: change the script, record the same scene again. Never record scene N+1 before scene N is confirmed: it starts from the browser's state at the end of the last good take of N.
6. **Join** when all are confirmed: `record.py join SCRIPT FOLDER`. It takes the last good take of each scene, and refuses a scene that is missing or whose script has changed since.
7. **Hand over:** `filmcraft-bookmarks` `new FOLDER/take-N.mp4 WORKING_FOLDER`. Editing starts there. The cursor is added by `filmcraft-cursor`: the recording has none.

## What the player understands in a script

- **`target`**: `button "Save"`, or `button "Delete" in row "Invoice 12"` when several look alike. The words are those on the screen, or the name of an icon. Kinds: button, link, field, checkbox, radio, switch, tab, option, menu item, image, heading, list, table, section, dialog, row, item, text.
- **`expected`**: only the words between quotes are checked: they must be seen on the screen. `no "Saving"` means they must be gone. The rest of the sentence is for people. A wait needs such words.
- **type** replaces what the field holds; on a dropdown it chooses the option with that text. **key** takes names like `Enter` or `Control+K`. **drag** needs in `value` the place to drop, written like a target.
- **scroll** brings the target to the middle of the screen; if it is already there, goes to the end of what it holds. Without a target, to the end of the page.
- A scene opens its `source`, except when the page is already there.
- A target out of the screen is scrolled to before the click: no step is needed for that.
- When an answer changes at each take (an AI), wait for words that are always there, not for the answer.

## Rules

- **Small text is the usual fault.** `--width 960` shows a smaller page, everything bigger. Choose with the user; a page under 1000 may show its tablet layout.
- **Every take does its real steps again:** a second sign-up, a second email, a second paid answer. The browser's state goes back to the start of the scene; what the site saved on its side does not. Say it before a retake, with what must be deleted first.
- **A scene starts on its page, freshly opened:** an open form or a scroll position is not kept from the scene before. If a scene needs one, join the two scenes in the script.
- **`FOLDER/.state` can open the accounts used in the recording.** Never share or commit it. Once the video is finished, propose to delete it.
- **A captcha is for the user.** Stop and tell them. Never work around it, nor around a site that refuses automated visits.
- **Passwords and codes never go in a script.** An experience that needs an account uses `chrome-session`: the script's `account` is the name of a saved one. A sign-up to film writes `{password}` and `{code}`: the user is asked while it plays.
- Recordings and scripts stay out of this repository: they hold personal details.

## Limits

- Only the page is filmed: no address bar, no sound, no browser message, no open dropdown list of the system, no second tab.
- A step that failed stops the take, kept as `take-N-stopped.mp4` with its bookmarks. It is never joined.
- Without `--scene`, `record` plays the whole script in one take, each time from the beginning. Only when the user asks, or when the scenes can't be separated.
- The time left for reading is cut by `filmcraft-cut-pauses`, which only protects actions: check its plan with the user.

`python3 scripts/record.py --check` tests everything on invented pages, in under a minute.
