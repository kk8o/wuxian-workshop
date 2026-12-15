r"""Checks an addon's files before they go to the game (写完先检查): what would fail there is found here in milliseconds,
with the file and the line, together with what may be wrong.

    check(path, addons=None) -> report        a file or an addon folder (the files its .toc loads on this client)
    apply_live(report, types) / apply_seen(report, kept)   the running game's answers, now or kept (seen.py)
    syntax(path) -> None or the first syntax error ({file, line, code, message, hint})
    report = {target, addon, files, ok, errors: [finding], warnings: [...], notes: [...], unresolved: {name: [where]},
              unconfirmed: {name: [where]}, guarded: {name: [where]}, libraries}
    finding = {file, line, code, message, hint}   (file relative to the addon folder; hint: what to do, may be "")

The files are the ones the client loads: the .toc's lines for this client's game type (camelot: a line's
[AllowLoadGameType ...] and [ExcludeLoadGameType ...] conditions are met; a ## line's too; [Family] in a path is
Mainline, [Game] Camelot, another placeholder a note: "toc-placeholder"), and what their XML files load (<Script file>
and <Include file>, comments skipped). A file nothing loads here (another game version's) is not checked: a note
("not-loaded") lists them. A condition takes camelot and its family, mainline (GAME_TYPES). The .toc is the one the
client reads: <folder>_Camelot.toc, else _Mainline, else <folder>.toc, else another (find_toc; the installer's too).
Lua files are compiled by Lua 5.1 (lupa's lua51; the client runs "Lua 5.1.4"; a UTF-8 BOM in front is dropped first, as
the client does): a syntax error is an error ("syntax"), with a hint where newer Lua allows what 5.1 does not (//, goto
and ::labels::, the bitwise operators). The compiled chunk's bytecode (string.dump) gives every global it reads and
writes, with its line:
  - "missing-lib" (error): a library or function this client does not have (os, io, utf8, require, dofile, ...)
  - "lua52" (error): a library function newer than 5.1 (table.unpack, table.pack, table.move, math.tointeger, ...)
  - "event-unknown" (error): RegisterEvent / RegisterUnitEvent with a constant name the API manual does not know (the
    client raises an error); "event-restricted" (error): one the client blocks addons from (HasRestrictions)
  - "typo" (warning): a global read that neither the client (Lua and WoW's libraries, the API manual's scan of the
    running game, or without one the manual and the exe's Usage strings, the common Blizzard UI globals in UI_GLOBALS)
    nor the addon has, close to a name the client has; the others are notes ("unresolved"), which the daemon can ask the
    running game about. The addon's names: its global writes, SavedVariables, frame names from CreateFrame and XML, the
    .toc's X-oUF (an embedded oUF's global), and the same of the addons its ## Dependencies / RequiredDeps /
    OptionalDeps name when they are next to it in AddOns, with the library fields they set (string.utf8sub = ...)
  - "moved" (warning): a global this client does not have whose name a C_ namespace has (GetSpellInfo: use
    C_Spell.GetSpellInfo; the old globals went in 11.0)
  - "api-unknown" (warning): C_Namespace.Name (Enum.X, Constants.X) that the game scan, or without one the manual, does
    not have
  - "global-write" (warning): a global the addon writes that is not a SavedVariable, a SLASH_ / BINDING_ name, a frame
    name, a name starting with the addon's own (MyAddon, MyAddonDB, MyAddon_Config) or WoWBridgeNS ("forgot local?")
  - "protected" (error): a call of a protected function (the manual's list, of it PROTECTED_SURE: blocked for addons);
    a warning where it is only read, not called; the call of one of the rest of the list is a warning ("may be
    protected": the retail client blocks those in combat only, or not at all)
  - "event-global" (warning): an event's name read as a global (RegisterEvent(PLAYER_LOGIN): the quotes forgotten)
  - "xml" (error): an XML file that is not well-formed; "toc-missing" (error): a .toc line naming a missing file;
    "toc-interface" (warning): an Interface number that is not the client's; "encoding" (warning): not UTF-8
  - "args-missing" (error): a call of a manual function that leaves out a required argument (not nilable, no default:
    the client raises "bad argument"); more arguments than it takes are fine there
  - "secret" (error): the result of a function the manual says always returns secret values (SecretReturns) used where
    this client refuses one in addon code (SECRET_DOES, CONVERTS: arithmetic, < >, == against its own type, #, indexing
    a string, a table key, testing a boolean, a numeric for, math / string functions); "secret-arg" (error): passed to a
    function that takes no secret values from addon code (SecretArguments AllowedWhenUntainted or NotAllowed). A result
    passed to canaccessvalue / issecretvalue (or to an addon's own test named like isSecret) is not reported
  - "secret-unchecked" (warning): the same uses of a value that is secret only in a restricted state (combat, an
    encounter, chat lockdown …), not tested with issecretvalue / canaccessvalue first: the result of a function the
    manual marks SecretWhen… / SecretIn… (UnitGUID(unit), UnitClass; not with the constant unit "player" where the
    restriction is a unit's identity, casts or power: PLAYER_PLAIN), and an event's payload in its handler (the
    manual's SecretPayloads / SecretWhen… / SecretIn… on the event, and SECRET_PAYLOADS: what the live client gave as
    secret where the manual says nothing). == and ~= count there also against a value of unknown type (msg ==
    ERR_SOMETHING). A handler is a function whose first or second parameter is named like event (the payload follows
    it), a function given to SetScript("OnEvent") (the second parameter), or one stored under an event's name
    (frame:CHAT_MSG_SYSTEM(msg)); its event is the one an if on the event parameter selects (if event ==
    "UI_ERROR_MESSAGE" then), else every event the file registers on its frame (all must give a secret there). Past
    SECRET_WARNINGS in a report, the rest are one note ("secret-unchecked")
A name this client does not have (missing-lib, lua52, nil in the running game) is an error where nil surely fails:
called, indexed or computed with where the function always gets (the main chunk: when the file loads), or passed to a
function there; it is a warning where the read keeps it (local X = X, in a table) and nothing so uses it, only tests it
(if X then, X and X.y) or is behind a condition: addons for several game versions keep globals at the top and branch by
version (_flow). report["guarded"] has those places for the names the running game may answer (apply_live).
Without a game scan in the pack, a global only the exe's Usage strings vouch for is no finding, but report["unconfirmed"]
lists where it is read, for the running game to settle: a Usage string names some functions without their namespace
(GetGarrisonInfo is C_Garrison.GetGarrisonInfo in the game) and the login screen's too; 385 of their 866 such names are
nil in 1.60.1.70338. So does a global only its look vouches for (UI_PATTERNS: ERR_..., a name in capitals): a
misspelled global string is nil in the game.
A global the API manual does not know but the Blizzard UI defines (the "ui" pack's index, uidocs.py: TooltipDataProcessor,
PlayerFrame, a mixin) is no finding and not unresolved: a note ("blizzard-ui") says where it is defined and, for a
Blizzard addon loaded on demand, that it exists only after C_AddOns.LoadAddOn. A name the game answered before (kept in
seen.py: api_verify, an earlier live step) settles as the live step would (apply_seen; type nil: "undefined").
A name that looks like one of a Blizzard addon this client does not load (the pack's left_out, by the addon's name:
EncounterJournal, Blizzard_EncounterJournal) stays unresolved, with a note ("blizzard-left-out") that says so.
Names read from a table the addon (or one it depends on) gives functions as their globals with setfenv (oUF's tags:
_TAGS, Hex, _COLORS) are not globals: a note ("setfenv") lists them.
Files in a library folder (Libs, Lib, Libraries) are compiled and give their definitions, but only their syntax errors
are reported. Without lupa the Lua checks are skipped (a note says so).
"""
import difflib
import os
import re
import struct
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

INTERFACE = 16001

# Lua 5.1's libraries as WoW has them, and what newer Lua has that 5.1 does not
LIBS = {
    "string": {"byte", "char", "dump", "find", "format", "gfind", "gmatch", "gsub", "len", "lower", "match", "rep",
               "reverse", "sub", "upper", "join", "split", "trim"},
    "table": {"concat", "insert", "maxn", "remove", "sort", "getn", "setn", "foreach", "foreachi", "wipe"},
    "math": {"abs", "acos", "asin", "atan", "atan2", "ceil", "cos", "cosh", "deg", "exp", "floor", "fmod", "frexp", "huge",
             "ldexp", "log", "log10", "max", "min", "mod", "modf", "pi", "pow", "rad", "random", "randomseed", "sin", "sinh",
             "sqrt", "tan", "tanh"},
    "coroutine": {"create", "resume", "running", "status", "wrap", "yield", "isyieldable"},
    "bit": {"band", "bor", "bxor", "bnot", "lshift", "rshift", "arshift", "mod"},
}
NEWER = {   # (library, name) -> what to write in 5.1
    ("table", "unpack"): "unpack(t) (a global in Lua 5.1)",
    ("table", "pack"): "{ ... } and select(\"#\", ...)",
    ("table", "move"): "a loop",
    ("math", "tointeger"): "math.floor(x) (no integer type in 5.1)",
    ("math", "type"): "type(x) == \"number\"",
    ("math", "ult"): "a comparison of numbers",
    ("math", "maxinteger"): "2^53",
    ("math", "mininteger"): "-2^53",
    ("string", "pack"): "string.char / string.byte",
    ("string", "unpack"): "string.byte",
    ("string", "packsize"): "a fixed size",
}
MISSING = {  # globals the client does not have -> what to use
    "os": "the globals time(), date() and difftime() (WoW has no os library)",
    "io": "SavedVariables (addons cannot read or write files)",
    "utf8": "the string library (utf8 is Lua 5.3; WoW has strlenutf8 and strcmputf8i)",
    "require": "the .toc's file list (files run in that order and share the addon's namespace from ...)",
    "dofile": "the .toc's file list",
    "loadfile": "the .toc's file list",
    "package": "the .toc's file list",
    "module": "local tables in the addon's namespace",
    "debug": "debugstack(), debuglocals(), debugprofilestop() (WoW has no debug library)",
    "setfenv": None, "getfenv": None,    # present in 5.1: listed in BASE, not here (None: never reported)
}
BASE = {   # Lua 5.1's base functions and WoW's additions (the API manual's stdlib and globals topics)
    "assert", "collectgarbage", "error", "gcinfo", "getfenv", "getmetatable", "ipairs", "load", "loadstring", "newproxy",
    "next", "pairs", "pcall", "print", "rawequal", "rawget", "rawset", "select", "setfenv", "setmetatable", "tonumber",
    "tostring", "type", "unpack", "xpcall", "_G", "_VERSION", "string", "table", "math", "coroutine", "bit",
    "date", "time", "difftime", "debugstack", "debuglocals", "debugprofilestart", "debugprofilestop", "geterrorhandler",
    "seterrorhandler", "strsplit", "strjoin", "strconcat", "strtrim", "strlenutf8", "strcmputf8i", "tostringall", "wipe",
    "tinsert", "tremove", "getn", "format", "gsub", "strfind", "strmatch", "strsub", "strlen", "strupper", "strlower",
    "strbyte", "strchar", "strrep", "strrev", "gmatch", "floor", "ceil", "abs", "sqrt", "max", "min", "mod", "random",
    "fastrandom", "exp", "log", "log10", "frexp", "ldexp", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "deg",
    "rad", "PI", "CopyTable", "tContains", "tInvert", "tDeleteItem", "tIndexOf", "sort", "foreach", "foreachi",
    "securecall", "securecallfunction", "secureexecuterange", "issecure", "issecurevariable", "issecretvalue",
    "canaccessvalue", "hooksecurefunc", "forceinsecure", "scrub", "getprinthandler", "setprinthandler",
}
UI_GLOBALS = {   # common globals of the Blizzard UI code (not in the API manual)
    "UIParent", "WorldFrame", "GameTooltip", "ItemRefTooltip", "ShoppingTooltip1", "ShoppingTooltip2", "DEFAULT_CHAT_FRAME",
    "SELECTED_CHAT_FRAME", "SlashCmdList", "hash_SlashCmdList", "UISpecialFrames", "UIPanelWindows", "Minimap",
    "MinimapCluster", "PlayerFrame", "TargetFrame", "FocusFrame", "PartyFrame", "PetFrame", "CompactRaidFrameContainer",
    "MainMenuBar", "MainActionBar", "ObjectiveTrackerFrame", "GameMenuFrame", "CharacterFrame", "SpellBookFrame",
    "ContainerFrameContainer", "ContainerFrameCombinedBags", "StaticPopupDialogs", "StaticPopup_Show", "StaticPopup_Hide",
    "CreateFrame", "CreateFont", "CreateFromMixins", "Mixin", "CreateAndInitFromMixin", "CreateColor", "CreateVector2D",
    "CreateObjectPool", "CreateFramePool", "CreateTexturePool", "CreateFontStringPool", "CreateDataProvider",
    "CreateScrollBoxListLinearView", "ScrollUtil", "Settings", "SettingsPanel", "AddonCompartmentFrame", "EventRegistry",
    "EventUtil", "RAID_CLASS_COLORS", "CUSTOM_CLASS_COLORS", "NORMAL_FONT_COLOR", "HIGHLIGHT_FONT_COLOR", "RED_FONT_COLOR",
    "GREEN_FONT_COLOR", "WHITE_FONT_COLOR", "YELLOW_FONT_COLOR", "GRAY_FONT_COLOR", "DISABLED_FONT_COLOR",
    "ITEM_QUALITY_COLORS", "BackdropTemplateMixin", "BACKDROP_TOOLTIP_16_16_5555", "Enum", "Constants", "SOUNDKIT",
    "NUM_BAG_SLOTS", "NUM_BANKBAGSLOTS", "NUM_CHAT_WINDOWS", "MAX_PARTY_MEMBERS", "MAX_RAID_MEMBERS", "ReloadUI",
    "InCombatLockdown", "GetTime", "GetLocale", "PlaySound", "PlaySoundFile", "GetCursorPosition", "IsShiftKeyDown",
    "IsControlKeyDown", "IsAltKeyDown", "C_Timer", "GetMouseFoci", "EnumerateFrames", "GetBuildInfo", "GetFramerate",
    "ChatFrame_AddMessageEventFilter", "ChatFrame_RemoveMessageEventFilter", "ChatFrame_OpenChat", "ShowUIPanel",
    "HideUIPanel", "ToggleFrame", "GameTooltip_SetDefaultAnchor", "SecondsToTime", "FormatLargeNumber", "GetMoneyString",
    "GetCoinTextureString", "BreakUpLargeNumbers", "AbbreviateLargeNumbers", "WOW_PROJECT_ID", "WOW_PROJECT_MAINLINE",
    "LE_EXPANSION_LEVEL_CURRENT", "UnitPopupSharedUtil", "Menu", "MenuUtil", "WoWBridgeNS", "WoWBridge",
    "GetCVar", "SetCVar", "GetCVarBool", "GetCVarDefault",
}
UI_PATTERNS = re.compile(r"^(ChatFrame\d+\w*|GameFont\w+|SystemFont\w+|NumberFont\w+|ChatFont\w+|Tooltip_\w+|\w+_FONT_COLOR"
                         r"|\w+Mixin|\w+Util|SLASH_\w+|BINDING_\w+|ERR_\w+|LE_\w+|ITEM_\w+|SPELL_\w+|[A-Z][A-Z0-9_]{3,})$")
