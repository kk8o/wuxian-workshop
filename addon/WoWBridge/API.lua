-- WoWBridge for addons: WoWBridge.Bind(<the addon's name>) gives a handle with the calls an addon makes for the agent that
-- works on it through 无限工坊 (MCP `events`, `call`, `respond`, `addon_api`):
--   handle:Emit(topic, data[, opts])   an event: what happened, as data (no chat line, no print); the agent reads or
--                                  waits for it with `events`. Returns ok, why (0.10.3; before: ok alone): true, "sent"
--                                  (in the link's queue), true, "queued" (waits for the link, or for room: opts.keep),
--                                  true, "muted" (standing by on a topic nobody listens to: it waits for the next
--                                  session, and a newer one of the addon's on the topic takes its place, uncounted), true,
--                                  "cut" (its data over MAX bytes: {"cut":true,"bytes":n} went in its place); false,
--                                  "rate" (over RATE a second) or false, "full" (the link's queue full): dropped and
--                                  counted ("x" on the addon's next event). opts.keep = true: one that would be dropped so
--                                  waits instead (at most KEPT an addon, the oldest then dropped and counted) and goes, in
--                                  the order emitted, as soon as there is room: true, "queued". A muted or kept event's
--                                  data is written when it goes: change no table of it after the Emit
--   handle:Listening(topic)        (0.10.3) whether an app is there to read events now (a session on, or one standing by
--                                  and heard from) and, given a topic, the app did not say nobody listens to it: an addon
--                                  can spare work for nobody
--   handle:Expose(name, fn, doc)   a function the agent may call with `call`: fn gets the call's arguments (a table made
--                                  from JSON) and its first return value goes back as JSON; `doc` says what it does
--   handle:Request(topic, data, callback, timeout)   a question for the agent: an event that carries a request id, which
--                                  the agent answers with `respond`; callback(reply) then, or callback(nil, "timeout") when
--                                  no answer came in `timeout` seconds (default 60), or callback(nil, "dropped") when it
--                                  could not go (the link busy); returns the request id
--   handle:OnProgress(name, fn)    (0.10.0) how far the answer of `name` (one the addon exposed) is on its way up, when
--                                  it does not fit in one piece (Agent.lua): fn(info) once as it starts to go up and
--                                  once for every segment that is in; info = { id (this call's, a string), sent (bytes
--                                  of the answer the app has for sure: of the whole answer, it only grows, a segment
--                                  sent again adds nothing), size (bytes of the whole answer), seconds (since it
--                                  started) }; sent == size: all of it is in. Never called for an answer that fits in
--                                  one piece, nor when the link goes down and it stops (an addon judges a stall by how
--                                  long no news came). One fn a name: registering again replaces it, nil removes it; an
--                                  fn that raises goes to the error handler and the answer goes on
--   handle:Overview(rows)          (0.10.0) the lines the addon shows on the panel's 概览, under 正在使用 (what uses 无限工坊
--                                  now): pushed whole, again whenever they change; nil or {} takes them away. rows: an
--                                  array of at most OVERVIEW_ROWS rows { text = a string of 1..OVERVIEW_TEXT bytes, note
--                                  = a string of at most OVERVIEW_NOTE bytes (small words at the line's end) or nil,
--                                  tone = "ok" | "warn" | "bad" or nil (the line's dot: green, amber, red, else grey),
--                                  click = a function or nil (a click on the line; an error of it goes to the error
--                                  handler) }; anything else is an error at the caller. text and note are plain text: the panel shows them as they are
--                                  (a | starts no colour or link). The addons' lines come in the order the addons first
--                                  bound, each addon's in the order given; an open panel shows them at once. They last
--                                  until the UI reloads (a hot load of WoWBridge itself keeps them)
-- An event's data is written to WoWBridge.EVENT_DEPTH levels of tables (8; a table past them goes as the text "<table>"),
-- a call's answer to one more (its result is one level in). An addon that sizes what it sends reads the number
-- (WuxianKit does: a wake carries its items' data five levels down); a WoWBridge before 0.9.13 wrote 6 and said none.
-- An event goes out as an EVENT message {"a":addon,"t":topic,"d":data[,"x":events dropped before it][,"r":request id,
-- "w":seconds the request still waits]} (Json.lua), at most RATE a second for an addon (BURST at once), its data at most
-- MAX bytes; while the link is not online the last KEEP wait (a request among them that has to go is called back
-- "dropped", and one whose time ran out meanwhile is not asked at all). Events are best effort: at most QUEUE of them, or
-- QUEUE_BYTES of their text, wait in the link's queue (more are dropped and counted); small ones go up several to a
-- frame, and a run's result goes up before them. Topics and addon names are at most NAME_MAX bytes.
-- WoWBridge.Language() is the language WoWBridge speaks ("zhCN" or "enUS"), WoWBridge.Size(data) the bytes an event's
-- data takes as it is written (EVENT_DEPTH levels; over MAX it goes cut) (both 0.10.3).
-- An addon that uses this names WoWBridge in its .toc (## OptionalDeps: WoWBridge): addons load in name order, and one
-- that loads before WoWBridge finds no WoWBridge to bind to.
-- A call reaches WoWBridge.Call(addon, name, args) as data (a CALL record that Agent.lua reads, from 0.9.7) or, for a
-- WoWBridge before that, as a chunk the daemon sends (agent/probes.py, call_chunk); its answer is JSON either way, and
-- WoWBridge.Describe(addon) is what `addon_api` shows; WoWBridge.Online() says whether 无限工坊 is linked now (for an addon
-- that tells the player, from 0.9.8). Only data crosses: the agent calls what an addon exposed and nothing
-- else. A data call compiles nothing: it works with hot loading off, and the addon's function runs as any addon code does,
-- without the taint this client gives code loaded at run time (ForceTaint_Strong); a chunk is code the agent sent, which
-- this client taints (as `respond` was before 0.9.7, too). An
-- addon's callback that raises is reported as any error of the game is (with its stack), and `respond` says so. A name
-- stays exposed until the UI reloads: exposing it again replaces the function. Without 无限工坊 there is no WoWBridge:
-- the new_addon template takes a stub then, on which the same calls do nothing, so the addon runs for players as it is.
local _, ns = ...
local WB = _G.WoWBridge
local Json = ns.Json

local RATE, BURST, MAX, KEEP, QUEUE, QUEUE_BYTES, NAME_MAX = 10, 20, 8000, 20, 40, 6000, 64
local KEPT = 50       -- events an addon's opts.keep holds back at most
local AGAIN = 0.2     -- s between tries of the kept events while there is no room

-- On the namespace (0.10.3): a hot load of WoWBridge runs this file again, and the addons' handles, the events waiting
-- and the requests asked keep going (they were lost: a request's answer found no callback)
-- addons: addon -> { exposed = { name -> { fn, doc } }, order = { names }, topics = { topic -> n }, progress = { name ->
--   fn (OnProgress) }, tokens, at, dropped, kept = { { topic, data } } (opts.keep) }
-- waiting: events from before the link was online, oldest first: { entry, addon, topic, text (written: all but the
--   closing brace) or data (a muted one, written when it goes), x, muted, request, deadline }
-- pending: request id -> { addon, topic, callback }, until answered or timed out; asked: requests made in this UI
--   session (the ids: "<WoWBridge session>.<n>"); quietGen, quietBy: what the muted flags were last decided by
ns.api = ns.api or { addons = {}, waiting = {}, pending = {}, asked = 0 }
local api = ns.api
local addons, waiting, pending = api.addons, api.waiting, api.pending
local OVERVIEW_ROWS, OVERVIEW_TEXT, OVERVIEW_NOTE = 6, 60, 30
local TONES = { ok = true, warn = true, bad = true }
-- the panel's 正在使用: order = { addon -> the turn it first bound in }, n = the turns given, rows = { addon -> its rows
-- as the panel shows them }. On the namespace: a hot load of WoWBridge runs this file again, and the handles the addons
-- hold (the code before it) and the panel (the code after it) keep the one table
ns.overview = ns.overview or { order = {}, n = 0, rows = {} }
local overview = ns.overview

local function Entry(addon)
	local e = addons[addon]
	if not e then
		e = { exposed = {}, order = {}, topics = {}, progress = {}, tokens = BURST, at = GetTime(), dropped = 0, kept = {} }
		addons[addon] = e
	end
	e.kept = e.kept or {}
	return e
end

local function Online()
	local link = ns.Link
	return link ~= nil and link.State() == "online"
end

-- whether the link's queue has room for another event
local function Room()
	local n, bytes = ns.Link.Waiting("event")
	return n < QUEUE and bytes < QUEUE_BYTES
end

-- an addon's callback: its error is reported as the client reports any (the debug window, logs, with the callback's
-- stack) and not thrown at the caller; returns the error in words (ns.Text: a secret one is "<secret>"), or nil
local function Safe(fn, ...)
	local args, n, failed = { ... }, select("#", ...), nil
	xpcall(function() return fn(unpack(args, 1, n)) end, function(e)
		failed = ns.Text(e)
		geterrorhandler()(e)
	end)
	return failed
end

-- an event's data as it is written: the JSON text, and whether it was cut (over MAX bytes)
local function Body(data)
	local body = Json.Encode(data, WB.EVENT_DEPTH)
	if #body > MAX then return ('{"cut":true,"bytes":%d}'):format(#body), true end
	return body, false
end

-- the event's text as it goes now (a muted one written now: newer ones took its place meanwhile); a request says how
-- long it still waits
local function Out(item)
	if not item.text then
		item.text = '{"a":' .. Json.Encode(item.addon) .. ',"t":' .. Json.Encode(item.topic) .. ',"d":' .. Body(item.data)
			.. ((item.x or 0) > 0 and (',"x":' .. item.x) or "")
		item.data = nil
	end
	if not item.deadline then return item.text .. "}" end
	return item.text .. (',"w":%d}'):format(math.max(1, math.floor(item.deadline - GetTime())))
end

-- the oldest event waiting goes to make room: counted for its addon (its next event says so); a request is called back
local function Evict()
	local old = table.remove(waiting, 1)
	old.entry.dropped = old.entry.dropped + 1 + (old.x or 0)   -- (what it would have said, too)
	local p = old.request and pending[old.request]
	if p then
		pending[old.request] = nil
		C_Timer.After(0, function() Safe(p.callback, nil, "dropped") end)
	end
end

-- what waited from before the link was online, as far as the link's queue has room (the ticker below comes back for
-- more); a request whose time ran out while it waited is not asked any more (its timer has called back "timeout")
local function Flush()
	if #waiting == 0 or not Online() then return end
	while #waiting > 0 and Room() do
		local item = table.remove(waiting, 1)
		if not item.deadline or item.deadline - GetTime() >= 1 then ns.Link.Send(Out(item), "event") end
	end
end

-- an event behind the ones still waiting, in order
local function Wait(item)
	if #waiting >= ((ns.Link.CanStandBy and ns.Link.CanStandBy()) and QUEUE or KEEP) then Evict() end   -- (standing
	                                                    -- by: they ring, and go in a second or two)
	waiting[#waiting + 1] = item
	Flush()
end

-- whether the app said nobody listens to the topic (Link.lua: standing by, such an event rings no doorbell)
local function Muted(topic)
	return ns.Link.Muted ~= nil and ns.Link.Muted(topic) == true
end

local Later

-- an event held back for room (opts.keep): at most KEPT an addon, the oldest then dropped and counted
local function Keep(e, topic, data)
	if #e.kept >= KEPT then
		table.remove(e.kept, 1)
		e.dropped = e.dropped + 1
	end
	e.kept[#e.kept + 1] = { topic = topic, data = data }
	Later()
	return true, "queued"
end

-- an event out (or waiting for the link), a request with its id and the seconds it waits: ok, why (handle:Emit). keep:
-- one there is no room for goes to the addon's kept events; retry: one of those, tried again (not counted again)
local function Send(addon, topic, data, request, timeout, keep, retry)
	local e = Entry(addon)
	local now = GetTime()
	local online = Online()
	if not online and not request and Muted(topic) then
		-- decided once, here: it waits, rings nothing, and the addon's newer one on the topic takes its place (what
		-- the older said of drops goes with the newer); written when it goes
		local x = e.dropped
		for i = #waiting, 1, -1 do
			local old = waiting[i]
			if old.muted and old.entry == e and old.topic == topic then
				x = x + (old.x or 0)
				table.remove(waiting, i)
				break
			end
		end
		e.dropped = 0
		e.topics[topic] = (e.topics[topic] or 0) + 1
		Wait({ entry = e, addon = addon, topic = topic, data = data, x = x, muted = true })
		return true, "muted"
	end
	e.tokens, e.at = math.min(BURST, e.tokens + (now - e.at) * RATE), now
	local why = e.tokens < 1 and "rate" or (online and not Room()) and "full" or nil
	if why then                                       -- too many, or the link is busy
		if retry then return false, why end
		if keep then return Keep(e, topic, data) end
		e.dropped = e.dropped + 1                     -- counted, and the next one says so
		return false, why
	end
	e.tokens = e.tokens - 1
	e.topics[topic] = (e.topics[topic] or 0) + 1
	local body, cut = Body(data)
	local item = { entry = e, addon = addon, topic = topic, request = request, deadline = request and now + timeout,
		x = e.dropped, text = '{"a":' .. Json.Encode(addon) .. ',"t":' .. Json.Encode(topic) .. ',"d":' .. body
			.. (e.dropped > 0 and (',"x":' .. e.dropped) or "") .. (request and (',"r":"%s"'):format(request) or "") }
	e.dropped = 0
	if online and #waiting == 0 then
		ns.Link.Send(Out(item), "event")
		return true, cut and "cut" or "sent"
	end
	Wait(item)
	return true, cut and "cut" or "queued"
end

-- the kept events (opts.keep), each addon's in the order emitted, as far as there is room; again in AGAIN s while some
-- are left
local function Pump()
	api.pumping = nil
	local left = false
	for addon, e in pairs(addons) do
		local kept = e.kept
		while kept and kept[1] do
			if not Send(addon, kept[1].topic, kept[1].data, nil, nil, false, true) then
				left = true
				break
			end
			table.remove(kept, 1)
		end
	end
	if left then Later() end
end

function Later()
	if api.pumping then return end
	api.pumping = true
	C_Timer.After(AGAIN, Pump)
end

local function Topic(topic, call)
	if type(topic) ~= "string" or topic == "" or #topic > NAME_MAX then
		error(("%s: the topic is a non-empty string of at most %d bytes"):format(call, NAME_MAX), 3)
	end
end

local function Emit(self, topic, data, opts)
	Topic(topic, "Emit(topic, data, opts)")
	if opts ~= nil and type(opts) ~= "table" then error("Emit(topic, data, opts): opts is a table { keep = true } or nil", 2) end
	local keep = opts ~= nil and opts.keep == true
	local e = keep and addons[self.addon]
	if e and e.kept and e.kept[1] then return Keep(e, topic, data) end   -- behind the addon's kept ones, in order
	return Send(self.addon, topic, data, nil, nil, keep)
end

-- whether an app reads events now, and (a topic) wants this one
local function Listening(self, topic)
	if topic ~= nil then Topic(topic, "Listening(topic)") end
	local link = ns.Link
	if not (link and link.Reachable and link.Reachable()) then return false end
	return topic == nil or not Muted(topic)
end

local function Request(self, topic, data, callback, timeout)
	Topic(topic, "Request(topic, data, callback, timeout)")
	if type(callback) ~= "function" then error("Request(topic, data, callback, timeout): callback is a function", 2) end
	timeout = math.max(1, math.min(tonumber(timeout) or 60, 600))
	api.asked = api.asked + 1
	local id = ("%d.%d"):format(ns.session or 0, api.asked)
	pending[id] = { addon = self.addon, topic = topic, callback = callback }
	if not Send(self.addon, topic, data, id, timeout) then
		pending[id] = nil
		C_Timer.After(0, function() Safe(callback, nil, "dropped") end)
		return nil
	end
	C_Timer.After(timeout, function()
		local p = pending[id]
		if p then
			pending[id] = nil
			Safe(p.callback, nil, "timeout")
		end
	end)
	return id
end

local function Expose(self, name, fn, doc)
	if type(name) ~= "string" or #name > NAME_MAX or not name:match("^[%w_.:%-]+$") then
		error(("Expose(name, fn, doc): the name is letters, digits and _ . : - (at most %d)"):format(NAME_MAX), 2)
	end
	if type(fn) ~= "function" then error("Expose(name, fn, doc): fn is a function", 2) end
	local e = Entry(self.addon)
	if not e.exposed[name] then e.order[#e.order + 1] = name end
	e.exposed[name] = { fn = fn, doc = type(doc) == "string" and doc or nil }   -- a hot-load exposes it again: the new fn
	return true
end

local function OnProgress(self, name, fn)
	if type(name) ~= "string" or #name > NAME_MAX or not name:match("^[%w_.:%-]+$") then
		error(("OnProgress(name, fn): the name is letters, digits and _ . : - (at most %d)"):format(NAME_MAX), 2)
	end
	if fn ~= nil and type(fn) ~= "function" then error("OnProgress(name, fn): fn is a function, or nil to stop", 2) end
	Entry(self.addon).progress[name] = fn
	return true
end

-- somebody else's words (an addon's line, an app's title) as plain text for a font string: a | shows as itself (doubled:
-- it starts no colour, link or texture) and a control character (a line break, a tab) is a space
-- (the classes spelled out: %c and %s follow the C library's locale, which can take bytes of UTF-8 text for them)
local CONTROL, BLANK = "[%z\1-\31\127]", "[%z\1-\32\127]"
function ns.Plain(s)
	return (tostring(s):gsub(CONTROL, " "):gsub("|", "||"))
end

local function Overview(self, rows)
	if rows ~= nil and type(rows) ~= "table" then error("Overview(rows): rows is an array of rows, or nil for none", 2) end
	rows = rows or {}
	local n = 0
	for _ in pairs(rows) do n = n + 1 end
	if n ~= #rows or n > OVERVIEW_ROWS then
		error(("Overview(rows): rows is an array of at most %d rows"):format(OVERVIEW_ROWS), 2)
	end
	local list = {}
	for i = 1, n do
		local row = rows[i]
		if type(row) ~= "table" then error(("Overview(rows): row %d is a table { text, note, tone, click }"):format(i), 2) end
		local text, note, tone, click = row.text, row.note, row.tone, row.click
		if type(text) ~= "string" or #text < 1 or #text > OVERVIEW_TEXT or not text:find("[^" .. BLANK:sub(2)) then
			error(("Overview(rows): row %d: text is a string of 1 to %d bytes"):format(i, OVERVIEW_TEXT), 2)
		end
		if note ~= nil and (type(note) ~= "string" or #note > OVERVIEW_NOTE) then
			error(("Overview(rows): row %d: note is a string of at most %d bytes, or nil"):format(i, OVERVIEW_NOTE), 2)
		end
		if tone ~= nil and not TONES[tone] then
			error(('Overview(rows): row %d: tone is "ok", "warn", "bad" or nil'):format(i), 2)
		end
		if click ~= nil and type(click) ~= "function" then
			error(("Overview(rows): row %d: click is a function, or nil"):format(i), 2)
		end
		list[i] = { addon = self.addon, text = ns.Plain(text), note = note and note ~= "" and ns.Plain(note) or nil,
			tone = tone, click = click }
	end
	if not overview.order[self.addon] then              -- (a handle from before a hot load of WoWBridge: bound already)
		overview.n = overview.n + 1
		overview.order[self.addon] = overview.n
	end
	overview.rows[self.addon] = n > 0 and list or nil
	if ns.Panel and ns.Panel.Changed then ns.Panel.Changed() end
	return true
end

-- every addon's rows for the panel, the addons in the order they first bound: { { addon, text, note, tone, click }, ... }
function ns.OverviewRows()
	local names, out = {}, {}
	for addon in pairs(overview.rows) do names[#names + 1] = addon end
	table.sort(names, function(a, b) return overview.order[a] < overview.order[b] end)
	for _, addon in ipairs(names) do
		for _, row in ipairs(overview.rows[addon]) do out[#out + 1] = row end
	end
	return out
end

-- the handles' methods: one table on the namespace, so that the handles from before a hot load get the new ones
ns.apiHandle = ns.apiHandle or {}
local Handle = ns.apiHandle
Handle.Emit, Handle.Expose, Handle.Request, Handle.OnProgress, Handle.Overview, Handle.Listening =
	Emit, Expose, Request, OnProgress, Overview, Listening
Handle.__index = Handle

-- the handle of an addon (its name: the first ... of its files)
function WB.Bind(addon)
	if type(addon) ~= "string" or addon == "" or #addon > NAME_MAX then
		error(("WoWBridge.Bind(addonName): the addon's name (at most %d bytes)"):format(NAME_MAX), 2)
	end
	if not overview.order[addon] then                   -- the panel lists the addons' lines in this order
		overview.n = overview.n + 1
		overview.order[addon] = overview.n
	end
	return setmetatable({ addon = addon }, Handle)
end

local function Traceback(e)
	local stack = debugstack and debugstack(2) or ""
	stack = stack:match("^(.-)%[C%]: in function 'xpcall'") or stack       -- the function's own frames, not the caller's
	return ns.Text(e) .. "\n" .. stack:sub(1, 1500)       -- (a secret error joined would raise in here)
end

-- `call`: the exposed function run with args; {"ok":true,"result":...} or {"ok":false,"error":...} as JSON
function WB.Call(addon, name, args)
	local e = addons[addon]
	if not e then
		return Json.Encode({ ok = false, error = ("%s has no WoWBridge handle: it did not call WoWBridge.Bind(%q) (not "
			.. "loaded, or loaded before WoWBridge: its .toc needs ## OptionalDeps: WoWBridge)"):format(tostring(addon), tostring(addon)) })
	end
	local x = e.exposed[name]
	if not x then
		local known = #e.order > 0 and ("it exposes " .. table.concat(e.order, ", ")) or "it exposes nothing"
		return Json.Encode({ ok = false, error = ("%s has no %s (%s)"):format(tostring(addon), tostring(name), known) })
	end
	local ok, value = xpcall(function() return x.fn(args) end, Traceback)
	if ok then return Json.Encode({ ok = true, result = value }, WB.EVENT_DEPTH + 1) end
	return Json.Encode({ ok = false, error = value })
end

-- `respond`: the answer to a request goes to its callback; {"ok":true,"addon":...,"topic":...[,"callback_error":...]}
-- or {"ok":false,"error":...}
function WB.Reply(id, data)
	local p = pending[id]
	if not p then
		return Json.Encode({ ok = false, error = ("no request %s is waiting for an answer (it timed out or was answered, or "
			.. "the UI reloaded)"):format(tostring(id)) })
	end
	pending[id] = nil
	local failed = Safe(p.callback, data)
	return Json.Encode({ ok = true, addon = p.addon, topic = p.topic, callback_error = failed })
end

local function Describe(name, e, brief)
	local exposed = {}
	for i, n in ipairs(e.order) do exposed[i] = { name = n, doc = not brief and e.exposed[n].doc or nil } end
	local waiting_for = 0
	for _, p in pairs(pending) do
		if p.addon == name then waiting_for = waiting_for + 1 end
	end
	return { addon = name, exposed = exposed, topics = e.topics, requests = waiting_for }
end

-- whether 无限工坊 is linked now: the link online, or (0.9.14) standing by with the app there, which opens a session for
-- whatever passes; for an addon that tells the player (WuxianKit's window), so it never reads WoWBridge's insides
function WB.Online()
	if ns.Link.Reachable then return ns.Link.Reachable() == true end
	return Online()
end

-- `addon_api`: what an addon exposed (in the order it did) and the topics of the events it sent, as JSON; without an
-- addon, every addon that took a handle. brief: the names without their docs (WuxianKit's tools ask what runs so)
function WB.Describe(addon, brief)
	if addon then
		local e = addons[addon]
		return Json.Encode(e and Describe(addon, e, brief) or { addon = addon, exposed = {}, topics = {}, unbound = true })
	end
	local all = {}
	for name, e in pairs(addons) do all[#all + 1] = Describe(name, e, brief) end
	table.sort(all, function(a, b) return a.addon < b.addon end)
	return Json.Encode({ addons = all })
end

-- the language WoWBridge speaks ("zhCN" or "enUS": the panel's setting, else the client's)
function WB.Language()
	return ns.lang == "zhCN" and "zhCN" or "enUS"
end

-- the bytes of an event's data as it is written (EVENT_DEPTH levels), before any cut (over MAX it goes cut)
function WB.Size(data)
	return #Json.Encode(data, WB.EVENT_DEPTH)
end

if api.ticker then api.ticker:Cancel() end         -- (the one from before a hot load)
api.ticker = C_Timer.NewTicker(1, function()       -- what waited goes once the link is online, and what was kept
	Flush()
	if not api.pumping then Pump() end
end)

-- the fn an addon gave OnProgress for one of its names, or nil (Agent.lua asks as that name's answer goes up)
function ns.ProgressWatcher(addon, name)
	local e = addons[addon]
	return e and e.progress[name] or nil
end

-- events waiting for the link to be online (Link.lua: a session ends only when none waits)
function ns.EventsWaiting() return #waiting end

-- the ones of them that ring the doorbell: those whose topic `muted(topic)` does not keep quiet (the app said nobody
-- listens; they go with the next session's Flush). Decided as each was emitted (Send), and again for all only when the
-- quiet topics in force change (Link.QuietGen) or another `muted` asks: not every event on every tick
function ns.EventsRinging(muted)
	if not muted then return #waiting end
	local gen = ns.Link.QuietGen and ns.Link.QuietGen()
	if gen ~= api.quietGen or muted ~= api.quietBy then
		api.quietGen, api.quietBy = gen, muted
		for _, item in ipairs(waiting) do item.muted = not item.request and muted(item.topic) == true end
	end
	local n = 0
	for _, item in ipairs(waiting) do
		if not item.muted then n = n + 1 end
	end
	return n
end
