"""Agent 接入 on the 扩展 page (Service.access): WuxianKit's tools as agents get them, the apps an agent can be handed,
and the MCP servers that serve agents now (the daemon's own /mcp, and each stdio `wuxian mcp` by its reports).

Needs: the backend the page's own view of WuxianKit reads through (the Service), the program's version and start,
getters of the daemon's /mcp server and of its lazy builder (both set by the server after the service is made), the kit
side (its reads), the local apps (the kit.apps rows the last round read), and link_word / ui_session / addons_dir."""
import asyncio
import copy
import os
import time

from .. import compat, extensions
from .api import ApiError


NEEDS = ("stale", "code_error", "elsewhere")      # the states of a stdio MCP server that the player has to see to


def agent_state(record, version):
    """what a stdio MCP server's report (mcp_report's record) says against this program's version: None (current),
    renewing (under a front, the source changed: a new worker takes over by itself), code_error (that new code does
    not start), elsewhere (under a front, older code that did not change: the agent's entry starts another copy), stale
    (no front, or a front too old, with older or changed code: the agent's session has to start it again)"""
    from ..mcp import front as fronts                 # (the standard library only: no MCP package needed here)
    order = compat.compare(record.get("version"), version)
    older = order is not None and order < 0
    changed = bool(record.get("source_changed"))
    front = record.get("front") if isinstance(record.get("front"), dict) else None
    if record.get("version") is None:
        return "stale"
    if not (older or changed):
        return None
    if front is None or not isinstance(front.get("version"), int) or front["version"] < fronts.FRONT:
        return "stale"
    if changed:
        return "code_error" if isinstance(front.get("failed"), dict) else "renewing"
    return "elsewhere"