ALLOWED_WRITES = re.compile(r"^(SLASH_\w+|BINDING_(HEADER|NAME|CATEGORY)_\w+|WoWBridgeNS)$")
# globals the platform's own addons share (WoWBridge's and WuxianKit's Palette.lua: _G.WuxianPalette): theirs to
# write, another addon's write of one is still a mistake
PLATFORM_WRITES = {"WoWBridge": {"WuxianPalette"}, "WuxianKit": {"WuxianPalette"}}
LIBRARY_DIRS = {"libs", "lib", "libraries", "library"}
GAME_TYPE = "camelot"           # this client's game type in the .toc's load conditions (the API manual's toc topic)
# the names a load condition takes for this client: its game type and its family (retail's), as the client reads them
# (scripts/build_ui_pack.py, checked in the game: [AllowLoadGameType mainline] lines are loaded here)
GAME_TYPES = {GAME_TYPE, "mainline"}
CONDITIONS = re.compile(r"\s*((?:\[\s*(?:Allow|Exclude)Load\w*[^\[\]]*\]\s*)+)$", re.I)   # at the end of a .toc line
CONDITION = re.compile(r"\[\s*((?:Allow|Exclude)Load\w*)\s*([^\[\]]*)\]", re.I)
# a .toc path's placeholders as this client fills them in (the folders mainline\ and camelot\: scripts/build_ui_pack.py,
# checked in the game); another [placeholder] is not judged here
PATH_TOKENS = {"[family]": "Mainline", "[game]": "Camelot"}
PATH_TOKEN = re.compile(r"\[[A-Za-z]+\]")
# of the API manual's protected list (read from the exe, not tried there), the ones blocked for addons at all times on
# the retail client: a call is an error. The others (BuyMerchantItem, SetView, PickupContainerItem, RunScript ...) are
# blocked there in combat only, or not at all: a call is a warning, for try to settle
PROTECTED_SURE = {
    "AssistUnit", "AttackTarget", "CameraOrSelectOrMoveStart", "CancelShapeshiftForm", "CastPetAction",
    "CastShapeshiftForm", "CastSpellByID", "CastSpellByName", "ClearTarget", "FocusUnit", "InteractUnit",
    "JumpOrAscendStart", "MoveForwardStart", "PetAttack", "PetFollow", "RunMacro", "RunMacroText", "SpellStopCasting",
    "StartAttack", "StopAttack", "TargetNearestEnemy", "TargetUnit", "ToggleRun", "TurnLeftStart", "UseAction",
    "UseInventoryItem", "UseQuestLogSpecialItem",
}
DEPENDENCIES = {"dependencies", "requireddeps", "optionaldeps"}      # and any other ## Dep... (the client's rule)
ENV_NAME = re.compile(r"env(ironment)?$", re.I)     # a table functions get as their globals: _ENV, Env, env, configEnv
BLIZZARD_NOTES = 20               # "blizzard-ui" notes one by one; the rest in one
GUARDED_TYPO = "a warning only because it is behind a condition here"   # a guarded name the client has a near one of
GUARDED_HINT = ("kept in a local (local X = X), tested or behind a condition here: nothing uses it unconditionally; "
                "fine if only the code for other game versions needs it")
PATTERN_HINT = "a typo, or a global string or constant this client does not have"
LIVE_CODES = ("typo", "api-unknown", "moved", "event-global")     # warnings about a name the running game settles
UNCONFIRMED_HINT = ("an exe Usage string names it, but the game has no such global: look for it in a C_ namespace "
                    "(api_search it), or it is the login screen's")
RK = 0x100                      # an instruction's B or C operand from 256 up is a constant
OP_NAMES = ("MOVE", "LOADK", "LOADBOOL", "LOADNIL", "GETUPVAL", "GETGLOBAL", "GETTABLE", "SETGLOBAL", "SETUPVAL",
            "SETTABLE", "NEWTABLE", "SELF", "ADD", "SUB", "MUL", "DIV", "MOD", "POW", "UNM", "NOT", "LEN", "CONCAT",
            "JMP", "EQ", "LT", "LE", "TEST", "TESTSET", "CALL", "TAILCALL", "RETURN", "FORLOOP", "FORPREP", "TFORLOOP",
            "SETLIST", "CLOSE", "CLOSURE", "VARARG")
OP = {name: i for i, name in enumerate(OP_NAMES)}
NO_TARGET = {OP[n] for n in ("SETGLOBAL", "SETUPVAL", "SETTABLE", "EQ", "LT", "LE", "TEST", "JMP", "RETURN", "SETLIST",
                             "CLOSE", "TAILCALL")}            # instructions that do not write R(A)
FAILS_ON_NIL = {OP[n] for n in ("ADD", "SUB", "MUL", "DIV", "MOD", "POW", "LT", "LE")}   # nil as RK(B) or RK(C)
ARITH = {OP[n] for n in ("ADD", "SUB", "MUL", "DIV", "MOD", "POW")}
REGISTERS = ("RegisterEvent", "RegisterUnitEvent")
GUARDS = {"canaccessvalue", "canaccessallvalues", "issecretvalue", "hasanysecretvalues", "canaccesstable",
          "issecrettable"}              # a value passed to one of these is tested before it is used: no secret findings
GUARD_NAME = re.compile(r"secret|access", re.I)     # an addon's own test (local isSecret = issecretvalue or …, IsSecret)
# what this client refuses to do with a secret value in addon code (tried in 1.60.1.70338), by the value's Lua type; ".."
# string.format, tostring, tonumber, type, storing it in a table and testing a secret number or string are fine
SECRET_DOES = {
    "arith": ("arithmetic on it", {"number", "string", "curve"}),
    "order": ("comparing it with < or >", {"number", "string", "curve"}),
    "eq": ("comparing it with == or ~= to a value of its type", {"number", "string", "boolean", "curve"}),
    "len": ("taking its length (#)", {"string"}),
    "index": ("indexing it (s:upper(), s.x)", {"string"}),
    "key": ("using it as a table key", {"number", "string", "boolean"}),
    "test": ("testing it (if, and, or, not)", {"boolean"}),
    "for": ("a numeric for over it", {"number", "curve"}),
}
INPUT_SECRECY = {"SecretWhenCurveSecret", "SecretWhenLuaTableHasSecretKeys", "SecretWhenNumericFormatterSecret",
                 "SecretWhenAnchoringSecret"}      # secret only when what it is given is: says nothing of the game's state
LUA_TYPES = {"number": "number", "luaIndex": "number", "fileID": "number", "bool": "boolean", "string": "string",
             "cstring": "string", "WOWGUID": "string",
             "LuaCurveEvaluatedResult": "curve"}  # a number, or with a color curve a color table (not secret itself)
_MATH = ("abs", "acos", "asin", "atan", "atan2", "ceil", "cos", "cosh", "deg", "exp", "floor", "fmod", "frexp", "ldexp",
         "log", "log10", "max", "min", "mod", "modf", "pow", "rad", "random", "randomseed", "sin", "sinh", "sqrt", "tan",
         "tanh")
_STRING = ("byte", "char", "find", "gfind", "gmatch", "gsub", "len", "lower", "match", "rep", "reverse", "sub", "upper",
           "split")
CONVERTS = {    # Lua functions that turn their arguments into numbers or strings: a secret one fails there (not
                # string.format, strjoin, tostring: they take it); -> what they do
    **{f"math.{n}": "a number conversion" for n in _MATH}, **{f"bit.{n}": "a number conversion" for n in LIBS["bit"]},
    **{n: "a number conversion" for n in ("abs", "acos", "asin", "atan", "atan2", "ceil", "cos", "deg", "exp", "floor",
                                          "frexp", "ldexp", "log", "log10", "max", "min", "mod", "rad", "random",
                                          "fastrandom", "sin", "sqrt", "tan", "select")},
    **{f"string.{n}": "a string conversion" for n in _STRING},
    **{n: "a string conversion" for n in ("strbyte", "strchar", "strfind", "gmatch", "gsub", "strlen", "strlower",
                                          "strmatch", "strrep", "strrev", "strsub", "strupper", "strsplit")},
}
CONVERT_ARGS = {"select": {0}}  # only these arguments (from 0) are converted: select(n, ...) passes the rest on
TAKES_SECRETS = GUARDS | {"scrub", "secretwrap"}    # the manual says AllowedWhenUntainted, the client takes them anyway
# a unit's restrictions taken as plain for the addon's own character: a function's result with the constant unit "player"
# first (UnitGUID("player"): seen plain in the live client; the casts and the power by the same reading), an event's
# payload when the file registers the event only with RegisterUnitEvent(event, "player"). Not health, stats, auras or
# threat: those of the player are secret in combat too
PLAYER_PLAIN = {"SecretWhenUnitIdentityRestricted", "SecretWhenUnitNameIdentityRestricted",
                "SecretWhenUnitSpellCastRestricted", "SecretWhenUnitPowerRestricted", "SecretWhenUnitPowerMaxRestricted"}
SECRET_WARNINGS = 20            # "secret-unchecked" warnings one by one in a report; the rest in a note
# event payloads the live client gave as secret values where the API manual says nothing (the manual's own flags on an
# event come first): event -> (the payload's indexes from 0, why). UI_ERROR_MESSAGE's message: an addon's
# `if msg == TRANSFER_ABORT_TOO_MANY_INSTANCES` raised "attempt to compare local 'msg' (a secret string value …)" in
# 1.60.1 (12-05); its errorType was not seen so
SECRET_PAYLOADS = {"UI_ERROR_MESSAGE": ((1,), "seen secret in the live client")}
# a CHAT_MSG_* event the manual does not mark (CHAT_MSG_LOOT, CHAT_MSG_MONEY …): its text (payload 1) like the marked
# ones' (SecretInChatMessagingLockdown: CHAT_MSG_SYSTEM's text was secret in the same addon); not the addon channel,
# whose prefix addons compare to read it and which nothing showed secret
CHAT_TEXT_WHY = "chat text: seen secret in the live client"
CHAT_PLAIN = {"CHAT_MSG_ADDON", "CHAT_MSG_ADDON_LOGGED"}
EVENT_PARAM = re.compile(r"^(event|evt|ev|eventname|event_name)$", re.I)   # an event handler's parameter (1st or 2nd)
EVENT_NAME = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$")     # a handler stored under an event's name
EVENTS, NOT_EVENTS = -1, -2     # _flow's state: the events a handler may / does not handle here (keys beside registers)
SECRET_UNCHECKED_HINT = ("in a restricted state (combat, an encounter, chat lockdown …) it is a secret value: test it "
                         "first, if issecretvalue and issecretvalue(v) then return end (or canaccessvalue(v)); to show "
                         "it, hand it as it is to FontString:SetText or SetFormattedText, which take secret values")
SYNTAX_HINTS = (    # (a part of 5.1's error, the source text near it) -> hint
    ("'/'", "//", "Lua 5.1 has no integer division (//): use math.floor(a / b)"),
    ("'goto'", "goto", "Lua 5.1 has no goto: use a flag, break, or an early return (a 'continue' can be an if around the "
                       "loop's body)"),
    ("'continue'", "goto", "Lua 5.1 has no goto: use a flag, break, or an early return"),
    ("':'", "::", "Lua 5.1 has no ::labels:: (goto is Lua 5.2)"),
    ("'&'", "&", "Lua 5.1 has no bitwise operators: bit.band(a, b)"),
    ("'|'", "|", "Lua 5.1 has no bitwise operators: bit.bor(a, b)"),
    ("'~'", "~", "Lua 5.1 has no ~ (bitwise not/xor): bit.bnot(a), bit.bxor(a, b); not-equal is ~="),
    ("'<'", "<<", "Lua 5.1 has no shift operators: bit.lshift(a, n)"),
    ("'>'", ">>", "Lua 5.1 has no shift operators: bit.rshift(a, n)"),
)


class LintError(Exception):
    pass


