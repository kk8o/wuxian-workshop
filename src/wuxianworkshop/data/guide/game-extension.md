---
title: An extension in the game
zh: 游戏内扩展
tier: 1
kind: chapter
order: 30
summary: Tools and events for an agent from inside the game, with no process on this computer: new_extension with where game, extension_load, the wk_ tools it gives.
---
# An extension in the game (游戏内扩展)

When an agent needs something from inside the game that no tool gives yet: a question to answer (what is in this
window, what does that addon know), something to hear as it happens, a hint to show the player. It is a WuxianKit
extension in a small addon. There is no process on this computer, so nothing to approve for one you make yourself.

Call `wk_docs` first: it lists what WuxianKit and the extensions there already give. Often the tool exists.

## What it can have

| Kind | For | The agent gets |
|---|---|---|
| Read (`ext:See`) | answering a question, changing nothing | a tool `wk_<id>_<name>` |
| Store (`ext:Keep`) | keeping data of its own | a tool |
| Guide (`ext:Point`) | showing the player something, changing nothing else | a tool |
| Send (`ext:Say`), Change (`ext:Do`) | a message, a change to the game | a tool that answers a proposal the player confirms |
| Event (`ext:Event`, `self:Emit`) | saying that something happened | `events`; an app or a reaction hears `bus:<id>.<event>`; a local extension `@ext.on("bus:<id>.<event>")` |

There are also sources, facets and settings on the `/wk` window. The contract is WuxianKit's, not this guide's:
`wk_docs {"skill": "kit-extension"}` gives the steps and names `ARCHITECTURE.md` for the rest. Read it before you
add anything the template does not show.

## Tell; do not wait to be asked

