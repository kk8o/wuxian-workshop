-- WoWBridge debug forwarding: Lua errors (of every addon, with the stack), print() output, Lua warnings and blocked
-- actions go to the companion as debug messages "ERR <error>\n<stack>", "OUT <lines>", "WARN <warning>",
-- "BLOCKED <event> <addon> <function>" (Link.lua sends them typed as debug; src/wuxianworkshop/transport/link.py reads
-- them). The hooks are set when this file loads, so that errors in the files and addons loading later are caught; what
-- !WuxianWorkshop kept from before WoWBridge loaded (WuxianWorkshopEarly) is taken over here. A text seen before only
-- counts, and the count goes out with it at most every REPEAT_EVERY seconds; print() lines are gathered for OUT_FLUSH
-- seconds; at most DEBUG_MAX debug messages wait at a time, more are dropped and counted ("DROPPED n ..."). The setting
-- forwardDebug (Config.lua, /wb set forwardDebug off) turns the forwarding off; the client's own handlers run as before.
-- Each of them is also a line of the debug window (Console.lua), forwarded or not.
local _, ns = ...

local D = {}
ns.Debug = D
D.stats = { errors = 0, warnings = 0, blocked = 0 }  -- this UI session's, forwarded or not, for the panel

local DEBUG_MAX = 20
local OUT_FLUSH, OUT_MAX = 0.5, 1200
local REPEAT_EVERY = 10
local buffer = {}                      -- messages from before the link started
local outLines, outBytes, outSince = {}, 0, nil
local seen, seenCount, dropped = {}, 0, 0

local function Enabled()
	local v = ns.cfg and ns.cfg.forwardDebug
	if v == nil then v = (WoWBridge_Config or {}).forwardDebug end
	return v ~= false
end

-- debug messages that wait to go to the companion: here (the link off or not started) and in the link's queue
function D.Waiting()
	local link = ns.Link
	return #buffer + (link and link.Waiting("debug") or 0)
end