# --- Lua 5.1 bytecode (string.dump) -----------------------------------------------------------------------------

class _Reader:
    def __init__(self, data):
        self.d, self.i = data, 0
        if data[:5] != b"\x1bLua\x51":
            raise LintError("not Lua 5.1 bytecode")
        fmt, little, self.int_size, self.size_size, ins_size, num_size, integral = data[5:12]
        if fmt != 0 or ins_size != 4 or num_size != 8 or integral != 0:
            raise LintError("unexpected Lua 5.1 bytecode format")
        self.e = "<" if little else ">"
        self.i = 12

    def take(self, n):
        b = self.d[self.i:self.i + n]
        self.i += n
        return b

    def byte(self):
        self.i += 1
        return self.d[self.i - 1]

    def int(self):
        return int.from_bytes(self.take(self.int_size), "little" if self.e == "<" else "big", signed=True)

    def size(self):
        return int.from_bytes(self.take(self.size_size), "little" if self.e == "<" else "big")

    def string(self):
        n = self.size()
        return self.take(n)[:-1].decode("utf-8", "replace") if n else None

    def function(self):
        f = dict(source=self.string(), line=self.int(), last=self.int())
        f["nups"], f["nparams"], f["vararg"], f["maxstack"] = self.take(4)
        n = self.int()
        f["code"] = list(struct.unpack(f"{self.e}{n}I", self.take(4 * n)))
        consts = []
        for _ in range(self.int()):
            t = self.byte()
            if t == 0:
                consts.append(None)
            elif t == 1:
                consts.append(bool(self.byte()))
            elif t == 3:
                consts.append(struct.unpack(f"{self.e}d", self.take(8))[0])
            elif t == 4:
                consts.append(self.string())
            else:
                raise LintError(f"unknown constant type {t}")
        f["consts"] = consts
        f["protos"] = [self.function() for _ in range(self.int())]
        f["lines"] = [self.int() for _ in range(self.int())]
        f["locals"] = [(self.string(), self.int(), self.int()) for _ in range(self.int())]   # (name, startpc, endpc)
        f["upnames"] = [self.string() for _ in range(self.int())]
        return f


def parse_dump(data):
    """the main function of a Lua 5.1 string.dump, with its nested functions"""
    return _Reader(bytes(data)).function()


def scan(fn):
    """what a compiled chunk does with globals: {reads: [(name, line)], writes: [(name, line)], fields: [(global, field,
    line)], events: [(method, event, line)], frames: [(name, line)]} over the function and every nested one, and what
    the values read become (_flow: guarded, called, defines, fdefines, env)"""
    out = dict(reads=[], writes=[], fields=[], events=[], frames=[])

    def walk(f):
        K, lines = f["consts"], f["lines"]
        reg = {}                     # register -> ("g", global name) | ("call", what, base) while it is known
        pending = {}                 # call base register -> (what, first argument register)
        for pc, ins in enumerate(f["code"]):
            op, a = ins & 0x3F, (ins >> 6) & 0xFF
            b, c, bx = (ins >> 23) & 0x1FF, (ins >> 14) & 0x1FF, ins >> 14
            line = lines[pc] if pc < len(lines) else 0
            if op == OP["GETGLOBAL"]:
                name = K[bx]
                out["reads"].append((name, line))
                reg[a] = ("g", name)
                if name == "CreateFrame":
                    pending[a] = ("CreateFrame", a + 2)            # CreateFrame(type, name, ...)
                continue
            if op == OP["SETGLOBAL"]:
                out["writes"].append((K[bx], line))
                continue
            if op == OP["GETTABLE"] and reg.get(b, ("",))[0] == "g" and c & 0x100 and isinstance(K[c & 0xFF], str):
                base, field = reg[b][1], K[c & 0xFF]
                if base == "_G":
                    out["reads"].append((field, line))
                else:
                    out["fields"].append((base, field, line))
                reg[a] = ("g", f"{base}.{field}") if base != "_G" else ("g", field)
                continue
            if op == OP["SETTABLE"] and reg.get(a, ("",))[0] == "g" and reg[a][1] == "_G" and b & 0x100 \
                    and isinstance(K[b & 0xFF], str):
                out["writes"].append((K[b & 0xFF], line))
                continue
            if op == OP["SELF"] and c & 0x100 and K[c & 0xFF] in REGISTERS:
                pending[a] = (K[c & 0xFF], a + 2)                  # obj:RegisterEvent(event): self in a + 1
                reg.pop(a, None)
                reg.pop(a + 1, None)
                continue
            if op == OP["LOADK"] and isinstance(K[bx], str):
                for base, (what, arg) in list(pending.items()):
                    if a == arg:
                        if what == "CreateFrame":
                            out["frames"].append((K[bx], line))
                        else:
                            out["events"].append((what, K[bx], line))
            if op in (OP["CALL"], OP["TAILCALL"]):
                pending.pop(a, None)
                for r in [r for r in reg if r >= a]:
                    del reg[r]
                continue
            if op == OP["CLOSURE"]:
                walk(f["protos"][bx])
            if op not in NO_TARGET:
                reg.pop(a, None)
            if op == OP["JMP"] or op in (OP["FORLOOP"], OP["FORPREP"], OP["TFORLOOP"]):
                reg.clear()                                        # the flow joins: what a register holds is unknown
                pending.clear()
    walk(fn)
    out.update(_flow(fn))
    return out


# --- what the values read from globals become ------------------------------------------------------------------------

def _sbx(ins):
    return (ins >> 14) - 131071


def _next_pcs(f):
    """per instruction, where the flow goes next (len(code): the function returns); None for the lines after a CLOSURE
    that name its upvalues (they do not run)"""
    code = f["code"]
    n = len(code)
    out = [None] * n
    pc = 0
    while pc < n:
        ins = code[pc]
        op = ins & 0x3F
        if op == OP["CLOSURE"]:
            ups = f["protos"][ins >> 14]["nups"]
            out[pc] = [min(pc + 1 + ups, n)]
            pc += 1 + ups
            continue
        if op in (OP["JMP"], OP["FORPREP"]):
            to = [pc + 1 + _sbx(ins)]
        elif op == OP["FORLOOP"]:
            to = [pc + 1, pc + 1 + _sbx(ins)]
        elif op in (OP["EQ"], OP["LT"], OP["LE"], OP["TEST"], OP["TESTSET"], OP["TFORLOOP"]):
            to = [pc + 1, pc + 2]                          # these skip the next instruction (a JMP) or not
        elif op == OP["LOADBOOL"] and (ins >> 14) & 0x1FF:
            to = [pc + 2]
        elif op == OP["RETURN"]:
            to = [n]
        else:
            to = [pc + 1]
        out[pc] = [min(max(t, 0), n) for t in to]
        pc += 1
    return out


def _always(nxt):
    """the instructions that run every time the function does: on every way from its start to its end (no condition,
    loop or early return before them can skip them)"""
    n = len(nxt)
    starts = {0}
    for pc, to in enumerate(nxt):
        if to is not None and to != [pc + 1]:
            starts.update(t for t in to if t < n)
            if pc + 1 < n:
                starts.add(pc + 1)
    starts = sorted(starts)
    block = {s: i for i, s in enumerate(starts)}
    m = len(starts)
    ends = starts[1:] + [n]
    succ = [[block[t] if t < n else m for t in nxt[e - 1]] if nxt[e - 1] is not None else [] for e in ends]
    full = (1 << (m + 1)) - 1
    post = [full] * m + [1 << m]              # per block, the blocks on every way from it to the end (m: the end)
    changed = True
    while changed:
        changed = False
        for i in range(m - 1, -1, -1):
            acc = full if succ[i] else 0
            for t in succ[i]:
                acc &= post[t]
            acc |= 1 << i
            if acc != post[i]:
                post[i], changed = acc, True
    return {pc for i in range(m) if post[0] >> i & 1 for pc in range(starts[i], ends[i])}


def _registers(f, nxt):
    """(the local variables [(name, startpc, endpc, register)], register -> the instructions that write it)"""
    locs = []
    for name, start, end in f["locals"]:              # the n-th local active where it starts is register n - 1; one
        locs.append((name or "", start, end,           # declared as a block ends starts where the others end
                     sum(1 for _, s, e, _r in locs if s <= start < e or (start == end and s <= start == e))))
    written = {}
    for pc, ins in enumerate(f["code"]):
        if nxt[pc] is None:
            continue
        op, a = ins & 0x3F, (ins >> 6) & 0xFF
        b, c = (ins >> 23) & 0x1FF, (ins >> 14) & 0x1FF
        if op == OP["LOADNIL"]:
            regs = range(a, b + 1)
        elif op == OP["CALL"]:
            regs = range(a, a + c - 1 if c else f["maxstack"])
        elif op == OP["VARARG"]:
            regs = range(a, a + b - 1 if b else f["maxstack"])
        elif op == OP["TFORLOOP"]:
            regs = range(a + 2, a + 3 + c)
        elif op == OP["FORLOOP"]:
            regs = (a, a + 3)
        elif op == OP["SELF"]:
            regs = (a, a + 1)
        elif op in NO_TARGET:
            regs = ()
        else:
            regs = (a,)
        for r in regs:
            written.setdefault(r, []).append(pc)
    return locs, written


def _upvalues_set(p, memo):
    """the upvalues a function (or one inside it) assigns"""
    if id(p) not in memo:
        memo[id(p)] = out = set()
        code, pc = p["code"], 0
        while pc < len(code):
            ins = code[pc]
            if ins & 0x3F == OP["SETUPVAL"]:
                out.add((ins >> 23) & 0x1FF)
            elif ins & 0x3F == OP["CLOSURE"]:
                q = p["protos"][ins >> 14]
                inner = _upvalues_set(q, memo)
                for j in range(q["nups"]):
                    line = code[pc + 1 + j]
                    if line & 0x3F == OP["GETUPVAL"] and j in inner:
                        out.add((line >> 23) & 0x1FF)
                pc += 1 + q["nups"]
                continue
            pc += 1
    return memo[id(p)]


def _merge(states):
    """where ways join: a register keeps what every way agrees it may hold; a call's result on one way and anything
    else on another keep only the call's result (which the reads of globals do not see: as if it were not known), an
    event's payload too; the events a handler may handle (EVENTS): those of every way, the events it does not
    (NOT_EVENTS): those of all ways"""
    if len(states) == 1:
        return dict(states[0])
    keys = set(states[0]).intersection(*states[1:])
    out = {}
    for r in keys:
        if r == NOT_EVENTS:
            out[r] = frozenset.intersection(*(s[r] for s in states))
            continue
        v = frozenset().union(*(s[r] for s in states))
        if r == EVENTS:
            out[r] = v
            continue
        calls = frozenset(o for o in v if o[0] in ("c", "p"))
        out[r] = calls if calls else v
    return out


