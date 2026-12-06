-- Font mailbox (v0.5): the companion -> addon channel. mail\00001.ttf .. 16384.ttf stay empty until the companion
-- writes one packet into a slot, as a font whose glyph widths carry the bytes (src/wuxianworkshop/core/mailbox.py is the
-- reference). Slots are read in order. On 1.60.1.70235 a font is cached by path until the client exits (/reload
-- included) and a failed load is not, so: an empty slot can be polled, and a slot is read once per game process.
-- mail\proc.ttf holds a stamp of the game process; when it differs from the saved one, reading starts at slot 1 again
-- (not when the saved one is "?", a stamp that could not be read, unless the stamp's process started after that: see
-- M.Tick).
-- A slot whose packet keeps failing its checks is skipped after BAD_LIMIT tries and remembered (db.mail.skipped, the
-- last SKIPPED_KEPT); the link names it in its control frames so that the companion sends the slot's records again.
-- The pool (0.10.4): the client finds files only when it starts, so the slots a game process reads are fixed then. A
-- process this addon saw start (a new stamp) reads POOL (db.mail.pool); one that started under an older WoWBridge, which
-- kept no pool (files replaced and /reload), reads LEGACY: the client did not find the slots past it. The HELLO says the
-- pool (n=) once proc.ttf is read; a WELCOME's pool= is the most the app writes (db.mail.app; none said: an older app,
-- LEGACY), and the slots left count the smaller of the two (M.Usable).
local _, ns = ...
local Font, Codec = ns.Font, ns.Codec
local byte = string.byte

local M = {}
ns.Mailbox = M
M.POOL = 16384              -- the slots of a game process that started with this addon
M.LEGACY = 4096             -- ... of one that started with an older WoWBridge, and what an older app writes
M.KINDS = { [1] = "WELCOME", [2] = "HEARTBEAT", [3] = "TEXT", [4] = "COMMAND", [5] = "PARTS", [6] = "CODE", [7] = "CALL" }

local DIR = "Interface\\AddOns\\WoWBridge\\mail\\"
local RESET_AFTER = 1.0     -- a FontString gets SetFont again this often while the slot is not readable: loading is
                            -- asynchronous, and a SetFont sooner might start the load over
local METERS = 10           -- FontStrings that take turns, so that an empty slot is still tried every 0.1 s (0.9.14;
                            -- 2 before: measured 2026-11-17 on 1.60.1.70938, a round trip 0.37 s in place of 0.8 s and
                            -- no frame lost at 60 fps; both can be changed while the link runs, M.SetCadence)
local BAD_LIMIT = 8         -- a slot whose packet keeps failing its checks is skipped after this many tries
local SKIPPED_KEPT = 8      -- skipped slots remembered for the control frames

local st                    -- { phase = "proc" | "poll" | "full", meters, lastSet, slot, t0, db, onPacket, proc, bad,
                            --   pool }

local function SlotPath(k)
	return DIR .. ("%05d.ttf"):format(k)
end

local function U16(s, i) return byte(s, i) * 256 + byte(s, i + 1) end
local function U32(s, i) return U16(s, i) * 65536 + U16(s, i + 2) end

