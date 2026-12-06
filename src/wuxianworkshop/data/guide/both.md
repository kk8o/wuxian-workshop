---
title: Both sides
zh: 游戏 · 本机
tier: 3
kind: chapter
order: 50
summary: A local extension that also needs something of its own inside the game (its own Read capability, its own event, its own window): new_extension with where both.
---
# Both sides (游戏 · 本机)

A process on this computer that also needs something of its own in the game. Before you go here, check that tier 2
is not enough: a local extension can already call every Read, Store and Guide capability in the game, WuxianKit's
and those of extensions in the game (`ext.call("sense.bags")`), and it hears WuxianKit's sources with `@ext.on`
(`game:combat.start`, `chat:guild`). A game half is for what no capability or source gives yet.

## The loop

1. `new_extension {"id": "zones", "title": "...", "where": "both"}`. It writes the local half (`main.py`, the
   manifest, tests) and the game half in `addons/<Addon>/`: a WuxianKit extension `<id>_game` with a Read capability
   and an event, used by `main.py`. The two halves cannot share an id: their tools share the prefix `wk_`.
2. Read `guide {"topic": "local-extension"}` in full (its section "The game half"), and
   `guide {"topic": "game-extension"}` for the Lua.
3. `extension_load {"id": "zones"}`: it checks, installs the game half when the game has none or other files
   (`addons`, `restart`, `hint` in the answer), restarts the process and runs its tests. `needs_approval`: tell the
   player the sentence the error ends with (`Tell the player: ...`), then `extension_wait {"id": "zones"}`.
4. Changed Lua of the game half: `extension_load`, then `load {"target": "<Addon>"}` (a load of a local extension
   does not run Lua in the game by itself). A new file works at once that way; a UI reload drops it, and the game
   keeps new files and `.toc` changes only after a restart: `row.player` then says `restart_game`. `changed` in the
   answer of `extension_load` says what the load changed.
5. Test each half by itself, then together: `wk_zones_game_<name>` (the game), `wk_zones_<name>` (this computer).
   Something fails: the process in `extension_logs {"id": "zones"}`; the Lua in `logs {"kinds": "OUT,ERR"}` and
   `errors`; the screen in `snap`.

## How the halves meet

- The game half tells the local half: when its state changes it emits an event (`ext:Event`, `self:Emit` with the
  fields that changed), and the local half hears it with `@ext.on("bus:zones_game.moved")`. This is how the process
  follows the game.
- The local half asks the game half: `ext.call("zones_game.where")`, for a command or to read the state once when
  it starts. `no_capability`: the addon is not loaded in the game; `down`: the game is not running. Answer something
  useful in both cases.
- The local half shows the player something: a Guide capability of the game half, or WuxianKit's own
  (`wk_guide_note` and the like), called the same way.

Never poll the game from the process (`ext.call` in a loop with a pause). Each call takes one of the game process's
16,384 mailbox slots, freed only when the game restarts: asked every 0.3 seconds, they are gone in 80 minutes to
three hours, and then every call to the game fails with `mailbox_full`. `extension_check` warns of such a loop.

## Test without the game

`tests/` runs at every load. `ExtensionTest(main.ext, answers={"zones_game.where": {"zone": "Westfall"}})` answers
`ext.call` as the game would; `t.hear("bus:zones_game.moved", {"zone": "Duskwood"})` hands an event to the `@ext.on`
functions. `guide {"topic": "local-extension"}`, Testing, has a whole test.

Write each argument as the values it may take: `"cmd": "go|pause|stop"`, not `"string"`, in both halves. A call
with another value is refused with the reason; `extension_check` compares each `ext.call` it can read with the
capability's `args`.

## Split the work

Keep the game half small: read, emit, show. Thinking, memory, files, models and the network belong to the process.
A game half that grows logic is slow to change (new files need a restart) and cannot be tested without the game;
the local half has `ExtensionTest` and runs at every load. With WuxianKit 0.10.5 or later the game half's Lua may
run again at every load as written: no guard and no generation counter are needed
(`guide {"topic": "game-extension"}`, step 6).

## The verdict

Say which half proved what: the capability in the game answered X; the process did Y with it in Z seconds; what the
player had to do (the approval, one restart).