def _flow(main):
    """follows the values a chunk reads from globals through registers, locals and upvalues: {guarded: {(name, line)}:
    reads where a nil value does not surely fail (see below), called: {(name, line)}: reads whose value is called (in
    that function, or in one the local it is kept in is an upvalue of), defines: global names it sets (also through
    local _G = _G, and _G[NAME] with NAME a local constant), fdefines: {(global, field)} it sets (string.utf8sub = ...),
    env: the keys it puts in a table named like a function environment (_ENV, Env: setfenv's tables), calls: [(the name
    of the global or global.field called or None, line, the number of arguments or None when it ends in ... or a call)],
    uses: [(kind, call, result, line, extra)]: a call's result (index from 0) where the client refuses a secret value
    (SECRET_DOES's kinds; "eq": extra = the other side: ("k", Lua type) or ("c", ((call, result), ...)) or None; "arg":
    extra = (the called name or None, the argument's index)), checked: the calls whose results go to a test of secrecy
    (GUARDS, or a function named like one: GUARD_NAME, local isSecret = issecretvalue or …), firstarg: {call: its first
    argument when a string constant}, params: [{fixed: the event a handler is stored under or None, index: the
    payload's index from 0, name}]: the event payloads handlers get, puses: [(kind, param, line, extra, the events the
    handler may handle there or None, those it does not or None)] like uses, pchecked: the params a test of secrecy
    gets, registers: [(the object's name, event, the units)] obj:RegisterEvent("EVENT") and
    obj:RegisterUnitEvent("EVENT", "unit", …)}. A local set from issecretvalue (local isS = issecretvalue or …) is a
    test of secrecy under its name.
    A read of nil surely fails when its value is called, indexed, computed with or used as a key where the function
    always gets (no condition, loop or early return before it; the main chunk: when the file loads), directly or from a
    local of that function; or when the read always runs and its value is passed to a function or returned without
    being kept. Kept in a local (local X = X), a table or a global, only tested (if X then, X and X.y) or behind a
    condition: guarded.
    A register holds a set of origins: ("s", read) a value read in this function, ("u", read) one through an upvalue,
    ("k", text) a string constant, ("t", key) a table built here, ("e",) a table named like an environment, ("c", call,
    result) a call's result, ("n", number) a number constant, ("p", param) an event's payload, ("v",) a handler's event
    name. Beside the registers a state has EVENTS / NOT_EVENTS: the events (by name) an if on the event name selects"""
    sites = []                   # per read: [name, line, base read, kept, fails, called, always runs, goes on]
    ctor = {}                    # a table built by NEWTABLE -> the keys set on it
    out = dict(defines=set(), fdefines=set(), env=set(), calls=[], uses=[], checked=set(), firstarg={}, params=[],
               puses=[], pchecked=set(), registers=[])
    memo = {}
    pids = {}                    # (a handler, a payload's index) -> its index in out["params"]
    handlers = {}                # a handler (id) -> (the event it is stored under or None, the object it is a script of)
    aliases = set()              # the names of locals set from a test of secrecy (local isS = issecretvalue or …)
    now = [None, None]           # the events the instruction followed may (EVENTS) and does not (NOT_EVENTS) handle

    def pid(h, i, name):
        if (h, i) not in pids:
            pids[h, i] = len(out["params"])
            out["params"].append(dict(fixed=handlers[h][0], obj=handlers[h][1], index=i, name=name, h=h))
        return pids[h, i]

    def name_of(v):
        """the global (or global.field) a called value is, or None"""
        if not v or any(o[0] not in ("s", "u") for o in v):
            return None
        names = {sites[o[1]][0] for o in v}
        return names.pop() if len(names) == 1 else None

    def touch(kind, v, line, extra=None):
        """v is used where the client refuses a secret value: noted for the calls it may be the result of"""
        for o in v or ():
            if o[0] == "c":
                out["uses"].append((kind, o[1], o[2], line, extra))
            elif o[0] == "p":
                out["puses"].append((kind, o[1], line, extra, now[0], now[1]))

    def side(st, x, K):
        """an operand of EQ as the other side of a comparison: ("k", Lua type), ("c", results) or None"""
        if x & RK:
            k = K[x & 0xFF]
            return ("k", "nil" if k is None else "boolean" if isinstance(k, bool) else
                    "string" if isinstance(k, str) else "number")
        got = tuple((o[1], o[2]) for o in st.get(x, ()) if o[0] == "c")
        return ("c", got) if got else None

    def site(name, line, sure, base=None):
        sites.append([name, line, base, False, False, False, sure, False])
        return len(sites) - 1

    def keep(i):
        while i is not None and not sites[i][3]:
            sites[i][3] = True
            i = sites[i][2]

    def use(v, sure, call=False):
        """v is called, indexed or computed with: nil fails there"""
        for o in v or ():
            if call and o[0] in ("s", "u"):
                sites[o[1]][5] = True
        if sure and v and len(v) == 1:
            (o,) = v
            if o[0] == "s":
                sites[o[1]][4] = True

    def goes_on(v):
        """v is passed to a function or returned as it is"""
        for o in v or ():
            if o[0] == "s":
                sites[o[1]][7] = True

    def kept_in(v):
        """v is kept in a table, a global or an upvalue (as in a local: nil leaves it empty)"""
        for o in v or ():
            if o[0] == "s":
                keep(o[1])

    def field(v, key, line, sure):
        """what reading v[key] gives"""
        got = set()
        g = [o for o in v or () if o[0] in ("s", "u")]
        names = {sites[o[1]][0] for o in g}
        if len(names) == 1:
            kind = "s" if all(o[0] == "s" for o in g) else "u"
            name = names.pop()
            got.add((kind, site(key, line, sure) if name == "_G" else site(f"{name}.{key}", line, sure, g[0][1])))
        if ENV_NAME.search(key):
            got.add(("e",))
        return frozenset(got) or None

    def walk(f, upv, how=None, ev=(None, None)):
        """how: ("key", NAME) a function stored under an event's name, ("onevent", the object's name or None) one given
        to obj:SetScript("OnEvent");
        ev: what the function that makes it knows of the events (EVENTS, NOT_EVENTS)"""
        code, K, lines = f["code"], f["consts"], f["lines"]
        n = len(code)
        nxt = _next_pcs(f)
        always = _always(nxt)
        locs, written = _registers(f, nxt)
        reassigned = {}                          # register -> the closures that capture it and assign it
        for pc, ins in enumerate(code):
            if ins & 0x3F == OP["CLOSURE"] and nxt[pc] is not None:
                q = f["protos"][ins >> 14]
                inner = _upvalues_set(q, memo)
                for j in range(q["nups"]):
                    line = code[pc + 1 + j]
                    if line & 0x3F == OP["MOVE"] and j in inner:
                        reassigned.setdefault((line >> 23) & 0x1FF, []).append(pc)
        stable = [not any(s <= pc < e for pc in written.get(r, []) + reassigned.get(r, [])) for _, s, e, r in locs]
        for name, s, _e, r in locs:              # local isS = issecretvalue or function() return false end
            if any(code[pc] & 0x3F == OP["GETGLOBAL"] and (code[pc] >> 6) & 0xFF == r and K[code[pc] >> 14] in GUARDS
                   and not any(code[q] & 0x3F == OP["CALL"] and (code[q] >> 6) & 0xFF <= r for q in range(pc, s))
                   for pc in range(max(s - 6, 0), s)):
                aliases.add(name)
        begins = {}
        for i, (_, s, _e, _r) in enumerate(locs):
            begins.setdefault(s, []).append(i)
        heads = {t for pc, to in enumerate(nxt) if to for t in to if t <= pc}       # loops start here
        env_locals = [(s, e, r) for name, s, e, r in locs if ENV_NAME.search(name)]
        start_value = {}                         # a stable local -> what it holds (from where it starts)
        incoming = {}                            # pc -> the states jumps bring there
        state, falls = {key: v for key, v in zip((EVENTS, NOT_EVENTS), ev) if v is not None}, True
        # an event handler: its parameters after the event's name (and its ...) are the event's payload
        params = [nm or "" for nm, _s, _e in f["locals"][:f.get("nparams", 0)]]
        k_ev = next((i for i, nm in enumerate(params[:2]) if EVENT_PARAM.match(nm)), None)
        fixed = how[1] if how and how[0] == "key" else None
        if k_ev is None and how and how[0] == "onevent" and len(params) >= 2:
            k_ev = 1                             # SetScript("OnEvent", function(self, event, ...)): by its place
        pfirst = None                            # the first parameter that is payload (None: not a handler)
        if fixed:
            pfirst = k_ev + 1 if k_ev is not None else 1 if params[:1] == ["self"] else 0
            state = {EVENTS: frozenset([fixed])}
        elif k_ev is not None:
            pfirst = k_ev + 1
            state = {k_ev: frozenset([("v",)])}
        if pfirst is not None:
            handlers[id(f)] = (fixed, how[1] if how and how[0] == "onevent" else None)
            for j in range(pfirst, len(params)):
                state[j] = frozenset([("p", pid(id(f), j - pfirst, params[j]))])
        vbase = len(params) - pfirst if pfirst is not None and f.get("vararg", 0) & 2 else None
        scripts = {}                             # obj:SetScript( / HookScript( base register -> [obj's name, "OnEvent"
                                                 # its first argument]; obj:RegisterEvent( / RegisterUnitEvent( -> [obj's
                                                 # name, None, the event, the units]
        label = {}                               # register -> the name of the global, upvalue or local it was read from
        local_names = {}                         # register -> [(startpc, endpc, name)] of the locals kept in it
        for name, s, e, r in locs:
            local_names.setdefault(r, []).append((s, e, name))

        def put(st, r, v):
            if v:
                st[r] = v
            else:
                st.pop(r, None)

        def from_up(st, r):                      # the registers from r up (B = 0: up to the top)
            return [st[x] for x in sorted(st) if x >= r]

        def narrow(st, split, skips):
            """what a way out of an if on the event's name knows of the events: EQ skips the next instruction (its
            JMP) when the names are equal for A = 0, when they differ for A = 1"""
            if split is not None:
                eq_a, name = split
                if skips == (eq_a == 0):
                    st[EVENTS] = frozenset([name])
                    st.pop(NOT_EVENTS, None)
                elif EVENTS in st:
                    st[EVENTS] = st[EVENTS] - {name}
                else:
                    st[NOT_EVENTS] = st.get(NOT_EVENTS, frozenset()) | {name}
            return st

        for pc in range(n):
            if nxt[pc] is None:
                continue
            ways = incoming.pop(pc, [])
            if falls:
                ways.append(state)
            st = _merge(ways) if ways else {}
            ins = code[pc]
            op, a = ins & 0x3F, (ins >> 6) & 0xFF
            b, c, bx = (ins >> 23) & 0x1FF, (ins >> 14) & 0x1FF, ins >> 14
            line = lines[pc] if pc < len(lines) else 0
            for i in begins.get(pc, ()):         # locals that start here hold what their register holds
                name, _, _, r = locs[i]
                v = st.get(r)
                if stable[i] and v:
                    start_value[i] = v
                if v and not name.startswith("(") and not (op == OP["CLOSURE"] and a == r):
                    for o in v:
                        if o[0] == "s":
                            keep(o[1])
                        elif o[0] == "t" and ENV_NAME.search(name):
                            out["env"] |= ctor[o[1]]
            if pc in heads:                      # a loop comes back here: only the stable locals are known
                kept = {key: st[key] for key in (EVENTS, NOT_EVENTS) if key in st}    # and the event's name
                st = {locs[i][3]: v for i, v in start_value.items() if locs[i][1] <= pc < locs[i][2]}
                st.update(kept)
            now[0], now[1] = st.get(EVENTS), st.get(NOT_EVENTS)
            sure = pc in always
            follow = pc + 1
            split = None                         # an if on the event's name: (EQ's A, the name)
            if op == OP["MOVE"]:
                put(st, a, st.get(b))
            elif op == OP["LOADK"]:
                put(st, a, frozenset([("k", K[bx])]) if isinstance(K[bx], str) else
                    frozenset([("n", K[bx])]) if isinstance(K[bx], float) else None)
                if a - 2 in scripts and isinstance(K[bx], str):
                    if scripts[a - 2][1] is None:
                        scripts[a - 2][2] = K[bx]
                    elif K[bx] == "OnEvent":
                        scripts[a - 2][1] = True
                for base, (_obj, mode, event, units) in scripts.items():   # RegisterUnitEvent(event, "player")
                    if mode is None and event and a >= base + 3 and isinstance(K[bx], str):
                        units.append(K[bx])
            elif op == OP["LOADNIL"]:
                for r in range(a, b + 1):
                    st.pop(r, None)
            elif op == OP["GETUPVAL"]:
                v = {("u", o[1]) if o[0] == "s" else o for o in (upv[b] if b < len(upv) and upv[b] else ())}
                names = f["upnames"]
                if b < len(names) and names[b] and ENV_NAME.search(names[b]):
                    v.add(("e",))
                put(st, a, frozenset(v))
            elif op == OP["GETGLOBAL"]:
                put(st, a, frozenset([("s", site(K[bx], line, sure))]))
            elif op == OP["GETTABLE"]:
                use(st.get(b), sure)
                touch("index", st.get(b), line)
                if not c & RK:
                    touch("key", st.get(c), line)
                key = K[c & 0xFF] if c & RK else None
                put(st, a, field(st.get(b), key, line, sure) if isinstance(key, str) else None)
            elif op in (OP["SETGLOBAL"], OP["SETUPVAL"]):
                kept_in(st.get(a))
                if op == OP["SETGLOBAL"]:
                    out["defines"].add(K[bx])
            elif op == OP["SETTABLE"]:
                v = st.get(a) or frozenset()
                use(v, sure)
                touch("index", v, line)
                if not b & RK:
                    use(st.get(b), sure)         # t[nil] = x fails
                    touch("key", st.get(b), line)
                if not c & RK:
                    kept_in(st.get(c))
                key = K[b & 0xFF] if b & RK else None
                if key is None:                  # _G[NAME] = x with NAME a local holding a constant
                    ks = {o[1] for o in st.get(b, ()) if o[0] == "k"}
                    key = ks.pop() if len(ks) == 1 and len(st[b]) == 1 else None
                if isinstance(key, str):
                    for o in v:
                        if o[0] in ("s", "u"):
                            if sites[o[1]][0] == "_G":
                                out["defines"].add(key)
                            else:
                                out["fdefines"].add((sites[o[1]][0], key))
                        elif o[0] == "t":
                            ctor[o[1]].add(key)
                    if ("e",) in v or any(r == a and s <= pc < e for s, e, r in env_locals):
                        out["env"].add(key)
            elif op == OP["NEWTABLE"]:
                ctor[(id(f), pc)] = set()
                put(st, a, frozenset([("t", (id(f), pc))]))
            elif op == OP["SELF"]:
                v = st.get(b)
                use(v, sure)
                touch("index", v, line)
                if not c & RK:
                    touch("key", st.get(c), line)
                st.pop(a, None)
                put(st, a + 1, v)
                if c & RK and K[c & 0xFF] in ("SetScript", "HookScript") + REGISTERS:
                    obj = next((nm for s0, e0, nm in local_names.get(b, ()) if s0 <= pc < e0), None) or label.get(b)
                    scripts[a] = ([obj, None, None, []] if K[c & 0xFF] in REGISTERS else [obj, False, None, None])
            elif op in (OP["CALL"], OP["TAILCALL"]):
                fn = st.get(a)
                use(fn, sure, call=True)
                # B = 0: the arguments go up to the top, set by a call or ... in the last place (nothing above is kept)
                args = ([(r - a - 1, st.get(r)) for r in range(a + 1, a + b)] if b else
                        [(r - a - 1, st[r]) for r in sorted(st) if r > a])
                for _, v in args:
                    goes_on(v)
                callee = name_of(fn)
                call = len(out["calls"])
                out["calls"].append((callee, line, b - 1 if b else None))
                if args and args[0][1] and len(args[0][1]) == 1:
                    (o,) = args[0][1]
                    if o[0] == "k":
                        out["firstarg"][call] = o[1]             # UnitGUID("player")
                guard = (callee in GUARDS or bool(GUARD_NAME.search(callee or label.get(a) or ""))
                         or label.get(a) in aliases)
                for i, v in args:
                    if guard:
                        out["checked"].update(o[1] for o in v or () if o[0] == "c")
                        out["pchecked"].update(o[1] for o in v or () if o[0] == "p")
                    else:
                        touch("arg", v, line, (callee, i))
                if a in scripts and scripts[a][1] is None and scripts[a][2]:
                    out["registers"].append((scripts[a][0], scripts[a][2], tuple(scripts[a][3])))
                for r in [r for r in scripts if r >= a]:
                    del scripts[r]
                picked = None                    # select(n, ...) in a handler: the payload's n-th value on
                if callee == "select" and len(args) >= 2:
                    nums = [o[1] for o in args[0][1] or () if o[0] == "n"]
                    if len(nums) == 1 and nums[0] >= 1 and nums[0] == int(nums[0]):
                        picked = (int(nums[0]) - 1, [out["params"][o[1]] for o in args[1][1] or () if o[0] == "p"])
                first = st.get(a + 1) if b != 1 else None
                for r in [r for r in st if r >= a]:
                    del st[r]
                if op == OP["CALL"]:             # its results: R(A) ... R(A + C - 2); C = 0: from R(A) to the top
                    for i in range(c - 1 if c else 1):
                        put(st, a + i, frozenset([("c", call, i)]))
                        if picked and picked[1]:
                            put(st, a + i, frozenset(("p", pid(p["h"], p["index"] + picked[0] + i, "..."))
                                                     for p in picked[1]))
                if fn and {sites[o[1]][0] for o in fn if o[0] in ("s", "u")} == {"setmetatable"} and c != 1:
                    put(st, a, first)            # setmetatable(t, mt) gives t back
            elif op == OP["RETURN"]:
                for v in ([st.get(r) for r in range(a, a + b - 1)] if b else from_up(st, a)):
                    goes_on(v)
            elif op == OP["SETLIST"]:
                for v in ([st.get(r) for r in range(a + 1, a + b + 1)] if b else from_up(st, a + 1)):
                    kept_in(v)
            elif op in FAILS_ON_NIL:
                for x in (b, c):
                    if not x & RK:
                        use(st.get(x), sure)
                        touch("arith" if op in ARITH else "order", st.get(x), line)
                if op not in NO_TARGET:
                    st.pop(a, None)
            elif op == OP["EQ"]:
                for x, y in ((b, c), (c, b)):
                    if not x & RK:
                        touch("eq", st.get(x), line, side(st, y, K))
                        if y & RK and isinstance(K[y & 0xFF], str) and ("v",) in st.get(x, ()):
                            split = (a, K[y & 0xFF])     # if event == "CHAT_MSG_SYSTEM" then
            elif op in (OP["UNM"], OP["LEN"]):
                use(st.get(b), sure)
                touch("arith" if op == OP["UNM"] else "len", st.get(b), line)
                st.pop(a, None)
            elif op == OP["CONCAT"]:
                for r in range(b, c + 1):
                    use(st.get(r), sure)
                st.pop(a, None)
            elif op == OP["FORPREP"]:
                for r in (a, a + 1, a + 2):
                    use(st.get(r), sure)
                    touch("for", st.get(r), line)
                st.pop(a, None)
            elif op == OP["TFORLOOP"]:
                use(st.get(a), sure, call=True)
                goes_on(st.get(a + 1))
                goes_on(st.get(a + 2))
                for r in range(a + 2, a + 3 + c):
                    st.pop(r, None)
            elif op == OP["CLOSURE"]:
                q = f["protos"][bx]
                ups = []
                for j in range(q["nups"]):       # what the new function's upvalues hold: stable locals, our upvalues
                    line2 = code[pc + 1 + j]
                    r = (line2 >> 23) & 0x1FF
                    if line2 & 0x3F == OP["MOVE"]:
                        i = next((i for i, (_, s, e, reg) in enumerate(locs) if reg == r and s <= pc < e), None)
                        ups.append(start_value.get(i) if i is not None and stable[i] else None)
                    else:
                        ups.append(upv[r] if r < len(upv) else None)
                after = pc + 1 + q["nups"]       # stored under an event's name, or given to SetScript("OnEvent")
                nx = code[after] if after < n else 0
                key = K[(nx >> 23) & 0xFF] if (nx & 0x3F == OP["SETTABLE"] and (nx >> 14) & 0x1FF == a
                                               and (nx >> 23) & RK) else None
                how = (("key", key) if isinstance(key, str) and EVENT_NAME.match(key) else
                       ("onevent", scripts[a - 3][0]) if scripts.get(a - 3, [0, 0])[1] is True else None)
                walk(q, ups, how, (st.get(EVENTS), st.get(NOT_EVENTS)))
                st.pop(a, None)
                follow = pc + 1 + q["nups"]
            elif op == OP["VARARG"]:
                for r in [r for r in st if r >= a and (not b or r < a + b - 1)]:
                    del st[r]
                if vbase is not None:            # local msg = ... in a handler (B = 0: the first one only)
                    for i in range(b - 1 if b else 1):
                        put(st, a + i, frozenset([("p", pid(id(f), vbase + i, "..."))]))
            elif op == OP["FORLOOP"]:
                st.pop(a, None)
                st.pop(a + 3, None)
            elif op == OP["TESTSET"]:            # R(A) := R(B) on the way that does not skip the next instruction
                touch("test", st.get(b), line)
                incoming.setdefault(pc + 2, []).append(dict(st))
                put(st, a, st.get(b))
            elif op == OP["TEST"]:
                touch("test", st.get(a), line)
            elif op not in NO_TARGET:            # LOADBOOL, NOT
                if op == OP["NOT"]:
                    touch("test", st.get(b), line)
                st.pop(a, None)
            if op == OP["MOVE"]:                 # the names a called function was read by (an addon's own test)
                label[a] = next((nm for s, e, nm in local_names.get(b, ()) if s <= pc < e), None) or label.get(b)
            elif op == OP["GETUPVAL"]:
                label[a] = f["upnames"][b] if b < len(f["upnames"]) else None
            elif op == OP["GETGLOBAL"]:
                label[a] = K[bx]
            elif op in (OP["GETTABLE"], OP["SELF"]):  # t.IsSecret, obj:IsSecretValue: the field's name (ElvUI's E:IsSecretValue)
                key = K[c & 0xFF] if c & RK else None
                label[a] = key if isinstance(key, str) else None
                if op == OP["SELF"]:
                    label.pop(a + 1, None)
            elif op in (OP["CALL"], OP["TAILCALL"]):
                for r in [r for r in label if r >= a]:
                    del label[r]
            elif op not in NO_TARGET:
                label.pop(a, None)
            for t in nxt[pc]:
                if pc < t < n and t != follow and op != OP["TESTSET"]:
                    incoming.setdefault(t, []).append(narrow(dict(st), split, t == pc + 2))
            falls = follow in nxt[pc]
            state = narrow(st, split, follow == pc + 2)

    walk(main, [])
    verdict = {}
    for name, line, _, kept, fails, _called, sure, on in sites:
        verdict[name, line] = verdict.get((name, line), True) and not fails and (kept or not (sure and on))
    return dict(guarded={k for k, v in verdict.items() if v}, called={(s[0], s[1]) for s in sites if s[5]}, **out)