-- a WM packet (the payload of the font's "WF" envelope): a table, or nil + reason
function M.Parse(s)
	if #s < 20 or s:sub(1, 2) ~= "WM" or byte(s, 3) ~= 1 then return nil, "head" end
	local finish = 16 + U16(s, 15)
	if #s < finish + 4 then return nil, "short" end
	local t = {}
	for i = 1, finish do t[i] = byte(s, i) end
	if Codec.CRC32(t, 1, finish) % 4294967296 ~= U32(s, finish + 1) then return nil, "crc" end
	local pkt = { slot = U32(s, 5), session = U16(s, 9), ack = U16(s, 11), records = {} }
	local i = 17
	for _ = 1, U16(s, 13) do
		if i + 2 > finish then return nil, "records" end
		local kind, len = byte(s, i), U16(s, i + 1)
		pkt.records[#pkt.records + 1] = { kind = M.KINDS[kind] or tostring(kind), data = s:sub(i + 3, i + 2 + len) }
		i = i + 3 + len
	end
	return pkt
end

-- meter i is set to slot k now (i = 1) or RESET_AFTER / METERS * (i - 1) later
local function Want(k)
	local now = GetTime()
	st.slot, st.bad = k, 0
	Font.Load(st.meters[1], SlotPath(k))
	st.lastSet[1] = now
	for i = 2, METERS do
		st.lastSet[i] = now - RESET_AFTER + RESET_AFTER / METERS * (i - 1)
	end
end

-- db: WoWBridgeDB (keeps .mail = { proc, next }); onPacket(pkt) for every packet, in slot order
function M.Start(db, onPacket)
	db.mail = db.mail or { next = 1 }
	st = { phase = "proc", meters = {}, lastSet = {}, db = db, onPacket = onPacket, t0 = GetTime() }
	for i = 1, METERS do st.meters[i] = Font.Meter() end
	Font.Load(st.meters[1], DIR .. "proc.ttf")
	st.lastSet[1] = GetTime()
end

-- meters FontStrings taking turns, each set again every resetAfter s (an empty slot is tried every resetAfter / meters s);
-- nil keeps a value. Gives the two in use. The slot being polled is asked for again at once, with the new turns.
-- resetAfter under the time a font takes to load stalls the mailbox (each SetFont starts the load over)
function M.SetCadence(meters, resetAfter)
	METERS = math.max(1, math.min(math.floor(tonumber(meters) or METERS), 16))
	RESET_AFTER = math.max(0.05, math.min(tonumber(resetAfter) or RESET_AFTER, 5))
	if st then
		for i = #st.meters + 1, METERS do st.meters[i] = Font.Meter() end
		for i = #st.meters, METERS + 1, -1 do st.meters[i], st.lastSet[i] = nil, nil end
		if st.phase == "poll" then Want(st.slot) end
	end
	return METERS, RESET_AFTER
end

function M.Next() return st and st.slot or (WoWBridgeDB and WoWBridgeDB.mail and WoWBridgeDB.mail.next) or 1 end
function M.Proc() return st and st.proc or "?" end
function M.Phase() return st and st.phase or "off" end

local function Saved()
	local db = st and st.db or WoWBridgeDB
	return db and db.mail or {}
end

-- the slots this game process reads: as found once proc.ttf is read; until then the last process's, as for M.Next
function M.Pool()
	if st and st.pool then return st.pool end
	return math.min(Saved().pool or M.LEGACY, M.POOL)
end

-- the slots both sides use: the pool, or the most the app writes (a WELCOME's pool=) when that is less
function M.Usable()
	local pool = M.Pool()
	return math.min(pool, Saved().app or pool)
end

-- a WELCOME's pool= (nil: an older app, which writes LEGACY at most); kept for this game process
function M.SetApp(n)
	if st then st.db.mail.app = math.max(1, math.floor(tonumber(n) or M.LEGACY)) end
end

-- the last n slots skipped as damaged in this game process, oldest first, as "k1,k2"; nil when none
function M.Skipped(n)
	local list = st and st.db.mail.skipped
	if not list or #list == 0 then return nil end
	local out = {}
	for i = math.max(1, #list - n + 1), #list do out[#out + 1] = list[i] end
	return table.concat(out, ",")
end

local function Skip(k)
	local list = st.db.mail.skipped or {}
	list[#list + 1] = k
	while #list > SKIPPED_KEPT do table.remove(list, 1) end
	st.db.mail.skipped = list
end

function M.Tick()
	if not st then return end
	local now = GetTime()
	if st.phase == "proc" then
		local stamp = Font.Packet(st.meters[1])
		if stamp or now - st.t0 > 5 then
			st.proc = stamp or "?"
			-- a stamp unlike the saved one: the game was restarted, every slot is unread again. One read after a stamp that
			-- could not be read ("?": no companion had written proc.ttf before the login) is taken as it is when its process
			-- ("P<pid>-<start>") started before that "?" was saved (db.mail.unknownAt): the same process, whose slots read so
			-- far sit in the client's font cache, and from slot 1 they would all come back. One that started later is a new
			-- game: from slot 1 (an app that saw it start wrote from there; the slots read before are another process's)
			-- A new process started with this addon: its pool is POOL (also when no process was ever saved: an addon is
			-- first loaded at a client's start), and the app's word on its own is to come
			local saved = st.db.mail
			if saved.proc == nil then saved.pool, saved.app = M.POOL, nil end
			if stamp and stamp ~= "?" and stamp ~= saved.proc then
				local started = tonumber(stamp:match("^P%d+%-(%d+)$"))
				if saved.proc ~= "?" or (started and saved.unknownAt and started > saved.unknownAt) then
					saved.next, saved.skipped = 1, nil
					saved.pool, saved.app = M.POOL, nil
				end
				saved.proc, saved.unknownAt = stamp, nil
			elseif not stamp or stamp == "?" then
				if saved.proc ~= "?" then
					-- ("?": proc.ttf as an app leaves it when the game exits; the slots it emptied start over at 1)
					if stamp == "?" then
						saved.next, saved.skipped = 1, nil
						saved.pool, saved.app = M.POOL, nil
					end
					saved.proc, saved.unknownAt = "?", time()
				elseif not saved.unknownAt then
					saved.unknownAt = time()
				end
			end
			st.pool = math.min(saved.pool or M.LEGACY, M.POOL)   -- none kept: the process began with an older one
			if saved.next > st.pool then         -- read to the end already (of a pool that was larger, as it was kept)
				st.phase, st.slot = "full", saved.next
				return
			end
			st.phase = "poll"
			Want(st.db.mail.next)
		elseif now - st.lastSet[1] >= RESET_AFTER then
			Font.Load(st.meters[1], DIR .. "proc.ttf")
			st.lastSet[1] = now
		end
		return
	end
	if st.phase ~= "poll" then return end
	local k = st.slot
	local low = k % 256
	for i, meter in ipairs(st.meters) do
		-- "WF" envelope (4 bytes), then "WM", version, flags, slot: until slot k has loaded, a FontString still shows an
		-- earlier font (or the stock one), so look at the slot number before reading everything; first only at its low
		-- byte (data byte 11, one glyph by the kept calibration), then at the whole head as measured afresh
		local head = Font.Peek(meter, 11) == low and Font.Head(meter, 12)
		if head and head[5] == 87 and head[6] == 77 and ((head[9] * 256 + head[10]) * 256 + head[11]) * 256 + head[12] == k then
			local s = Font.Packet(meter)
			local pkt = s and M.Parse(s)
			if pkt and pkt.slot == k then
				st.db.mail.next = k + 1
				if k + 1 <= st.pool then
					Want(k + 1)
				else                      -- all read: say slot POOL + 1, so the companion does not think the last one is lost
					st.phase, st.slot = "full", k + 1
				end
				st.onPacket(pkt)
				return
			end
			st.bad = st.bad + 1
			if st.bad >= BAD_LIMIT then   -- a damaged packet: skip it rather than stall the mailbox
				Skip(k)
				st.db.mail.next = k + 1
				if k + 1 <= st.pool then Want(k + 1) else st.phase, st.slot = "full", k + 1 end
			end
			return
		end
	end
	for i, meter in ipairs(st.meters) do
		if now - st.lastSet[i] >= RESET_AFTER then
			Font.Load(meter, SlotPath(k))
			st.lastSet[i] = now
		end
	end
end
