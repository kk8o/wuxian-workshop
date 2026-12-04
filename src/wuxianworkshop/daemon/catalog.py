"""The extension catalog on the 扩展 page (Service.catalog; extensions.py reads and installs): the catalog's addons
and what the game folder holds of each, installing and removing them.

Needs: the catalog, the version report (its install gate and the WuxianKit judged), addons_dir (late), a callable that
tells the daemon's views of WuxianKit to look again (AgentAccess.kit_changed) and a note function."""
import asyncio
import time

from .. import compat, extensions
from ..local import manifest as local_manifest
from ..local import summary as local_summary
from .api import ApiError


class CatalogPage:
    CATALOG_AGE = 600                         # seconds a catalog read stands before the page's next look reads it again
                                              # (and between two of the daemon's own reads: catalog_check)

    def __init__(self, *, catalog, report, addons_dir, kit_changed, note):
        self.ext_catalog, self.report, self.addons_dir = catalog, report, addons_dir
        self.kit_changed, self.note = kit_changed, note

    def catalog_check(self):
        """(the background reads, Scheduler: every CATALOG_AGE) the extension catalog read again unless a look of the
        page did that in the last half of CATALOG_AGE; what was read before stands when it fails. The version report
        follows at once (versions_snapshot reads the catalog in memory)"""
        cat = self.ext_catalog
        if cat.checked is None or not 0 <= time.time() - cat.checked < self.CATALOG_AGE / 2:
            cat.refresh()

    async def extensions(self, refresh=False):
        """the extension catalog's addons and what the game folder holds of each: {catalog: {url, updated, checked,
        error}, addons: [the catalog's entry with there, installed (its .toc's version), state, missing (the folders
        it needs that are not there) and, for needs_app / needs_kit, gate (install_gate's {code, text, unmet} or
        None)], addons_dir, app, detected}. detected: the addons in the game's AddOns that give
        WuxianKit an extension and that neither the catalog lists nor a local extension put there, read from the
        folder (the game need not run): [their summary (local/summary.py of_addon) with official: the extension is
        one of WuxianKit's own]"""
        cat = self.ext_catalog
        if refresh or cat.checked is None or time.time() - cat.checked > self.CATALOG_AGE:
            await asyncio.to_thread(cat.refresh)
        try:
            addons = self.addons_dir()
        except ApiError:
            addons = None

        def look():
            out, kit, snap = [], self.report.kit_judged(addons), None
            for e in cat.addons:
                there, version = extensions.installed(addons, e["folder"]) if addons else (False, None)
                row = dict(e, there=there, installed=version, state=extensions.state_of(e, there, version, kit),
                           missing=extensions.missing(addons, e) if addons else [])
                if row["state"] in ("needs_app", "needs_kit") and compat.needs_of(e):   # the install gate's verdict
                    snap = snap or self.report.versions_snapshot()
                    row["gate"] = compat.install_gate(snap, e)
                out.append(row)
            return out

        def found():
            if not addons:
                return []
            return local_summary.detected(addons, skip=[e["folder"] for e in cat.addons],
                                          official=local_manifest.kit_extensions())
        return dict(catalog=cat.status(), addons=await asyncio.to_thread(look), addons_dir=str(addons) if addons else None,
                    app=extensions.app_version(), detected=await asyncio.to_thread(found))

    async def extension(self, action, ext_id):
        """install (an update too) or remove an addon of the catalog: {action, result, addon (as extensions() lists it)}.
        An install downloads the catalog's zip and checks it before anything in the game folder changes"""
        if action not in ("install", "remove"):
            raise ApiError(400, "bad_request", "action: install or remove")
        if not isinstance(ext_id, str) or not ext_id:
            raise ApiError(400, "bad_request", "id: an addon of the extension catalog")
        cat = self.ext_catalog
        entry = cat.get(ext_id) if cat.checked is not None else None   # only kept on disk (load): read it first
        if entry is None:
            await asyncio.to_thread(cat.refresh)
            entry = cat.get(ext_id)
        if entry is None:
            raise ApiError(404, "no_such_extension", f"{ext_id!r} is not in the extension catalog")
        addons = self.addons_dir()
        if action == "install":
            gate = await asyncio.to_thread(self.report.install_gate, entry)
            if gate is not None:                  # needs_app: a newer 无限工坊 first; needs_kit: a newer WuxianKit
                raise ApiError(409, gate["code"], gate["text"], unmet=gate["unmet"])
            if extensions.state_of(entry, False, None) == "needs_app":      # a min_app the judge cannot read
                raise ApiError(409, "needs_app", f"{entry['id']} {entry['version']} needs 无限工坊 {entry['min_app']} or later")
            need = extensions.missing(addons, entry)
            if need:
                raise ApiError(409, "needs_addons", f"{entry['id']} needs {', '.join(need)} in the game first")
            try:
                raw = await asyncio.to_thread(cat.download, entry)
            except (OSError, ValueError, extensions.CatalogError) as e:
                raise ApiError(502, "download_failed", str(e) or type(e).__name__) from None
            from ..installer.addons import client_interface
            interface = client_interface(addons.parent.parent)[1]
            work = (extensions.install, addons, entry, raw, interface)
        else:
            work = (extensions.remove, addons, entry)
        try:
            result = await asyncio.to_thread(*work)
        except extensions.NotKept as e:
            raise ApiError(409, "folder_not_kept", str(e)) from None
        except extensions.CatalogError as e:
            raise ApiError(422, "bad_package", str(e)) from None
        except OSError as e:
            raise ApiError(500, "extension_failed", f"{type(e).__name__}: {e}") from None
        if action == "remove" and result.get("removed") and entry["folder"] == "WuxianKit":
            from ..mcp.kit import forget_cached
            forget_cached()                        # its tools go with it, in every agent's session
        if entry["folder"] == "WuxianKit":
            self.kit_changed()
        self.report.versions_local = None
        self.note(f"extension {entry['id']}: {action} {entry['version'] if action == 'install' else ''}"
                  f" ({entry['folder']}, kept #{result.get('kept')})")
        listing = await self.extensions()
        return dict(action=action, result=result, addon=next((a for a in listing["addons"] if a["id"] == ext_id), None))