# --- compiling with Lua 5.1 -----------------------------------------------------------------------------------------

_lua_lock = threading.Lock()
_lua = None


def _runtime():
    """a Lua 5.1 state with loadstring and string.dump (one per process, used under _lua_lock); None without lupa"""
    global _lua
    if _lua is None:
        try:
            from lupa.lua51 import LuaRuntime
        except ImportError:
            return None
        _lua = LuaRuntime(encoding=None, register_eval=False)
        _lua.execute(b"function __compile(src, name) local f, err = loadstring(src, name) "
                     b"if not f then return false, err end return string.dump(f), false end")
    return _lua


def compile_lua(source, chunk_name):
    """(bytecode, None) or (None, the error message); (None, None) without lupa"""
    with _lua_lock:
        lua = _runtime()
        if lua is None:
            return None, None
        dump, err = lua.globals()[b"__compile"](source, chunk_name.encode("utf-8"))
    if dump is False:
        return None, err.decode("utf-8", "replace") if isinstance(err, bytes) else str(err)
    return bytes(dump), None


def _syntax_finding(rel, err, text):
    """a finding for a compile error "name:line: message", with a hint for what newer Lua allows"""
    m = re.match(r"^.*?:(\d+): (.*)$", err, re.S)
    line, message = (int(m[1]), m[2]) if m else (0, err)
    hint = ""
    src_line = text.splitlines()[line - 1] if 0 < line <= len(text.splitlines()) else ""
    for near, token, h in SYNTAX_HINTS:
        if near in message and token in src_line:
            hint = h
            break
    return dict(file=rel, line=line, code="syntax", message=message, hint=hint)


_cache = {}                 # str(path) -> (mtime_ns, size, analysis): a file is compiled again only when it changed
_cache_lock = threading.Lock()


def analyze(path, rel):
    """one Lua file: {utf8, syntax: finding (its file: rel) or None, scan: scan() or None, lua: False without lupa};
    OSError when it cannot be read"""
    path = Path(path)
    st = path.stat()
    key = str(path.resolve())
    with _cache_lock:
        hit = _cache.get(key)
    if hit and hit[:2] == (st.st_mtime_ns, st.st_size):
        out = hit[2]
    else:
        data = path.read_bytes()
        if data.startswith(b"\xef\xbb\xbf"):          # a UTF-8 BOM: the client loads the file without it
            data = data[3:]
        out = dict(utf8=True, syntax=None, scan=None, lua=True)
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            out["utf8"] = False
        dump, err = compile_lua(data, "@" + path.name)
        if err is not None:
            out["syntax"] = _syntax_finding(path.name, err, data.decode("utf-8", "replace"))
        elif dump is None:
            out["lua"] = False
        else:
            out["scan"] = scan(parse_dump(dump))
        with _cache_lock:
            if len(_cache) > 5000:
                _cache.clear()
            _cache[key] = (st.st_mtime_ns, st.st_size, out)
    return dict(out, syntax=dict(out["syntax"], file=rel)) if out["syntax"] else out


def syntax(path, rel=None):
    """the syntax error of a Lua file ({file, line, code, message, hint}), or None (also without lupa)"""
    path = Path(path)
    return analyze(path, rel or path.name)["syntax"]


# --- what the client has ---------------------------------------------------------------------------------------------

