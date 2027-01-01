---
name: chrome-session
description: Keep a signed-in account on this laptop so that chrome-record can film an experience with it — the user signs in once in a normal Chrome window, or a new account is created, with its creation filmed or not. Use when a recording needs an account, when the user asks to connect, save, list or forget an account for recordings, or to create an account for a demo. Not for recording (chrome-record), and not for browsing with the user's everyday Chrome.
---

# Accounts for recordings

An account is saved under a short name, such as `demo`. A script gives that name in `account`, and `chrome-record` starts already signed in. The everyday Chrome of the user is never read.

## The user has an account

1. Agree on the account: its name, picture and email will be seen in the video.
2. `python3 scripts/session.py open NAME URL`, in the background. A normal Chrome window opens, in a profile of its own. **Tell the user first:** it is the only moment something appears on their screen. They sign in, then close the window; that saves the session.
3. Put NAME in the script's `account`, and rehearse: only the rehearsal proves that the site accepts the session.

## The account must be created

Ask first: **filmed or not?** Creating it is real: an account, often an email. Get their yes with the site and the address used.

- **Not filmed, by the user:** the same `open`, and they create it in the window. The simplest, and the only way when there is a captcha.
- **Not filmed, by Claude:** a script of the sign-up, then `record.py rehearse SCRIPT --save-account NAME`.
- **Filmed:** the sign-up is a scene of the video's script. `record.py record SCRIPT FOLDER --scene N --save-account NAME`. The next scenes go on from it by themselves; NAME is for later videos.

In a script, a password is written `{password}` and a code received by email `{code}`. While it plays, a small window asks the user for it. It is typed blurred, and is never written in the script, the bookmarks or the messages. Tell the user to stay near before such a scene.

## Rules

- Never ask for a password or a code in the chat, never read one from a mailbox, never choose one for the user.
- Never open, print or copy the files of `~/.local/share/chrome-session`: whoever has them is signed in.
- A captcha, or a site that refuses automated visits, is not worked around: say it.
- If a recording finds itself signed out, the session has ended: run `open` again with the same name.
- `session.py list` shows the accounts saved. `forget NAME` deletes one from this laptop, only when the user asks; the account stays on its site.

## Limits

- A site that links a session to the exact browser or device may refuse it; passkeys are not carried over.
- A change made by the site to an account during a recording (a cart, an order) stays on the site.

`python3 scripts/session.py --check` tests it on an invented site, without a window.
