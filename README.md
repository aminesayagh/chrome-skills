# chrome-skills

Claude Code skills that use Chrome: prepare and record the screen of a product experience, so that the edit in FilmCraft is short and the recording is documented from the start.

This repository stops when the recording is ready to edit. Editing (cutting pauses, export) is separate work.

## Skills

| Skill | What it does | State |
| -- | -- | -- |
| [chrome-record](skills/chrome-record/SKILL.md) | Plays a video's script in a hidden Chrome, like a person, and films it with its bookmarks | First version, tried on invented pages only |
| [chrome-session](skills/chrome-session/SKILL.md) | Keeps a signed-in account for recordings, or helps create one, filmed or not | First version, tried on an invented site only |

It reads scripts written by `video-script` (repository `media-skills`) and hands over to `filmcraft-bookmarks` (repository `filmcraft-skills`): both must be installed.

## Install

```sh
./install.sh   # links each skill of skills/ into ~/.claude/skills; reports a name already taken there
./check.sh     # runs the self-checks
```

The links point here, so an edit in this repository is live in Claude Code at once. Recordings are not in this repository.