class Known:
    """the names the client has, from the API manual (apidocs.py) and the lists above; what exists, from the pack's scan
    of the running game when it has one"""

    def __init__(self, ix=None):
        if ix is None:
            from .. import apidocs
            ix = apidocs.index()
        self.globals = set(BASE) | set(UI_GLOBALS) | set(LIBS)
        self.ns = {}                          # namespace -> its function names (Enum, Constants: their tables)
        self.events, self.restricted = set(), set()
        self.payloads = {}                    # an event -> its entry (payload, raw)
        self.protected = set()
        self.functions = {}                   # a global or namespaced function (not an object's method) -> its entry
        self.enums = {n for n, t in getattr(ix, "tables", {}).items() if t.get("type") == "Enumeration"}   # lower case
        for e in ix.entries:
            ns, short, item = e.get("ns") or "", e.get("short") or e.get("name"), e.get("item") or {}
            raw = item.get("raw") or {}
            if e["kind"] == "function":
                if not e.get("obj"):
                    self.functions[e["name"]] = item
                if ns:
                    self.ns.setdefault(ns, set()).add(short)
                    self.globals.add(ns)
                else:                         # a global function, or a frame method the manual lists without a namespace
                    self.globals.add(short)
            elif e["kind"] == "event":
                self.events.add(short)
                self.payloads[short] = item
                if raw.get("HasRestrictions"):
                    self.restricted.add(short)
            elif e["kind"] == "table":
                if ns:
                    self.globals.add(ns)
                # an enum is Enum.X and constants are Constants.X in the game also when a namespace's file documents
                # them (C_GameRules: ForeverExperiencePreset)
                if item.get("type") == "Enumeration":
                    self.ns.setdefault("Enum", set()).add(short)
                elif item.get("type") == "Constants":
                    self.ns.setdefault("Constants", set()).add(short)
        usage = set()
        for u in ix.pack.get("usage", []):
            m = re.match(r"Usage: (?:local [\w, ]+ = )?([A-Za-z_]\w*)\s*[(.:]", u)
            if m:
                usage.add(m[1])
        for topic in ("protected",):
            found = ix.manual(topic)
            if isinstance(found, dict):
                self.protected |= set(re.findall(r"`([A-Za-z_]\w*)`", found.get("md", "")))
        self.protected -= {"IsProtectedFunction"}
        game = getattr(ix, "runtime", None)
        if game:
            # the game's own names (a scan of it: apidocs.py), where the documentation leaves some out
            # (C_Garrison.GetGarrisonInfo, Enum.GameRule) and lists others the game lacks (the login screen's); the exe's
            # Usage strings, which name some functions without their namespace, add nothing then
            self.globals = (set(BASE) | set(UI_GLOBALS) | set(LIBS) | set(game.get("globals", []))
                            | set(game.get("namespaces", {})))
            self.ns = {ns: names for ns, names in self.ns.items() if not ns.startswith("C_") and ns not in ("Enum", "Constants")}
            self.ns.update({ns: set(names) for ns, names in game.get("namespaces", {}).items()},
                           Enum=set(game.get("enums", [])), Constants=set(game.get("constants", [])))
            usage = set()
        self.unconfirmed = usage - self.globals - self.protected     # only the exe's Usage strings vouch for these
        self.globals |= usage | self.protected
        for lib, names in LIBS.items():
            self.ns.setdefault(lib, set()).update(names)
        self.moved = {}                       # a function name -> the C_ namespaces that have it ("C_Spell.GetSpellInfo")
        for ns, names in self.ns.items():
            if ns.startswith("C_"):
                for name in names:
                    self.moved.setdefault(name, []).append(f"{ns}.{name}")
        self._by_first = {}
        for name in self.globals:
            self._by_first.setdefault(name[:1].lower(), []).append(name)
        self._near = {}

    def has(self, name):
        return name in self.globals or bool(UI_PATTERNS.match(name))

    NEAR_KEPT = 20000          # answers of near / near_field remembered (the names never change once made)

    def _near_memo(self, key, find):
        """near / near_field remembered by name: difflib over thousands of globals was a check's slowest part, and
        every check of an addon asks the same names again"""
        memo = self._near
        if key not in memo:
            if len(memo) >= self.NEAR_KEPT:
                memo.clear()
            memo[key] = find()
        return memo[key]

    def near(self, name):
        """a known global that name looks like a slip of the keys for, or None"""
        if len(name) < 4:
            return None

        def find():
            pool = [n for n in self._by_first.get(name[:1].lower(), []) if abs(len(n) - len(name)) <= 2]
            return typo_of(name, pool)
        return self._near_memo(("g", name), find)

    def near_field(self, ns, field):
        return self._near_memo(("f", ns, field), lambda: typo_of(field, sorted(self.ns.get(ns, ())), loose=True))

    def secrecy(self, name):
        """when a function's results are secret values in addon code: "SecretReturns" always, its SecretWhen… /
        SecretIn… field in a restricted state (combat, an encounter …), None never"""
        raw = (self.functions.get(name) or {}).get("raw") or {}
        if raw.get("SecretReturns"):
            return "SecretReturns"
        when = sorted(k for k, v in raw.items()
                      if v and k.startswith(("SecretWhen", "SecretIn")) and k not in INPUT_SECRECY)
        return when[0] if when else None

    def result_type(self, name, i):
        """the Lua type (LUA_TYPES's) of a function's i-th result (from 0), "number" for an enumeration; None for a
        table, a structure or what the manual does not say"""
        rets = (self.functions.get(name) or {}).get("rets") or []
        if not 0 <= i < len(rets):
            return None
        t = rets[i].get("t")
        return LUA_TYPES.get(t) or ("number" if str(t).lower() in self.enums else None)

    def payload_secrecy(self, event, i):
        """(why, the Lua type, the name) when an event's i-th payload value (from 0) may be a secret value in addon code:
        the manual's SecretPayloads / SecretWhen… / SecretIn… on the event, else SECRET_PAYLOADS and the chat text
        (CHAT_TEXT_WHY); None otherwise, and for a unit token or a table (no Lua type of LUA_TYPES)"""
        item = self.payloads.get(event) or {}
        payload = item.get("payload") or []
        t = LUA_TYPES.get(payload[i].get("t")) if 0 <= i < len(payload) else None
        if not t:
            return None
        flags = sorted(f for f, v in (item.get("raw") or {}).items()
                       if v and (f == "SecretPayloads" or f.startswith(("SecretWhen", "SecretIn")))
                       and f not in INPUT_SECRECY)
        if flags:
            why = flags[0]
        elif event in SECRET_PAYLOADS:
            why = SECRET_PAYLOADS[event][1] if i in SECRET_PAYLOADS[event][0] else None
        else:
            why = CHAT_TEXT_WHY if event.startswith("CHAT_MSG_") and event not in CHAT_PLAIN and i == 0 else None
        return (why, t, payload[i].get("n")) if why else None

    def refuses_secrets(self, name):
        """a function's SecretArguments when it takes no secret values from addon code (AllowedWhenUntainted: only
        Blizzard's untainted code may pass them; NotAllowed), else None"""
        tag = ((self.functions.get(name) or {}).get("raw") or {}).get("SecretArguments")
        return tag if tag in ("AllowedWhenUntainted", "NotAllowed") else None

    def missing(self, name, nargs):
        """the first argument a call passing nargs leaves out that the function requires (not nilable, no default):
        (index from 0, its name) or None"""
        for i, a in enumerate((self.functions.get(name) or {}).get("args") or []):
            if i >= nargs and not a.get("nil") and a.get("def") in (None, ""):
                return i, a.get("n")
        return None

    def signature(self, name):
        from ..apidocs import param
        return f"{name}({', '.join(param(a) for a in (self.functions.get(name) or {}).get('args') or [])})"


def edits(a, b):
    """the edit distance of two names, a swap of two neighbouring letters counting one"""
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
            if prev2 is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[len(b)]


def typo_of(name, pool, loose=False):
    """the name of pool that name is a typo of: one slip of the keys (a letter missing, extra, wrong, or two swapped),
    not a name that only adds or drops letters at an end (WoWBridgeDB is not WoWBridge mistyped); loose (the functions
    of one namespace, a short list): within two slips"""
    best = None
    for cand in difflib.get_close_matches(name, pool, n=5, cutoff=0.6 if loose else 0.75):
        if cand == name or cand.startswith(name) or name.startswith(cand) or cand.endswith(name) or name.endswith(cand):
            continue
        d = edits(name.lower(), cand.lower()) if cand.lower() != name.lower() else 1
        limit = 2 if loose else 1
        if d <= limit and (best is None or d < best[0]):
            best = (d, cand)
    return best[1] if best else None


_known = (None, None)                  # (the index it was made from, its Known)
_known_lock = threading.Lock()


def known():
    """the names of the pack in use: made again when apidocs.index() is another (a newer pack came while the App runs),
    so that check and api_search read the same scan"""
    global _known
    from .. import apidocs
    ix = apidocs.index()
    with _known_lock:
        if _known[0] is not ix:
            _known = (ix, Known(ix))
        return _known[1]


# --- the .toc and the files -------------------------------------------------------------------------------------------

def toc_line(text):
    r"""(a .toc line's text without the load conditions at its end, whether it loads on this client): "Game\load.xml
    [AllowLoadGameType camelot][ExcludeLoadGameType standard, classic]" -> ("Game\load.xml", True); a condition this
    check cannot judge (an environment, a text locale) counts as met"""
    m = CONDITIONS.search(text)
    if not m:
        return text.strip(), True
    here = True
    for name, values in CONDITION.findall(m[1]):
        types = {v.lower() for v in re.split(r"[\s,]+", values) if v}
        if name.lower() == "allowloadgametype" and not GAME_TYPES & types:
            here = False
        elif name.lower() == "excludeloadgametype" and GAME_TYPES & types:
            here = False
    return text[:m.start()].strip(), here


def read_toc(toc):
    """{interface: [ints], saved: [names], files: [(line, path text)], title, deps: [addon names], ouf: the global an
    embedded oUF takes (## X-oUF) or None, loads: False when ## AllowLoadGameType or ## ExcludeLoadGameType leaves
    this client out (left_out_by: which of them)}: the lines that load on this client (toc_line)"""
    info = dict(interface=[], saved=[], files=[], title=None, deps=[], ouf=None, loads=True, left_out_by=None)
    text = toc.read_bytes().decode("utf-8-sig", "replace")
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        if s.startswith("##"):
            key, _, value = s[2:].partition(":")
            key = key.strip().lower()
            value, here = toc_line(value)
            if not here:
                continue
            if key == "interface":
                info["interface"] = [int(v) for v in re.findall(r"\d+", value)]
            elif key in ("savedvariables", "savedvariablespercharacter"):
                info["saved"] += [v.strip() for v in value.split(",") if v.strip()]
            elif key == "title":
                info["title"] = value
            elif key in DEPENDENCIES or key.startswith("dep"):
                info["deps"] += [v.strip() for v in value.split(",") if v.strip()]
            elif key == "x-ouf":
                info["ouf"] = value or None
            elif key in ("allowloadgametype", "excludeloadgametype"):
                named = bool(GAME_TYPES & {v.lower() for v in re.split(r"[\s,]+", value) if v})
                if named == (key == "excludeloadgametype") and info["loads"]:
                    info["loads"] = False
                    info["left_out_by"] = "AllowLoadGameType" if key == "allowloadgametype" else "ExcludeLoadGameType"
            continue
        if s.startswith("#"):
            continue
        name, here = toc_line(s)
        if here and name:
            info["files"].append((n, name))
    return info


def _key(p):
    """a file's identity (the case and the .. of a path as the client takes them)"""
    return os.path.normcase(os.path.normpath(str(p)))


def _xml_refs(path):
    """the files an XML file loads, in order: [(Script | Include, file text)]; comments are not read"""
    data = path.read_bytes()
    try:
        return [(el.tag.rsplit("}", 1)[-1], el.get("file")) for el in ET.fromstring(data).iter()
                if el.tag.rsplit("}", 1)[-1] in ("Script", "Include") and el.get("file")]
    except ET.ParseError:                         # not well-formed (reported): what it names, as far as it can be read
        text = re.sub(r"<!--.*?-->", "", data.decode("utf-8-sig", "replace"), flags=re.S)
        return re.findall(r"<(Script|Include)\b[^>]*?\bfile\s*=\s*[\"']([^\"']+)[\"']", text)


def addon_files(folder):
    """every file under an addon folder (what folder.rglob("*") finds that is a file), by os.walk: one directory
    listing per folder instead of a stat per file. WoWBridge's mailbox (mail\\, 4,097 font slots that are never Lua or
    XML) is left out: listing it was most of a check's time for an addon that depends on WoWBridge"""
    folder = Path(folder)
    for root, dirs, files in os.walk(folder):
        if root == str(folder) and folder.name.casefold() == "wowbridge":
            dirs[:] = [d for d in dirs if d.casefold() != "mail"]
        base = Path(root)
        for name in files:
            yield base / name


def loaded_files(folder, info):
    """what the client loads of an addon folder: {lua: [paths, in order], xml: [paths], missing: [(line, text)],
    unsure: [(line, text)]}: the .toc's lines for this client (read_toc), the XML files' <Script file> and <Include
    file> followed. A path's [Family] and [Game] are filled in as the client does (PATH_TOKENS); a line with another
    [placeholder] that names no file is unsure, not missing"""
    index = {_key(p): p for p in addon_files(folder)}
    out = dict(lua=[], xml=[], missing=[], unsure=[])
    seen = set()

    def find(base, text):
        text = PATH_TOKEN.sub(lambda m: PATH_TOKENS.get(m[0].lower(), m[0]), text.strip())
        return index.get(_key(base / text.replace("\\", "/")))

    def visit(p):
        if _key(p) in seen:
            return
        seen.add(_key(p))
        if p.suffix.lower() == ".lua":
            out["lua"].append(p)
        elif p.suffix.lower() == ".xml":
            out["xml"].append(p)
            try:
                refs = _xml_refs(p)
            except OSError:
                return
            for _, text in refs:
                q = find(p.parent, text)
                if q is not None:
                    visit(q)

    if info["loads"]:
        for n, text in info["files"]:
            p = find(folder, text)
            if p is not None:
                visit(p)
            elif any(m[0].lower() not in PATH_TOKENS for m in PATH_TOKEN.finditer(text)):
                out["unsure"].append((n, text))
            else:
                out["missing"].append((n, text))
    return out


TOC_READ = {"_camelot": 0, "_mainline": 1, "": 2}   # the suffixes of the .toc the client reads, in its order


def find_toc(folder):
    """the .toc of an addon folder as the client reads it (scripts/build_ui_pack.py, checked in the game):
    <folder>_Camelot.toc (its game type), else <folder>_Mainline.toc (its family), else <folder>.toc; else one with
    another suffix after an underscore, by name (the client loads none of those: check still has a list to read, and
    says so: client_reads). A hyphen (<folder>-Mainline.toc) is no suffix it reads. The installer and load take the
    same one (installer.addons.find_toc). None when there is none"""
    folder = Path(folder)
    n = len(folder.name)
    tocs = sorted(p for p in folder.glob("*.toc") if p.is_file() and p.stem.lower().startswith(folder.name.lower())
                  and p.stem[n:n + 1] in ("", "_"))
    tocs.sort(key=lambda p: TOC_READ.get(p.stem[n:].lower(), 3))
    return tocs[0] if tocs else None


def client_reads(folder, toc):
    """whether the client reads this .toc of the addon folder (find_toc found one of another suffix: it does not)"""
    return Path(toc).stem[len(Path(folder).name):].lower() in TOC_READ


def _in_library(rel):
    return any(part.lower() in LIBRARY_DIRS for part in Path(rel).parts[:-1])


def _xml_names(text):
    return set(re.findall(r'<(?:Frame|Button|CheckButton|EditBox|ScrollFrame|Slider|StatusBar|Cooldown|GameTooltip|'
                          r'MessageFrame|SimpleHTML|Model|PlayerModel|ColorSelect|MovieFrame)\b[^>]*?\bname\s*=\s*'
                          r'["\']([A-Za-z_]\w*)["\']', text))


