---
title: An addon
zh: 插件
tier: 1
kind: chapter
order: 20
summary: Something the player uses in the game by themselves (a window, a bar, a slash command): new_addon, load, try, errors.
---
# An addon (插件)

When the idea is something the player uses in the game by themselves (a window, a bar, a slash command, a change to
how something looks) and no agent has to be there while it runs. The player asked whether it can be done (能不能做)?
Answer that first, with the evidence: `guide {"topic": "can-the-game"}`; build it when they want it built.

## An addon, or an extension in the game?

| | Addon | Extension in the game |
|---|---|---|
| For | the player | an agent: tools to call, things to hear |
| Needs | the game | WuxianKit in the game |
| Made with | `new_addon` | `new_extension` with `"where": "game"` |
| Its files | in the game's AddOns | in the extension's folder; the workshop installs its addon |
| Reaches the agent | if you want: a WoWBridge handle (below) | its capabilities are `wk_<id>_<name>` tools |

## The loop

1. `new_addon {"name": "MyAddon", "title": "...", "template": "basic"}` (`"window"` adds a draggable window). It
   writes the `.toc`, the Lua and an `AGENTS.md` in the game's AddOns: read that file and follow it.
2. Edit the files. Look every API up before you use it (`api_search`).
3. `load {"target": "MyAddon"}`: it checks the files, then runs them in the running game (a frame name it makes
   again, `CreateFrame("Frame", "MyFrame")`, then holds the new frame: a file's `note` says so). Fix every error in its
   `check`; a syntax error sends nothing.
4. `try {"slash": "/myaddon"}` or `try {"code": "...", "frame": "MyAddonFrame"}`: read `ok`, `errors`, `prints`,
   `blocked`. `snap` and `inspect` show how it looks and where it sits.
5. Change and repeat 3–4. `watch {"action": "start", "target": "MyAddon"}` loads at every save.
6. The game lists a new addon, and reads new files and a changed `.toc`, only when it starts. Until the player has
   restarted it once, the addon is there only as long as the hot load lasts: a UI reload drops it. Say so when a
   restart is due. Only the player reloads (`reload` shows them a button).
7. After the restart: `errors {"addon": "MyAddon"}` (kept from session to session) and `logs` (this session).

## Reaching the agent without WuxianKit

An addon hands the agent data and takes its calls through a WoWBridge handle, bound as the template binds it (with a
stand-in for players without 无限工坊, so the addon works for everyone):

- `WB:Emit(topic, data)`: an event the agent reads with `events`. Use it in place of `print` when you debug.
  From 0.10.3 `ok, why = WB:Emit(topic, data[, opts])`: `sent`, `queued` (waiting for the link, or kept),
  `muted` (the app said nobody listens to the topic: the newest waits for the next session, not dropped) or `cut`
  (data over 8000 bytes, `{"cut": true, "bytes": n}` went) with `ok` true; `rate` (over 10 a second) or `full` (the
  link's queue) with `ok` false: dropped and counted. `{keep = true}` as opts: what would be dropped waits in WoWBridge
  instead (50 an addon, the oldest then dropped) and goes in order: `true, "queued"`; do not change a kept table after
  the Emit. An older WoWBridge returns a boolean alone, the stand-in `false, "unavailable"`.
- `WB:Listening(topic)` (0.10.3): whether an app reads events now and has not muted the topic; when false, skip work
  done only to emit. Check `WB.Listening` first (an older WoWBridge has none); the stand-in says false.
- `WoWBridge.Language()` (`"zhCN"` or `"enUS"`, the language WoWBridge speaks) and `WoWBridge.Size(data)` (the bytes
  of the data as an event writes it, before the cut at 8000) (0.10.3): on the module, not the handle; check
  `WoWBridge and WoWBridge.Size` first.
- `WB:Expose(name, fn, doc)`: a function the agent calls with `call {"addon": "MyAddon", "name": "...", "args": {}}`.
- `WB:Request`: a question to the agent: an event with a `request` id, answered with `respond`.
- `WB:OnProgress(name, fn)` (0.10.0): when the answer of an exposed `name` does not fit in one piece (some 4 KB),
  `fn(info)` as it starts to go up and as each segment is in: `info = {id, sent, size, seconds}`, bytes of the whole
  answer; `sent` only grows, `sent == size`: all of it is in. Check `WB.OnProgress` first: the stand-in has none.
- `WB:Overview(rows)` (0.10.0): the addon's own lines on WoWBridge's panel (`/wb`, 概览, under 正在使用), for the
  player: what of it is running now. Push all of them again whenever they change; `nil` or `{}` takes them away.
  At most 6 rows `{text = "1–60 bytes", note = "at most 30 bytes, small, at the line's end", tone = "ok" | "warn" |
  "bad", click = function() end}`; only `text` is needed. Plain text: colour codes and links show as typed. A wrong
  shape is an error at the call. Check `WB.Overview` first: the stand-in and an older WoWBridge have none.

`addon_api {"addon": "MyAddon"}` lists what an addon offers. The `.toc` says `## OptionalDeps: WoWBridge`.

## An addon that exists

- Changing one you did not make in this session: tell the player, then `checkpoint {"addon": "..."}`. `history` and
  `restore` go back.
- Bringing one over from another version of the game: `check {"target": "..."}` says what this client lacks;
  `api_manual {"topic": "toc"}` for the `.toc`.
- Only reading what one knows, for an agent: `guide {"topic": "other-addon"}`.

## This client

Facts agents get wrong from what they remember of other clients. When in doubt, `ui_get` the frame or mixin.

- A `StaticPopup` dialog's input box: `dialog:GetEditBox()` (the template's key is `EditBox`), its text
  `dialog:GetEditBoxText()`. `dialog.editBox` of other clients is not set here. In `StaticPopupDialogs` callbacks
  (`OnShow`, `OnAccept`) `self` is the dialog. `ui_get {"name": "GameDialogMixin"}` lists its methods.

## The verdict

As after a probe, and: it loads without errors, the `try` that shows it working, and what still waits for a restart.
