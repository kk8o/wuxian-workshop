"""The version report (Service.version_report; compat.py judges): what runs, what is installed, what is needed, and
the one step to take first. versions_snapshot gathers what the daemon knows now (this program and its update feed,
WoWBridge, WuxianKit, the extension addons its manifest reports, the catalog, the local extensions, the agents' MCP
servers), versions() is compat.judge over it (status's versions).

Needs: the program's version, a getter of the updater, the AddOns folder and the running WoWBridge's version (late
callables), the kit side (KitSide), the extension catalog, the local host (its version_rows), the agents' count
(AgentAccess.agents_seen) and a note function. Blocking: it reads .toc files, so callers run it off the loop."""
import asyncio
import time
from pathlib import Path

from .. import compat, extensions
from .kitside import KIT_NEEDS

LOCAL_KEPT = 30.0            # seconds the local extensions read for status's versions stand at most (a change of
                             # theirs, local_changed, forgets them at once)


class VersionReport:
    def __init__(self, *, version, updater, addons, bridge, kitside, catalog, local, agents, note):
        self.version, self.updater_of, self.game_addons_known, self.bridge_running = version, updater, addons, bridge
        self.kitside, self.ext_catalog, self.local, self.agents, self.note = kitside, catalog, local, agents, note
        self.versions_local = None       # (time.monotonic(), [what versions_snapshot needs of each local extension])
        self.versions_failed = None      # the message of versions()'s last failure: said once in the journal

    def versions_snapshot(self, light=False):
        """(compat.judge's input) what the daemon knows now: this program and its update feed (its latest, and the
        updater's state: what update_app's text tells the player to click), WoWBridge (its HELLO
        against its .toc), WuxianKit (kit_seen against its .toc; its floor: the running one's manifest's, else its
        .toc's X-WuxianKit-Floor), the extension addons the game's WuxianKit reports
        (their rows' toc / needs / unmet, WuxianKit 0.10.0 on; only from the manifest of the WuxianKit this game process
        runs), the catalog's addons, the local extensions and the agents' MCP servers (light: none of these three, for
        an error's hint of WoWBridge). Reads .toc files (compat.toc_facts keeps them till they change): call it off
        the loop"""
        addons = self.game_addons_known()
        updater = self.updater_of()
        up = updater.status() if updater is not None else {}
        folders = {}

        def look(name, running=None):
            key = name.lower()
            if key not in folders:
                facts = compat.toc_facts(Path(addons) / name) if addons and extensions.FOLDER.match(name) else None
                folders[key] = (name, dict(there=facts is not None, installed=(facts or {}).get("version"),
                                           running=None, needs=(facts or {}).get("needs") or {},
                                           title=(facts or {}).get("title"),
                                           extension=bool((facts or {}).get("extension"))))
                if key == compat.KIT.lower():
                    folders[key][1]["floor"] = (facts or {}).get("floor")
            f = folders[key][1]
            if f["running"] is None and isinstance(running, str) and running:
                f["running"] = running
            return f

        look(compat.BRIDGE, self.bridge_running())
        kit = look(compat.KIT, self.kitside.kit_seen)
        found = []                           # the extension addons the game's WuxianKit reports
        manifest = self.kitside.kit_manifest_known() if self.kitside.kit_seen else None
        if isinstance(manifest, dict) and manifest.get("kit") == self.kitside.kit_seen:
            kit["floor"] = compat.needs_version(manifest.get("floor"))   # the running one's (None: it has none)
            for row in manifest.get("extensions") or []:
                folder = row.get("addon") if isinstance(row, dict) else None
                if not isinstance(folder, str) or not folder or folder.lower() == compat.KIT.lower():
                    continue
                f = look(folder, row.get("toc"))
                if not f["there"] and not f["needs"]:
                    f["needs"] = compat.clean_needs(row.get("needs"))
                for u in row.get("unmet") or []:              # what the game read of the folders it needs
                    if isinstance(u, dict) and isinstance(u.get("name"), str) and u["name"].lower() != compat.WORKSHOP:
                        look(u["name"], u.get("has"))
                if folder not in found:
                    found.append(folder)
        catalog, local = [], []
        if not light:
            catalog = [dict(id=e["id"], folder=e["folder"], version=e["version"], title=e.get("title"),
                            needs=compat.needs_of(e)) for e in self.ext_catalog.addons]
            for e in catalog:
                look(e["folder"])
            local = self.versions_local_rows()
            for x in local:
                for folder in x["addons"]:
                    look(folder)
        for _, f in list(folders.values()):                   # the folders that are needed: what is there of them
            for name in list(f["needs"]):
                if name.lower() != compat.WORKSHOP:
                    look(name)
        return dict(app=dict(version=self.version, latest=(up or {}).get("latest"), update=(up or {}).get("state")),
                    kit_needs=KIT_NEEDS,
                    folders=dict(folders.values()), catalog=catalog, extensions=found, local=local,
                    agents=None if light else self.agents())

    def versions_local_rows(self):
        """the local extensions as versions_snapshot needs them: [{id, title, version, requires, addons}]
        (Host.version_rows: a light read of their manifests), kept till they change (local_changed) or LOCAL_KEPT s at
        most"""
        kept = self.versions_local
        if kept is not None and 0 <= time.monotonic() - kept[0] < LOCAL_KEPT:
            return kept[1]
        try:
            out = self.local.version_rows()   # the manifests alone, not Host.rows() (no game side, no checks)
        except Exception:                     # (an extensions.json that cannot be read: its own error says so)
            out = []
        self.versions_local = (time.monotonic(), out)
        return out

    def versions(self, focus=None, light=False):
        """status's versions: compat.judge over versions_snapshot (blocking: it reads .toc files). focus: one item's
        step alone in next"""
        try:
            report = compat.judge(self.versions_snapshot(light=light), focus)
        except Exception as e:                # never status's failure: said in the journal (once), the report empty
            said = f"versions: {type(e).__name__}: {e}"
            if said != self.versions_failed:
                self.versions_failed = said
                self.note(said)
            return dict(next=None, items=[])
        self.versions_failed = None
        return report

    async def version_hint(self, item):
        """the judge's sentence for one item ("wowbridge"): what a version-related error about it ends with; None
        while that item is fine. Off the loop: the judge reads .toc files"""
        step = (await asyncio.to_thread(self.versions, item, True))["next"]
        return step["text"] if step else None

    def local_verdict(self, eid):
        """(the local host's verdict) the version report's sentence for a local extension (its item's text, I-B) when
        that item is not fine, else None. Blocking: it reads .toc files"""
        report = self.versions()
        item = next((i for i in report.get("items") or [] if i.get("kind") == "local"
                     and i.get("id") in (eid, f"local:{eid}") and i.get("state") in compat.SEVERITY), None)
        return (item or {}).get("text") or None

    def kit_judged(self, addons=None):
        """the WuxianKit a catalog entry's needs are judged by: the newer of the one this game process runs and the one
        installed (an update in place counts: the game loads both at its next start), a development build of either
        when there is one (compat.gate_has: not judged); None: neither known"""
        if addons is None:
            addons = self.game_addons_known()
        installed = extensions.installed(addons, compat.KIT)[1] if addons else None
        return compat.gate_has(self.kitside.kit_seen, installed)

    def install_gate(self, entry):
        """(blocking) whether the catalog entry may be installed: None, or compat.install_gate's {code, text, unmet}"""
        if compat.needs_of(entry) == {}:
            return None
        return compat.install_gate(self.versions_snapshot(), entry)