def _defines(info, xml_files, scans):
    """what an addon makes for others: {names: globals, fields: {(global, field)}, env: names in its setfenv tables,
    setfenv: whether it calls setfenv}"""
    out = dict(names=set(info["saved"]), fields=set(), env=set(), setfenv=False)
    if info.get("ouf"):
        out["names"].add(info["ouf"])                # oUF sets _G[<the .toc's X-oUF>]
    for xml in xml_files:
        try:
            out["names"] |= _xml_names(xml.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    for s in scans:
        out["names"] |= {name for name, _ in s["writes"]} | {name for name, _ in s["frames"]} | s["defines"]
        out["fields"] |= s["fdefines"]
        out["env"] |= s["env"]
        out["setfenv"] = out["setfenv"] or any(name == "setfenv" for name, _ in s["reads"])
    return out


def _dependencies(folder, info, seen):
    """_defines of the addons an addon's ## Dependencies / RequiredDeps / OptionalDeps name (and theirs) that are next
    to it, with their folder names"""
    out = dict(names=set(), fields=set(), env=set(), setfenv=False)
    for name in info["deps"]:
        dep = folder.parent / name
        if _key(dep) in seen or not dep.is_dir():
            continue
        seen.add(_key(dep))
        toc = find_toc(dep)
        if toc is None:
            continue
        try:
            dinfo = read_toc(toc)
        except OSError:
            continue
        files = loaded_files(dep, dinfo)
        scans = []
        for p in files["lua"]:
            try:
                a = analyze(p, p.name)
            except OSError:
                continue
            if a["scan"] is not None:
                scans.append(a["scan"])
        for got in (_defines(dinfo, files["xml"], scans), _dependencies(dep, dinfo, seen)):
            out["names"] |= got["names"]
            out["fields"] |= got["fields"]
            out["env"] |= got["env"]
            out["setfenv"] = out["setfenv"] or got["setfenv"]
        out["names"].add(dep.name)
    return out


def client_number(addons):
    """the ## Interface of the client whose AddOns folder this is (installer.addons.client_info), else INTERFACE"""
    if addons is None:
        return INTERFACE
    try:
        from ..installer.addons import client_interface
        return client_interface(Path(addons).parent.parent)[1] or INTERFACE
    except Exception:
        return INTERFACE


SECRET_HINT = ("test it first: if canaccessvalue(v) then … end (or issecretvalue(v)); to show it, hand it as it is to "
               "FontString:SetText or SetFormattedText, which take secret values. In a branch that only other game "
               "versions run (behind WOW_PROJECT_ID, isClassic and the like), leave it")


def _refused(kind, t, extra, k, calls, own, loose):
    """what the client refuses (SECRET_DOES, CONVERTS) when a secret value of Lua type t is used as a "uses" entry's
    kind and extra say: (code, the words) or None; loose: == and ~= count also against a value of unknown type"""
    if kind == "arg":
        callee, n = extra
        if not callee or own(callee) or callee in TAKES_SECRETS:
            return None
        if callee in CONVERTS and n in CONVERT_ARGS.get(callee, (n,)):
            return ("secret", f"passing it to {callee} ({CONVERTS[callee]}) fails in addon code")
        if callee in k.functions and k.refuses_secrets(callee):
            return ("secret-arg", f"{callee} takes no secret values from addon code ({k.refuses_secrets(callee)})")
        return None
    words, types = SECRET_DOES[kind]
    if t not in types:
        return None
    if kind == "eq":                                 # == and ~= fail only against a value of the same type
        other = (set() if extra is None else {extra[1]} if extra[0] == "k" else
                 {k.result_type(calls[c][0], j) for c, j in extra[1] if c < len(calls) and calls[c][0]})
        if not ({t, "number" if t == "curve" else t} & other or loose and (not other or None in other)):
            return None
    return ("secret", f"{words} fails in addon code")


def _calls_and_secrets(s, rel, k, add, own):
    """one file's calls against the API manual: required arguments left out ("args-missing", an error), and results the
    manual says are always secret values (SecretReturns) used where the client refuses them ("secret", "secret-arg":
    errors; SECRET_DOES, CONVERTS); those it says are secret only in a restricted state (SecretWhen… / SecretIn…) so
    used: "secret-unchecked" (a warning), not for the constant unit "player" where the secrecy is the unit's identity
    (PLAYER_PLAIN). own(name): the addon (or one it depends on) defines that global or global.field, so it is not the
    client's"""
    calls = s.get("calls", [])
    for name, line, nargs in calls:
        if name and nargs is not None and name in k.functions and not own(name):
            gap = k.missing(name, nargs)
            if gap:
                add(rel, line, "args-missing", f"{name} needs {gap[1]} (argument {gap[0] + 1}): the call passes "
                    f"{nargs or 'none'}", k.signature(name), "errors")
    checked, firstarg = s.get("checked", set()), s.get("firstarg", {})
    for kind, call, i, line, extra in s.get("uses", []):
        api = calls[call][0] if call < len(calls) else None
        if call in checked or not api or api not in k.functions or own(api):
            continue
        secret = k.secrecy(api)
        t = k.result_type(api, i) if secret else None
        if not t or secret in PLAYER_PLAIN and firstarg.get(call) == "player":
            continue
        found = _refused(kind, t, extra, k, calls, own, secret != "SecretReturns")
        if not found:
            continue
        if secret != "SecretReturns":
            add(rel, line, "secret-unchecked", f"{api}() may return a secret value ({secret}): {found[1]}",
                SECRET_UNCHECKED_HINT)
            continue
        hint = (SECRET_HINT if found[0] == "secret" else
                "test it first with canaccessvalue(v); api_get shows which functions take secret values "
                "(SecretArguments: AllowedWhenTainted)")
        add(rel, line, found[0], f"{api}() returns a secret value (SecretReturns): {found[1]}", hint, "errors")


def _payloads_secret(s, rel, k, add, own):
    """one file's event handlers: a payload value that may be a secret value (Known.payload_secrecy) used where the
    client refuses one, not tested first ("secret-unchecked", a warning). The handler's events: the one it is stored
    under, those an if on the event's name selects, else those the file registers on the frame it is the OnEvent script
    of (or in all, when it is not one or that frame registers none), but the ones an if left out; every one of them
    must give a secret value there"""
    params, checked, calls = s.get("params", []), s.get("pchecked", set()), s.get("calls", [])
    in_file = {event for _what, event, _line in s.get("events", [])}
    by_obj, units = {}, {}
    for obj, event, on in s.get("registers", []):
        by_obj.setdefault(obj, set()).add(event)
        units.setdefault(event, set()).add(on)
    for kind, p, line, extra, may, not_these in s.get("puses", []):
        if p in checked or p >= len(params):
            continue
        info = params[p]
        registered = by_obj.get(info.get("obj")) if info.get("obj") else None
        events = ({info["fixed"]} if info["fixed"] else set(may) if may is not None
                  else (registered or in_file) - set(not_these or ()))
        got = [(event, k.payload_secrecy(event, info["index"])) for event in sorted(events)]
        # registered only for the player (RegisterUnitEvent(event, "player")): a unit's restriction does not apply
        got = [(event, None if g and g[0] in PLAYER_PLAIN and units.get(event) == {("player",)} else g) for event, g in got]
        if not got or not all(why for _, why in got):
            continue
        found = [_refused(kind, t, extra, k, calls, own, True) for _, (_why, t, _n) in got]
        if not all(found):
            continue
        i = info["index"] + 1
        whys = list(dict.fromkeys(why for _, (why, _t, _n) in got))
        if len(got) == 1:
            (event, (why, _t, name)), = got
            what = f"{event}'s payload {i} ({name})"
        else:
            names = " / ".join(dict.fromkeys(n for _, (_w, _t, n) in got))
            what = f"payload {i} ({names}) of {' / '.join(e for e, _ in got)}"
        add(rel, line, "secret-unchecked", f"{what} may be a secret value ({' / '.join(whys)}): {found[0][1]}",
            SECRET_UNCHECKED_HINT)


def check(path, addons=None, ix=None, ui=None):
    """the report on a file or an addon folder (see the module docstring); ix: an API manual's index (apidocs.ApiIndex),
    ui: a Blizzard UI index (uidocs.UiIndex), the packs in use when not given"""
    path = Path(path)
    if not path.exists():
        raise LintError(f"{path}: no such file or folder")
    k = known() if ix is None else Known(ix)
    if ui is None:
        from .. import uidocs
        ui = uidocs.index()
    blizzard = {}                             # a global the Blizzard UI defines -> (its entry, the places it is read)
    left_out = {}                             # a name of a Blizzard addon this client does not load -> the hint's text
    folder = path if path.is_dir() else None
    if folder is None and addons is not None:
        try:
            rel = path.resolve().relative_to(Path(addons).resolve())
            if len(rel.parts) > 1:
                folder = Path(addons) / rel.parts[0]
        except ValueError:
            pass
    if folder is None:
        folder = path.parent if path.parent.glob("*.toc") and any(path.parent.glob("*.toc")) else None
    report = dict(target=str(path), addon=folder.name if folder else None, files=0, errors=[], warnings=[], notes=[],
                  unresolved={}, unconfirmed={}, guarded={}, libraries=0, ok=True)
    findings = []

    def add(rel, line, code, message, hint="", level="warnings"):
        findings.append((level, dict(file=rel, line=line, code=code, message=message, hint=hint)))

    def note(code, message, hint=""):
        report["notes"].append(dict(file="", line=0, code=code, message=message, hint=hint))

    # the files the client loads (the .toc's lines for this client, the XML they load): their definitions, and the
    # target's findings
    toc = find_toc(folder) if folder is not None else None
    tocinfo = read_toc(toc) if toc else dict(interface=[], saved=[], files=[], title=None, deps=[], ouf=None, loads=True)
    if toc is not None:
        loaded = loaded_files(folder, tocinfo)
    elif folder is not None:
        loaded = dict(lua=sorted(folder.rglob("*.lua")), xml=sorted(folder.rglob("*.xml")), missing=[])
    else:
        loaded = dict(lua=[path], xml=[], missing=[])
    reached = {_key(p) for p in loaded["lua"] + loaded["xml"]}
    lua_files = list(loaded["lua"])
    if path.is_file() and path.suffix.lower() == ".lua" and _key(path) not in reached:
        lua_files.append(path)
    targets = {_key(p) for p in lua_files} if path.is_dir() else {_key(path)}

    def rel_of(p):
        try:
            return p.relative_to(folder).as_posix() if folder else p.name
        except ValueError:
            return p.name

    scans = {}
    lupa_missing = False
    for p in lua_files:
        rel = rel_of(p)
        try:
            a = analyze(p, rel)
        except OSError as e:
            if _key(p) in targets:
                add(rel, 0, "read", f"cannot read: {e}", level="errors")
            continue
        if _key(p) in targets:
            report["files"] += 1
            if not a["utf8"]:
                add(rel, 0, "encoding", "not UTF-8: the client shows its text garbled",
                    "save the file as UTF-8 (without changing the code)")
            if a["syntax"]:
                findings.append(("errors", a["syntax"]))
        if not a["lua"]:
            lupa_missing = True
        if a["scan"] is not None:
            scans[p] = a["scan"]

    own = _defines(tocinfo, loaded["xml"], scans.values())
    deps = (_dependencies(folder, tocinfo, {_key(folder)}) if folder is not None
            else dict(names=set(), fields=set(), env=set(), setfenv=False))
    defined = own["names"] | deps["names"] | ({folder.name} if folder is not None else set())
    fields_defined = own["fields"] | deps["fields"]
    env_names = own["env"] | deps["env"] if own["setfenv"] or deps["setfenv"] else set()
    env_read = {}

    if lupa_missing:
        note("no-lua", "Lua 5.1 (lupa) is not available here: the Lua files were not checked")

    for p, s in scans.items():
        if _key(p) not in targets:
            continue
        rel = rel_of(p)
        if _in_library(rel):
            report["libraries"] += 1
            continue

        def severity(name, line):             # nil here fails surely (error), or it is guarded (_flow)
            return "warnings" if (name, line) in s["guarded"] else "errors"

        def guarded(name, line):              # for apply_live: where the running game's nil is only a warning
            where = f"{rel}:{line}"
            if (name, line) in s["guarded"] and where not in report["guarded"].get(name, ()):
                report["guarded"].setdefault(name, []).append(where)

        for name, line in s["reads"]:
            if name in MISSING and MISSING[name]:
                add(rel, line, "missing-lib", f"{name} does not exist in this client", f"use {MISSING[name]}",
                    severity(name, line))
            elif name in k.events and name not in defined and name not in k.globals:
                add(rel, line, "event-global", f"{name} is an event's name read as a global (nil unless the game has one)",
                    f"quote it: \"{name}\"")            # RegisterEvent(PLAYER_LOGIN): the quotes forgotten
                guarded(name, line)
            elif name in defined or k.has(name):
                where = f"{rel}:{line}"
                # the exe's Usage strings alone vouch for it, or only its look (UI_PATTERNS: ERR_..., a constant)
                if (name not in defined and (name in k.unconfirmed or name not in k.globals)
                        and where not in report["unconfirmed"].get(name, ())):
                    report["unconfirmed"].setdefault(name, []).append(where)    # no finding: for the running game
                    guarded(name, line)
                continue
            elif name in env_names:                  # from a setfenv table, not from the globals
                env_read.setdefault(name, []).append(f"{rel}:{line}")
            elif name in k.moved:                    # the global went, its namespace has it (GetSpellInfo -> C_Spell)
                use = f"use {' or '.join(sorted(k.moved[name])[:3])}"
                add(rel, line, "moved", f"{name} is not a global of this client",
                    f"{use} ({GUARDED_TYPO})" if (name, line) in s["guarded"] else use)
                guarded(name, line)
            else:
                defined_by = ui.defines(name)
                if defined_by is not None:           # the Blizzard UI's own (TooltipDataProcessor, PlayerFrame)
                    blizzard.setdefault(name, (defined_by, []))[1].append(f"{rel}:{line}")
                    continue
                if ui.not_loaded(name, True):       # a left-out Blizzard addon's, by its name: a hint
                    left_out.setdefault(name, ui.not_loaded_text(name, True))
                near = k.near(name)
                if near:
                    add(rel, line, "typo", f"{name} is neither the client's nor this addon's", f"did you mean {near}?")
                else:
                    report["unresolved"].setdefault(name, []).append(f"{rel}:{line}")
                guarded(name, line)
        for base, field, line in s["fields"]:
            full = f"{base}.{field}"
            if (base, field) in fields_defined:      # the addon or one it depends on sets it (string.utf8sub = ...)
                continue
            if (base, field) in NEWER:
                add(rel, line, "lua52", f"{full} is newer than Lua 5.1 (nil in this client)", f"use {NEWER[base, field]}",
                    severity(full, line))
            elif base in LIBS:
                if field not in k.ns.get(base, ()):
                    near = k.near_field(base, field)
                    add(rel, line, "lua52", f"{full} does not exist in this client's Lua",
                        f"did you mean {base}.{near}?" if near else "", severity(full, line))
            elif (base.startswith("C_") or base in ("Enum", "Constants")) and base in k.ns and field not in k.ns[base]:
                near = k.near_field(base, field)
                add(rel, line, "api-unknown", f"{full} is not in the API manual",
                    f"did you mean {base}.{near}?" if near else "api_search it, or run `return type(" + f"{full})`")
                guarded(full, line)
        mine = re.sub(r"^\W+", "", folder.name) if folder else None     # !MyAddon writes MyAddonDB
        for name, line in s["writes"]:
            if (name in tocinfo["saved"] or ALLOWED_WRITES.match(name)
                    or name in PLATFORM_WRITES.get(folder.name if folder else None, ())
                    or (mine and len(mine) >= 3 and name.startswith(mine))):
                continue                    # the addon's own name in front: the usual way to keep a global apart
            if name in {n for n, _ in s["frames"]}:
                continue
            add(rel, line, "global-write", f"writes the global {name}",
                "forgot local? Globals are shared by every addon (and taint the Blizzard UI when it reads them)")
        for name, line in s["reads"]:
            if name in k.protected and name in PROTECTED_SURE:     # an error where it is called (a read: a warning)
                add(rel, line, "protected", f"{name} is protected: an addon calling it is blocked (ADDON_ACTION_FORBIDDEN)",
                    "only a secure button the player clicks may do this",
                    "errors" if (name, line) in s["called"] else "warnings")
            elif name in k.protected and (name, line) in s["called"]:
                add(rel, line, "protected", f"{name} may be protected (the API manual's list, not tried in the game)",
                    "try it out of combat: ADDON_ACTION_FORBIDDEN or BLOCKED in its errors means only a secure button "
                    "may do this")
        for what, event, line in s["events"]:
            if event in k.restricted:
                add(rel, line, "event-restricted", f"{event} is restricted: the client blocks an addon that registers it",
                    "find another event (trace shows what fires)", "errors")
            elif k.events and event not in k.events:
                add(rel, line, "event-unknown", f"{what}(\"{event}\"): not an event of this client (an error in the game)",
                    "api_search the event's name", "errors")
        mine_or_deps = (lambda name: name in defined or tuple(name.split(".", 1)) in fields_defined)
        _calls_and_secrets(s, rel, k, add, mine_or_deps)
        _payloads_secret(s, rel, k, add, mine_or_deps)

    # an addon that talks with the agent through WoWBridge (WoWBridge.Bind) loads after it only when its .toc says so:
    # addons load in name order, and one before WoWBridge finds no WoWBridge (its handle stays the template's stub)
    uses_bridge = next(((rel_of(p), line) for p, s in scans.items() if _key(p) in targets
                        for name, line in s["reads"] if name == "WoWBridge"), None)
    if (uses_bridge and toc is not None and folder.name.lower() not in ("wowbridge", "wowbridge_lab")
            and "wowbridge" not in {d.lower() for d in tocinfo["deps"]}):
        add(uses_bridge[0], uses_bridge[1], "load-order", "it uses WoWBridge, but its .toc does not name it: addons load "
            "in name order, so it may load before WoWBridge and find none (its WB handle stays an empty shell)",
            "add the line ## OptionalDeps: WoWBridge to the .toc (the game reads it at launch: restart it)")

    # the .toc and the XML (for an addon folder)
    if path.is_dir() and toc is not None:
        trel = rel_of(toc)
        want = client_number(addons)
        if tocinfo["interface"] and want not in tocinfo["interface"]:
            add(trel, 0, "toc-interface", f"Interface {', '.join(map(str, tocinfo['interface']))} is not this client's "
                f"({want}): the game lists the addon as out of date", f"## Interface: {want}")
        for n, name in loaded["missing"]:
            add(trel, n, "toc-missing", f"{name} is listed but not there", "", "errors")
        for n, name in loaded["unsure"]:
            report["notes"].append(dict(file=trel, line=n, code="toc-placeholder",
                                        message=f"{name}: a placeholder this check does not fill in (it knows "
                                                f"[Family] and [Game]): not checked", hint=""))
        bindings = folder / "Bindings.xml"                   # the client loads it by itself
        for xml in loaded["xml"] + ([bindings] if bindings.is_file() and _key(bindings) not in reached else []):
            rel = rel_of(xml)
            if _in_library(rel):
                continue
            try:
                ET.fromstring(xml.read_bytes())
            except ET.ParseError as e:
                add(rel, e.position[0] if e.position else 0, "xml", f"not well-formed XML: {e}", "", "errors")
            except OSError:
                pass
        left = sorted((rel_of(p) for p in addon_files(folder) if p.suffix.lower() in (".lua", ".xml")
                       and _key(p) not in reached
                       and not (_key(p.parent) == _key(folder) and p.name.lower().startswith("bindings"))), key=str.lower)
        if not client_reads(folder, toc):
            note("not-loaded", f"the client does not load this addon: it reads only {folder.name}_Camelot.toc, "
                               f"{folder.name}_Mainline.toc or {folder.name}.toc, and the folder has {toc.name} "
                               f"(checked here as if it were read)",
                 f"name it {folder.name}.toc for this client")
        if not tocinfo["loads"]:
            note("not-loaded", f"the client does not load this addon: its ## {tocinfo['left_out_by']} leaves out "
                               f"{GAME_TYPE}", "its files were not checked")
        elif left:
            note("not-loaded", f"{len(left)} files are not loaded on this client ({GAME_TYPE}): no .toc line for it "
                               f"reaches them: {', '.join(left[:20])}" + (", ..." if len(left) > 20 else ""),
                 "they were not checked")
    elif path.is_file() and toc is not None and _key(path) not in reached:
        note("not-loaded", f"{rel_of(path)} is not loaded on this client ({GAME_TYPE}): no .toc line for it reaches it",
             "checked anyway")
    for i, name in enumerate(sorted(blizzard)):
        if i == BLIZZARD_NOTES:
            rest = sorted(blizzard)[i:]
            note("blizzard-ui", f"{len(rest)} more globals are defined by the Blizzard UI: {', '.join(rest[:30])}",
                 "ui_get each for where and when it is defined")
            break
        e, used = blizzard[name]
        addon, load, _ = ui.addon_of(e)
        when = (f"on_demand: needs C_AddOns.LoadAddOn(\"{addon}\")" if load == "on_demand" else "always loaded")
        file, _, line = used[0].rpartition(":")
        report["notes"].append(dict(file=file, line=int(line or 0), code="blizzard-ui",
                                    message=f"{name} is defined by the Blizzard UI: {ui.where(e)} ({addon}, {when})",
                                    hint=(f"before using it: C_AddOns.LoadAddOn(\"{addon}\"), or wait for ADDON_LOADED "
                                          f"with \"{addon}\"; ui_get {name} for its structure" if load == "on_demand"
                                          else f"ui_get {name} for its structure")))
    for name in sorted(left_out)[:BLIZZARD_NOTES]:
        note("blizzard-left-out", f"{name}: {left_out[name]}",
             "the name is guessed from the addon's name; it is nil in this client: api_verify settles it")
    if env_read:
        note("setfenv", f"{len(env_read)} names are read from a function environment set with setfenv, not from the "
                        f"globals: {', '.join(sorted(env_read)[:20])}", "not checked")
    seen = set()
    for level, f in findings:
        key = (f["file"], f["line"], f["code"], f["message"])
        if key in seen:
            continue
        seen.add(key)
        report[level].append(f)
    for level in ("errors", "warnings"):
        report[level].sort(key=lambda f: (f["file"], f["line"]))
    unchecked = [f for f in report["warnings"] if f["code"] == "secret-unchecked"]
    if len(unchecked) > SECRET_WARNINGS:      # a big addon: the first ones, then one note by what may be secret
        rest = unchecked[SECRET_WARNINGS:]
        report["warnings"] = [f for f in report["warnings"] if f not in rest]
        first, count = {}, {}
        for f in rest:
            what = f["message"].split(" may ", 1)[0]
            first.setdefault(what, f"{f['file']}:{f['line']}")
            count[what] = count.get(what, 0) + 1
        whats = sorted(count, key=lambda w: (-count[w], w))
        note("secret-unchecked", f"{len(rest)} more places use values that may be secret in a restricted state, not "
             f"tested first: " + ", ".join(f"{w} ×{count[w]} ({first[w]})" for w in whats[:8])
             + (", …" if len(whats) > 8 else ""), SECRET_UNCHECKED_HINT)
    if report["unresolved"]:
        report["notes"].append(dict(file="", line=0, code="unresolved",
                                    message=f"{len(report['unresolved'])} globals are neither in the API manual nor "
                                            f"defined by this addon (or the addons it depends on): "
                                            f"{', '.join(sorted(report['unresolved'])[:20])}",
                                    hint="they may come from the Blizzard UI or another addon; check asks the running game"))
    report["ok"] = not report["errors"]
    return report


# --- asking the running game ----------------------------------------------------------------------------------------

def live_names(report):
    """the names the running game can settle: unresolved globals, the typos' and the unknown API names (dotted), the
    globals only the exe's Usage strings vouch for"""
    names = set(report["unresolved"]) | set(report.get("unconfirmed", ()))
    for f in report["warnings"]:
        if f["code"] in LIVE_CODES:
            names.add(f["message"].split(" ", 1)[0])
    return sorted(names)


def live_chunk(names, json_lua, lua_str):
    """Lua that answers {name: its type in the game} for global names, dotted ones walked from _G"""
    listed = ", ".join(lua_str(n) for n in names)
    return (json_lua + "\nlocal out = {}\nfor _, n in ipairs({" + listed + "}) do\n"
            "\tlocal v = _G\n\tfor part in n:gmatch(\"[^.]+\") do\n"
            "\t\tif type(v) ~= \"table\" then v = nil break end\n\t\tv = v[part]\n\tend\n"
            "\tout[n] = type(v)\nend\nreturn J(out)\n")


def apply_live(report, types):
    """the report with the game's answers ({name: type}): a name the game has is no finding; one it does not have is
    an error ("undefined": nil when the line runs), a warning where a nil value is guarded there (report["guarded"]);
    for the unresolved names and the ones only the exe's Usage strings vouch for (report["unconfirmed"]) alike"""
    _settle(report, types, "is nil in the running game")
    report["live"] = dict(checked=len(types))
    return report


def apply_seen(report, kept):
    """the report with what the game answered before (seen.many: {name: {type, at}} for live_names), as apply_live
    takes answers: report["seen"] {settled: how many}; the names left are for the live step"""
    def kind(r):          # a name in capitals the game has nothing for is kept as an event it does not know: nil here
        return "nil" if r.get("type") == "event" and r.get("valid") is False else r.get("type")
    types = {n: kind(r) for n, r in (kept or {}).items() if isinstance(r, dict) and r.get("type")}
    if types:
        _settle(report, types, "was nil in the game (kept from an earlier answer: api_verify asks again)")
        report["seen"] = dict(settled=len(types))
    return report


def _settle(report, types, nil):
    def settled(name):
        return types.get(name) not in (None, "nil")
    guarded = report.get("guarded", {})
    nil_guarded = []

    def undefined(names, hint):
        """the names the answer does not have (still to settle); a finding where one the game has as nil is read"""
        left = {}
        for name, where_all in names.items():
            if name not in types:
                left[name] = where_all
                continue
            if settled(name):
                continue
            for where in where_all:
                file, _, line = where.rpartition(":")
                f = dict(file=file, line=int(line or 0), code="undefined", message=f"{name} {nil}",
                         hint=hint(name) if callable(hint) else hint)
                if where in guarded.get(name, ()):
                    nil_guarded.append(dict(f, hint=GUARDED_HINT))
                else:
                    report["errors"].append(f)
        return left
    left = report["unresolved"] = undefined(report["unresolved"], "a typo, or defined nowhere")
    report["unconfirmed"] = undefined(report.get("unconfirmed", {}),
                                      lambda name: PATTERN_HINT if UI_PATTERNS.match(name) else UNCONFIRMED_HINT)
    keep = []
    for f in report["warnings"]:
        name = f["message"].split(" ", 1)[0]
        if f["code"] in LIVE_CODES and name in types:
            if f["code"] == "event-global" and types[name] == "event":
                keep.append(f)                             # (api_verify's word for an event: no global's type)
                continue
            if settled(name):
                continue                                   # the game has it: the manual or our lists did not
            if f"{f['file']}:{f['line']}" in guarded.get(name, ()):     # a near name the client has stays the hint
                hint = f"{f['hint']} ({GUARDED_TYPO})" if f.get("hint", "").startswith("did you mean") else GUARDED_HINT
                keep.append(dict(f, code="undefined", message=f"{name} {nil}", hint=hint))
            else:
                report["errors"].append(dict(f, code="undefined", message=f"{name} {nil}"))
            continue
        keep.append(f)
    report["warnings"] = keep + nil_guarded
    report["guarded"] = {name: where for name, where in guarded.items() if name not in types}
    if not left:
        report["notes"] = [n for n in report["notes"] if n["code"] != "unresolved"]
    for level in ("errors", "warnings"):
        report[level].sort(key=lambda f: (f["file"], f["line"]))
    report["ok"] = not report["errors"]