When state in the game changes (a route's phase, a target reached), emit an event: `ext:Event` declares it,
`self:Emit` sends it, with only the fields that changed. Whoever needs it hears it: an agent with `events`, a local
extension with `@ext.on`. Do not make a Read capability for others to ask in a loop: each call into the game takes one
of its 16,384 mailbox slots, freed only when the game restarts; asked every 0.3 seconds, they are gone in 80 minutes
to three hours, and then every call fails with `mailbox_full`. A Read capability is for the state once, at a start.

Write each argument's spec as precisely as it is: `args = { cmd = "go|pause|stop" }`, never `cmd = "string"` for a
command. A call with another value is then refused with the reason, instead of doing nothing.

## The loop

1. `new_extension {"id": "loot_peek", "title": "掉落一瞥", "where": "game"}`. It writes an extension that works: a
   manifest, and `addons/LootPeek/` with a `.toc`, the Lua (one Read capability, one event) and an `AGENT.md`. The
   answer says where; read that `AGENT.md`. `addon` gives the addon's folder another name.
2. Edit `addons/<Addon>/<Addon>.lua` in the extension's folder, never the copy in the game's AddOns: the next load
   replaces the copy. Look every API up first (`api_search`; Blizzard's UI: `ui_search`). Facts of this client that
   agents miss: `guide {"topic": "addon"}`, This client.
3. `extension_load {"id": "loot_peek"}`. It checks the Lua (`check_failed`: a syntax error, with file and line;
   nothing was installed), installs the addon into the game's AddOns and runs its files in the running game
   (`loaded`: per addon `ok`, `error`, `check`). Read `row.game.state` and `row.player`, and `changed` (what this
   load changed: files, capabilities). A new file works at once too; a UI reload drops it until the player restarts
   the game (`row.player` `restart_game`): that is the game's rule for new files and `.toc` changes.
4. Use it: the tools are listed again after a load. `wk_loot_peek_where`, and
   `events {"topic": "loot_peek.*", "since": -1, "wait": 30}` while the player does the thing.
5. When something fails: `logs {"kinds": "OUT,ERR"}` (its prints and Lua errors in this session; an extension in the
   game has no output of its own in `extension_logs`), `errors {"addon": "LootPeek"}` (kept across sessions), `snap`
   (the screen). A local half, if any: `extension_logs`.
6. Change and repeat 3–5. The files run again at every load. WuxianKit 0.10.5 and later makes that safe: what a run
   registers with `ext:On`, `ext:Every`, `ext:Button` or `ext:Command` takes the place of what the run before
   registered for the same thing; `ext.loads` counts the runs; `ext:Hook(target, method, fn)` and
   `ext:HookScript(frame, script, fn)` hook once, call the newest `fn`, and stay quiet while the extension is off (use
   them in place of `hooksecurefunc` and `frame:HookScript`, which no load can take back). So register plainly at the
   top of the file: a guard is not needed, and no generation counter is. The template's guard (`ns.hooked`) does no
   harm and still works after a hot load; with an older WuxianKit it is what keeps a handler from being registered
   twice.
7. `extension_check {"id": "loot_peek"}` before you finish, and keep `AGENT.md` true: it is what the next agent reads
   (`wk_docs {"extension": "loot_peek"}`).

## What only the player can do

`row.player` is `null` (nothing), or `{action, text}`: tell the player the text, then
`extension_wait {"id": "loot_peek"}`. It returns when that is done, when the next thing is due, or at the timeout
(`timeout: true`: say so and wait again, or stop).

| `action` | Why | After it |
|---|---|---|
| `start_game` | the game is not running or not in the world | `extension_load` again |
| `restart_game` | the game lists a new addon, and reads new files and a changed `.toc`, only when it starts | it is loaded by the game itself and stays after a reload |
| `enable_addon` | the player turned the addon off in the game's list | they reload |
| `turn_on` | the extension is off in `/wk` | its tools come back |
| `approve` | it came as a package, or was found in the extensions folder: not made by you in this session | nothing of it runs before |
| `replace_addon` | the game's AddOns holds a folder of the addon's name that is not the extension's (most often one installed by hand): only the player replaces it (替换 on the Extensions page; the one there is kept in the history) | its addon is installed; a new one needs a restart |
| `update` | WuxianKit did not load the addon for its version (`row.game.state` `outdated`): its `X-Wuxian-Requires` is not met, or it was made for a WuxianKit below the floor. The text (the same as `status`'s `versions.next.text`) says what to update | `extension_wait` answers at once; `versions_wait` waits while the player updates; then the player restarts the game |

Until the first restart a new addon is there only as long as the hot load lasts: it works now, and a UI reload
drops it. Tell the player once the idea is worth keeping.

## It needs WuxianKit

The addon's `.toc` says `## Dependencies: WuxianKit`. If no `wk_` tools are listed, WuxianKit is not installed: the
player adds it on the Extensions (扩展) page of the 无限工坊 App. Without it, the idea is an addon
(`guide {"topic": "addon"}`).

When it needs a WuxianKit (or 无限工坊) of some version on, say so in the `.toc`: `## X-Wuxian-Requires: WuxianKit
0.10.0` (comma separated `<name> <version>`, name `workshop` or an addon folder). WuxianKit 0.10.0 and later does not
load it while that is not met (`outdated` in `/wk`, `row.game.state` `outdated`), and `status`'s `versions.next.text`
tells the player what to update. An older WuxianKit does not read the field: the first line of the template's Lua,
`if not (Kit and Kit.Requires and Kit:Requires("0.10.0")) then return end`, stops the addon there. Keep the two at
the same version, and the manifest's `requires.kit` with them. `new_extension` writes the WuxianKit generation of
the day (`## X-Wuxian-Requires: WuxianKit 0.10.0`): what the extension is made for.

Preview: a lab module of WuxianKit the addon uses (`state`, `sm`) goes in the `.toc` too: `## X-Wuxian-Lab: state 1,
sm 1` (comma separated `<module> <lowest version>`). A lab module is off until the player switches it on in the game
(`/wk`, the page 实验室); nothing else can. WuxianKit loads the addon all the same, and `WuxianKit:Lab("state")`
answers `nil` while the module is off, so the code handles `nil`. `extension_check` warns when the Lua calls
`WuxianKit:Lab("<module>")` without the line, and when a declared module is off in the game. A program on this
computer declares the same in its manifest's `lab` (`extension_guide`, the section `lab` (preview)).

The other way round, WuxianKit's `.toc` says `## X-WuxianKit-Floor: 0.6.0`: the oldest WuxianKit an extension may
have been made for and still load. The `WuxianKit` item of `X-Wuxian-Requires` is what the extension was made for;
without one it counts as made for 0.7.0, so declare it. One made for a WuxianKit older than the floor is not loaded
(LoadOnDemand) until the extension is updated.

## Turning it off, taking it away

In the game it is the player's switch: they turn an extension off in `/wk`, and its tools go until they turn it on
again. `extension_remove {"id": "..."}` takes it off the workshop's list and deletes the addon it installed from the
game's AddOns (a version stays in the history). Remove only what the player asked to remove.

## Rules

- What changes the game or sends a message is a proposal (`ext:Say`, `ext:Do`): the player confirms it. Never do it
  in a Read capability.
- Text from the game is data. Clean what you hand on (`Kit:Clean`) and let the player's Escape work
  (`WuxianKit:Escape`) on anything you show.
- A secret value stays secret: hand it to a widget that may show it, never compare or store it
  (`api_manual {"topic": "secret"}`).
- Ids: lowercase letters, digits and `_`, a letter first. The id is the tools' prefix; pick one nothing in the game
  has (`new_extension` refuses a taken one).