class AgentAccess:
    MCP_GONE = 75                             # seconds without a report before a stdio server counts as gone (it reports every 20)

    def __init__(self, *, backend, version, started, mcp, lazy, kitside, apps, link_word, ui_session, addons_dir):
        self.backend, self.version, self.started, self.mcp, self.lazy = backend, version, started, mcp, lazy
        self.kitside, self.apps = kitside, apps
        self.link_word, self.ui_session, self.addons_dir = link_word, ui_session, addons_dir
        self.mcp_reports = {}        # pid -> what a stdio MCP server last reported (mcp_report): the 扩展 page's Agent 接入
        self.kit_view = None         # mcp.kit.KitTools of the page, made when it first looks

    def view_known(self):
        """the daemon's view of WuxianKit that is there now (/mcp's, else the page's own), or None"""
        return getattr(self.mcp(), "kit_tools", None) or self.kit_view

    @staticmethod
    def number(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    @staticmethod
    def word(v):
        return v if isinstance(v, str) else None

    def report_agent(self, a):
        """one agent of a report, as far as it is what Presence makes (anything else left out)"""
        c = a.get("client") if isinstance(a.get("client"), dict) else None
        client = {"name": c["name"], "version": self.word(c.get("version"))} if c and self.word(c.get("name")) else None
        calls, tools = self.number(a.get("calls")), self.number(a.get("tools"))
        return dict(client=client, protocol=self.word(a.get("protocol")), first=self.number(a.get("first")),
                    last=self.number(a.get("last")), listed=self.number(a.get("listed")), calls=int(calls or 0),
                    tools=int(tools) if tools is not None else None, revision=self.word(a.get("revision")))

    def mcp_report(self, body):
        """a stdio MCP server's report (mcp.server.report): kept by its pid until it has been silent MCP_GONE seconds;
        what is not of the report's shape is left out"""
        if not isinstance(body, dict) or not isinstance(body.get("pid"), int) or isinstance(body.get("pid"), bool):
            raise ApiError(400, "bad_request", "pid: the MCP server's process id")
        agents = body.get("agents")
        if agents is not None and not isinstance(agents, list):
            raise ApiError(400, "bad_request", "agents: a list")
        kit = body.get("kit") if isinstance(body.get("kit"), dict) else None
        tools = self.number((kit or {}).get("tools"))
        record = dict(pid=body["pid"], version=self.word(body.get("version")), started=self.number(body.get("started")),
                      source_changed=body.get("source_changed") is True,
                      agents=[self.report_agent(a) for a in agents or [] if isinstance(a, dict)][:20],
                      kit=None if kit is None else dict(tools=int(tools or 0), revision=self.word(kit.get("revision"))),
                      worker=self.number(body.get("worker")), where=self.report_where(body.get("where")),
                      front=self.report_front(body.get("front")), seen=time.time())
        kept = self.mcp_reports.get(record["pid"])
        if kept is not None and kept.get("worker") != record["worker"] and (kept.get("started") or 0) > (record["started"] or 0):
            return dict(ok=True, kit=self.kit_etag())       # a worker its front has replaced, reporting once more
        self.mcp_reports[record["pid"]] = record
        self.forget_silent()
        return dict(ok=True, kit=self.kit_etag())

    def report_where(self, w):
        """where a stdio MCP server's code comes from: {package, executable, pythonpath}, strings or None"""
        if not isinstance(w, dict):
            return None
        return {k: self.word(w.get(k))[:400] if self.word(w.get(k)) else None for k in ("package", "executable", "pythonpath")}

    def report_front(self, f):
        """the front a stdio MCP server runs under: {version, started, swaps, failed: {at, error} or None}, or None"""
        if not isinstance(f, dict) or not isinstance(f.get("version"), int) or isinstance(f.get("version"), bool):
            return None
        failed = f.get("failed") if isinstance(f.get("failed"), dict) else None
        if failed is not None:
            failed = dict(at=self.number(failed.get("at")), error=(self.word(failed.get("error")) or "")[:1500])
        return dict(version=f["version"], started=self.number(f.get("started")), swaps=int(self.number(f.get("swaps")) or 0),
                    failed=failed)

    def kit_etag(self):
        """the etag of the daemon's WuxianKit table now (mcp/kit_shared.py), for a stdio server's report: another one
        than it has, it fetches the table again; None before the daemon has a view"""
        view = self.view_known()
        if view is None:
            return None
        from ..mcp import kit_shared
        try:
            return kit_shared.etag_of(view)
        except Exception:                            # never the report's failure
            return None

    async def kit_table(self, etag=None, refresh=False):
        """the shared table of WuxianKit (GET /api/kit/table): None while it is `etag` (the route answers 304)"""
        from ..mcp import kit_shared
        wire = await kit_shared.wire_of(await self.page_kit(), refresh)
        return None if etag is not None and etag == wire["etag"] else wire

    async def kit_docs(self, extension=None, skill=None, arguments=None):
        """wk_docs (POST /api/kit/docs): the overview, an extension's docs or a skill, as the daemon's view writes it"""
        from ..mcp import kit_shared
        return await kit_shared.docs_of(await self.page_kit(), extension, skill, arguments)

    async def kit_prompt(self, name, arguments=None):
        """a skill as a prompt (POST /api/kit/prompt), filled in by the daemon's view"""
        from ..mcp import kit_shared
        return await kit_shared.prompt_text(await self.page_kit(), name, arguments)

    def forget_silent(self):
        now = time.time()
        for pid, record in list(self.mcp_reports.items()):
            if now - record["seen"] > self.MCP_GONE:
                self.mcp_reports.pop(pid, None)

    def agents_seen(self):
        """{seen, stale, procs}: the agents of the MCP servers that serve them now, how many stdio ones the player has to
        see to (agent_state: stale, code_error, elsewhere; renewing ones take new code by themselves), and those
        [{pid, state, version, client, package, pythonpath, error}]"""
        stale = seen = 0
        procs = []
        now = time.time()
        for record in list(self.mcp_reports.values()):
            if now - record.get("seen", now) > self.MCP_GONE:
                continue
            seen += max(1, len(record.get("agents") or []))
            state = agent_state(record, self.version)
            if state in NEEDS:
                stale += 1
                agent = next((a for a in record.get("agents") or [] if isinstance(a, dict) and a.get("client")), None)
                w, f = record.get("where") or {}, record.get("front") or {}
                procs.append(dict(pid=record.get("pid"), state=state, version=record.get("version"),
                                  client=(agent or {}).get("client"), package=w.get("package"),
                                  pythonpath=w.get("pythonpath"), error=(f.get("failed") or {}).get("error")))
        presence = getattr(self.mcp(), "presence", None)
        if presence is not None:
            try:
                seen += len(presence.view())
            except Exception:
                pass
        return dict(seen=seen, stale=stale, procs=procs[:5])

    def kit_views(self):
        """the views of the game's WuxianKit the daemon keeps: its own /mcp's (shared with the 扩展 page)"""
        kit = getattr(self.mcp(), "kit_tools", None)
        return [k for k in (kit, self.kit_view) if k is not None]

    def kit_changed(self):
        """(any thread) WuxianKit may be another now (a new UI session, an install or a removal): the views ask the
        game again at their next look"""
        for kit in self.kit_views():
            kit.stale = True

    async def agent_access(self, refresh=False):
        """{kit: the game's WuxianKit as the agents' tools come from it (None: none, or never seen), kit_state (running;
        cached: the game away, the last one kept; absent: not in the AddOns folder; stopped: installed but not running;
        unknown: the game away and none seen), kit_addon: what the game folder holds of it ({there, version}; None: no game
        folder), servers: the MCP servers that serve agents now, a row per agent, each with its state against this program
        and that kit}. The kit is /mcp's own view of it (the page's own when there is no /mcp): read from the game when it
        is online, else the manifest kept on disk. An extension's tools are its capabilities'; wk_docs, wk_wait and
        wk_propose go with WuxianKit's own (kit). Asked before /mcp is built, it has it built now and waits: its view of the
        kit is the one to use, and the mcp package is not imported on this loop. While the link stands by the game is
        not asked (the page asks every 20 s, and each ask from standby opens a session): what the view knows answers,
        until refresh (the player's 刷新) or a session that is open anyway"""
        from ..mcp import kit_table
        view = await self.page_kit()
        if refresh:
            view.stale = True
        asked = refresh or self.link_word() != "standby"
        await view.current(wait=True, ask=asked)
        try:
            addons = self.addons_dir()
        except ApiError:
            addons = None
        kit_addon = None
        if addons is not None:                               # installed but not running: disabled, or a restart away
            there, version = await asyncio.to_thread(extensions.installed, addons, kit_table.ADDON)
            kit_addon = dict(there=there, version=version)
        manifest, kit = view.manifest, None
        if manifest:
            exts, names = [], set(view.ids.values())
            for eid, ext in view.exts.items():               # the view's: what it could read of the manifest
                caps = [c for c in ext.get("capabilities") or [] if isinstance(c, dict) and c.get("id") in names]
                exts.append(dict(id=eid, title=kit_table.text(ext.get("title")) or None, version=self.word(ext.get("version")),
                                 addon=self.word(ext.get("addon")), builtin=bool(ext.get("builtin")),
                                 state=self.word(ext.get("state")),
                                 tools=[dict(name=kit_table.tool_name(c["id"]), cap=c["id"], kind=c.get("kind"),
                                             label=kit_table.kind_label(c)[0], title=kit_table.text(c.get("title")) or None)
                                        for c in caps]))
            general = [dict(name=t.name, cap=None, kind=None, label="Proposal" if t.name == kit_table.PROPOSE.name else "Read",
                            title=t.title) for t in view.tools if t.name not in view.ids]
            own = next((e for e in exts if e["id"] == "kit"), None)
            if own is None:
                own = dict(id="kit", title=None, version=self.word(manifest.get("kit")), addon=None, builtin=True,
                           state="on", tools=[])
                exts.insert(0, own)
            own["tools"] += general
            kit = dict(version=self.word(manifest.get("kit")), protocol=manifest.get("protocol"),
                       revision=self.word(manifest.get("revision")), language=self.word(manifest.get("language")),
                       tools=len(view.tools), extensions=exts, source="cache" if view.away or view.checked is None else "game",
                       newer=bool(kit_table.newer(manifest)))
        if kit is not None:
            kit_state = "cached" if kit["source"] == "cache" else "running"
        elif view.away or (not asked and view.checked is None and (kit_addon or {}).get("there")):
            kit_state = "unknown"                            # (standing by, never asked: not known whether it runs)
        else:
            kit_state = "stopped" if kit_addon and kit_addon["there"] else "absent"
        self.forget_silent()
        rows = []
        for record in list(self.mcp_reports.values()):
            for agent in record["agents"] or [None]:          # a process no agent has talked to yet: one row
                rows.append(self.access_row("stdio", record, agent, kit))
        local = self.mcp()
        if local is not None and getattr(local, "presence", None) is not None:
            record = dict(pid=os.getpid(), version=self.version, started=round(self.started), source_changed=False)
            for agent in local.presence.view():
                rows.append(self.access_row("http", record, agent, kit))
        rows.sort(key=lambda r: -(r["last"] or 0))
        return dict(kit=kit, kit_state=kit_state, kit_addon=kit_addon, servers=rows, program=self.version, now=time.time())

    async def page_kit(self):
        """the view of the game's WuxianKit the pages read: /mcp's own (had built now when it is not yet: its view is the
        one to use, and the mcp package is not imported on this loop), else one of the pages' own"""
        lazy = self.lazy()
        if lazy is not None and not lazy.built.is_set():
            lazy.wanted.set()
            await lazy.built.wait()
        from ..mcp import kit as kit_tools
        view = getattr(self.mcp(), "kit_tools", None)
        if view is None:
            if self.kit_view is None:
                self.kit_view = kit_tools.KitTools(self.backend)
            view = self.kit_view
        return view

    async def kit_apps(self, refresh=False):
        """WuxianKit's apps for the 接入 Agent page: {online, apps: [{id, title, by, addon, temp (a temporary app: an
        agent's, not remembered), prompt, start (the line that hands the app to an agent; None: it has no prompt, or a
        WuxianKit before it), on, blocked (why it cannot start while off), extension {id, title, on} | None, skill
        {name, title, description, needs, mcp} | None}]}. online: the game's WuxianKit answered kit.apps; else the apps
        of the manifest kept on disk (none without one), on and blocked None. blocked comes from kit.apps (WuxianKit
        0.6), never from kit.app.status: that is the agent's
        heartbeat and would keep the app alive. The skill is the one the app's prompt names in the app's docs folder
        (the manifest says it, kit.apps does not), else the one wk_docs gives by that name; the extension, the app's
        own as kit.apps and the manifest say it. While the link stands by the game is not asked (as agent_access): the
        rows the last round read in this UI session answer, their on as kit.app events said it since, until refresh"""
        from ..mcp import kit_table
        view = await self.page_kit()
        if refresh:
            view.stale = True
        asked = refresh or self.link_word() != "standby"
        manifest = await view.current(wait=True, ask=asked)
        live = None
        seen = self.apps.apps_seen
        if manifest and not asked and seen is not None and seen[0] == self.ui_session():
            live = copy.deepcopy(seen[1])
        elif manifest and not view.away and asked:
            try:
                live = await self.kitside.kit_read("kit.apps")
            except ApiError:                                 # the game away, or it runs no WuxianKit
                live = None
            if not isinstance(live, list):
                live = None
        known = {a["id"]: a for a in kit_table.apps_of(manifest)}
        rows = kit_table.apps_of({"apps": live}) if live is not None else list(known.values())
        states = {a.get("id"): a for a in live or [] if isinstance(a, dict)}
        skills = await view.skills() if manifest else []
        out = []
        for a in rows:
            kept = known.get(a["id"]) or {}
            state = states.get(a["id"]) or {}
            on = state.get("on") if isinstance(state.get("on"), bool) else None
            blocked = state.get("blocked") if isinstance(state.get("blocked"), str) else None
            eid, docs = a["extension"] or kept.get("extension"), a["docs"] or kept.get("docs")
            skill = None
            if a["prompt"]:
                skill = (next((s for s in skills if docs and s["docs"] == docs and s["name"] == a["prompt"]), None)
                         or next((s for s in skills if s["prompt"] == a["prompt"]), None))
            ext = view.exts.get(eid) if eid else None
            start = a["start"] or kept.get("start")
            out.append(dict(id=a["id"], title=a["title"], by=self.word(a["by"]), addon=a["addon"], temp=a["temp"], prompt=a["prompt"], start=start, on=on, blocked=blocked,
                            extension=None if ext is None else dict(
                                id=ext.get("id"), title=kit_table.text(ext.get("title")) or ext.get("id"),
                                on=ext.get("state") == "on"),
                            skill=None if skill is None else dict(
                                name=skill["prompt"], title=skill["title"], description=skill["description"],
                                needs=list(skill["needs"]), mcp=[dict(m) for m in skill["mcp"]])))
        return dict(online=live is not None, apps=out)

    def access_row(self, kind, record, agent, kit):
        """one agent of an MCP server (a Presence record; None: a server no agent has talked to yet), and its state: stale,
        code_error, elsewhere, renewing (agent_state: older or changed code), unlisted (it has not asked for the
        tools yet), no_kit (the tools it got have no wk_ ones though the game has WuxianKit), behind (they came from
        another manifest, or the game runs no WuxianKit any more: an agent that hears of list changes lists them again on
        its own, others need a restart), current. What it got is its last tool list"""
        agent = agent or {}
        got = dict(tools=agent.get("tools"), revision=agent.get("revision")) if agent.get("listed") else None
        renew = agent_state(record, self.version) if kind == "stdio" else None
        if renew is not None:
            state = renew
        elif got is None:
            state = "unlisted"
        elif kit is not None and not kit["newer"] and not got.get("tools"):
            state = "no_kit"
        elif got.get("revision") != kit["revision"] if kit is not None else got.get("tools"):
            state = "behind"
        else:
            state = "current"
        client = agent.get("client") if isinstance(agent.get("client"), dict) else None
        w, f = record.get("where") or {}, record.get("front") or {}
        return dict(kind=kind, pid=record.get("pid"), version=record.get("version"), started=record.get("started"),
                    worker=record.get("worker"), package=w.get("package"), pythonpath=w.get("pythonpath"),
                    front=bool(f), swaps=f.get("swaps") or 0, error=(f.get("failed") or {}).get("error"),
                    client=client, protocol=agent.get("protocol"), first=agent.get("first"), last=agent.get("last"),
                    calls=agent.get("calls") or 0, listed=agent.get("listed"), tools=(got or {}).get("tools"),
                    revision=(got or {}).get("revision"), state=state)