-- queue a debug message for the companion; kept here until the link starts
function D.Queue(text)
	local link = ns.Link
	local waiting = #buffer + (link and link.Waiting("debug") or 0)
	if waiting >= DEBUG_MAX then
		dropped = dropped + 1
		return
	end
	if dropped > 0 and waiting < DEBUG_MAX - 1 then
		local n = dropped
		dropped = 0
		D.Queue(("DROPPED %d debug messages (more than %d were waiting)"):format(n, DEBUG_MAX))
	end
	if link and link.State() ~= "off" then
		link.Send(text, "debug")
	else
		buffer[#buffer + 1] = text
	end
end

-- the first time a text comes: send it (detail on the lines below); after that only count it
local function Seen(text, detail)
	local e = seen[text]
	if e then
		e.n = e.n + 1
		return
	end
	seenCount = seenCount + 1
	if seenCount > 200 then seen, seenCount = {}, 1 end   -- many different ones: forget the old
	seen[text] = { n = 0, at = GetTime() }
	D.Queue(detail and detail ~= "" and (text .. "\n" .. detail) or text)
end

local function FlushOut()
	if #outLines == 0 then return end
	local text = table.concat(outLines, "\n")
	outLines, outBytes, outSince = {}, 0, nil
	D.Queue("OUT " .. text)
end

-- whether an error wants its stack: one seen before (on its line in the debug window, and sent already when forwarding)
-- only counts, no stack is taken (debugstack is the dear part of an error flood); the window's [详情] keeps the first one
local function Needs(msg)
	return not ns.Console.Has("ERR", msg) or (Enabled() and not seen["ERR " .. msg])
end

-- an error, with the stack the one capture took (nil when nobody wanted it)
local function OnError(msg, stack)
	D.stats.errors = D.stats.errors + 1
	msg = ns.Text(msg)
	local text = "ERR " .. msg
	ns.Console.Add("ERR", msg, stack)
	if not Enabled() then return end
	if seen[text] then return Seen(text) end
	Seen(text, stack)
end

-- the stack from the erring function on: without the handlers' own lines and the C calls into them (as
-- !WuxianWorkshop's Trim: the same stack whichever took it)
local OWN = { "^%[[^%]]*!WuxianWorkshop[/\\]Core%.lua\"?%][^\n]*\n", "^%[[^%]]*WoWBridge[/\\]Debug%.lua\"?%][^\n]*\n",
	"^%[C%]: %?\n" }
local function Trim(stack)
	local cut = true
	while cut do
		cut = false
		for _, pattern in ipairs(OWN) do
			local n
			stack, n = stack:gsub(pattern, "")
			cut = cut or n > 0
		end
	end
	return stack:sub(1, 1500)
end

-- an error inside xpcall: to the client's handler (the one capture), with the stack of where it happened, still there
local function Report(e)
	geterrorhandler()(e)
	return e
end

-- fn(...) so that an error in it goes to the error handler (the debug window, the app, the player's collection) with
-- its own stack, and not to the caller: ok and fn's values, or false and the error. pcall then geterrorhandler()(err)
-- reported it with the stack of the reporting line, the erring function's already gone
function ns.Try(fn, ...)
	local n, args = select("#", ...), { ... }
	return xpcall(function() return fn(unpack(args, 1, n)) end, Report)
end

-- a print's arguments as the chat shows them, a secret value as "<secret>" (as it is, the line could not be measured
-- or cut, and went nowhere: an agent's code prints to the agent alone)
local function OnPrint(...)
	local parts = {}
	for i = 1, select("#", ...) do parts[i] = ns.Text((select(i, ...))) end
	local line = table.concat(parts, " "):sub(1, OUT_MAX)
	ns.Console.Add("OUT", line)
	if not Enabled() then return end
	if outBytes + #line + 1 > OUT_MAX then FlushOut() end
	outLines[#outLines + 1] = line
	outBytes = outBytes + #line + 1
	outSince = outSince or GetTime()
end

local function OnDebugEvent(_, event, ...)
	local stats = D.stats
	if event == "LUA_WARNING" then stats.warnings = stats.warnings + 1 else stats.blocked = stats.blocked + 1 end
	local args = {}
	for i = 1, select("#", ...) do args[i] = ns.Text((select(i, ...))) end
	if event == "LUA_WARNING" then
		ns.Console.Add("WARN", table.concat(args, " "))
	else
		ns.Console.Add("BLOCKED", ("%s %s"):format(event, table.concat(args, " ")))
	end
	if not Enabled() then return end
	if event == "LUA_WARNING" then
		Seen("WARN " .. table.concat(args, " "))
	else
		Seen(("BLOCKED %s %s"):format(event, table.concat(args, " ")))
	end
end

-- runs every 0.5 s (Link.Tick): gathered print() lines and repeat counts go out
function D.Tick(now)
	if outSince and now - outSince >= OUT_FLUSH then FlushOut() end
	for text, e in pairs(seen) do
		if e.n > 0 and now - e.at >= REPEAT_EVERY then
			D.Queue(("%s\n(%d more times)"):format(text, e.n))
			e.n, e.at = 0, now
		end
	end
end

-- the link has started: what came before goes out (or away, if the saved setting says no forwarding)
function D.Start()
	local waiting = buffer
	buffer = {}
	if not Enabled() then return end
	for _, text in ipairs(waiting) do ns.Link.Send(text, "debug") end
end

-- the hooks, set once (a hot load of this file changes what they call: D.hear): every error handler and print handler
-- before ours still runs. Errors, warnings and blocked actions come from !WuxianWorkshop's one capture when it is there
-- (it loads first); without it, from a handler and an event frame of our own, the stack taken and trimmed alike
D.hear = { needs = Needs, error = OnError, event = function(event, ...) return OnDebugEvent(nil, event, ...) end,
	print = OnPrint }
if not ns.debugHooked then
	ns.debugHooked = true
	local hub = WuxianWorkshopCapture
	if hub and hub.Listen then
		hub.Listen("WoWBridge", {
			needs = function(msg) return ns.Debug.hear.needs(msg) end,
			error = function(msg, stack) return ns.Debug.hear.error(msg, stack) end,
			event = function(...) return ns.Debug.hear.event(...) end,
		})
	else
		if seterrorhandler and geterrorhandler then
			local previous = geterrorhandler()
			seterrorhandler(function(msg, ...)
				local text = ns.Text(msg)
				local ok, need = pcall(ns.Debug.hear.needs, text)
				local stack
				if need or not ok then stack = Trim(debugstack and debugstack(2) or "") end   -- (here: see Trim)
				pcall(ns.Debug.hear.error, text, stack)
				if previous then return previous(msg, ...) end
			end)
		end
		local events = CreateFrame("Frame")
		for _, e in ipairs({ "LUA_WARNING", "ADDON_ACTION_BLOCKED", "ADDON_ACTION_FORBIDDEN" }) do
			pcall(events.RegisterEvent, events, e)  -- an event this client does not know is skipped
		end
		events:SetScript("OnEvent", function(_, ...) pcall(ns.Debug.hear.event, ...) end)
	end
	if setprinthandler and getprinthandler then
		local previous = getprinthandler()
		setprinthandler(function(...)
			pcall(ns.Debug.hear.print, ...)
			if (ns.agentRuns or 0) > 0 then return end   -- the agent's code: its prints go to it and the Console only
			return previous(...)
		end)
	end
end

-- what !WuxianWorkshop (loaded before other addons) kept from before WoWBridge loaded: report it, and tell it to keep
-- nothing more
local early = WuxianWorkshopEarly
if early and not early.taken then
	early.taken = true
	D.stats.errors = D.stats.errors + #early.errors
	D.stats.warnings = D.stats.warnings + #early.warnings
	for _, e in ipairs(early.errors) do ns.Console.Add("ERR", e.msg, Trim(e.stack or "")) end
	for _, w in ipairs(early.warnings) do ns.Console.Add("WARN", w) end
	for _, line in ipairs(early.prints) do pcall(OnPrint, line) end     -- the window, and the app when forwarding
	if Enabled() then
		for _, e in ipairs(early.errors) do
			Seen("ERR " .. e.msg, Trim(e.stack or "") .. "(before WoWBridge loaded)")
		end
		for _, w in ipairs(early.warnings) do Seen("WARN " .. w) end
	end
end
