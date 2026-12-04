"""What WuxianKit the game runs (Service.kitside): its version as this game process said it (kit.ready, else asked
when the link came up: kit_asked), whether the game runs none, whether it is one the local side works with
(KIT_NEEDS), and the manifest known without asking the game (a view's, the kit cache's, the one kept on disk), with
what is read from it (its rules and quiet topics, its extension ids, its extensions' game halves).

Needs: call_exposed (the service's: a late lookup, a test's stand-in counts), the kit cache, a getter of the daemon's
view of WuxianKit (mcp/kit.py KitTools, None before one is made), the quiet topics, and link_is_up / link_word."""
import json

from ..local import manifest as local_manifest
from .api import ApiError
from .kitcache import KIT, KIT_CALL_MS, KIT_LONG_MS
from .quiet import base_of as quiet_base

KIT_NEEDS = local_manifest.DRIVER_KIT   # the WuxianKit the local side works with: an older one in the game is told
                             # nothing of the local extensions (no list, no apps, no reports), and status says it is outdated
NO_KIT = "has no WoWBridge handle"   # in a call_failed of a call of WuxianKit: the game runs none
KIT_MOST = 256 * 1024        # bytes an answer of WuxianKit may be when the daemon itself asks, or an agent's tool
                             # (call_exposed's most: without it an answer may be 16 MB, and is waited for as long)


class KitSide:
    def __init__(self, *, call_exposed, kit_cache, view, quiet, link_is_up, link_word):
        self.call_exposed, self.kit_cache, self.view, self.quiet = call_exposed, kit_cache, view, quiet
        self.link_is_up, self.link_word = link_is_up, link_word
        self.kit_seen = None             # the version of the WuxianKit in the game as this game process said it (its
                                         # kit.ready, else its manifest read when the link came up); None: not known
        self.kit_missing = False         # this game answered that it runs no WuxianKit (kit_asked): it is told nothing
        self.kit_heard = 0               # kit.ready events heard: kit_asked keeps its answer only if none came
        self.manifest_read = None        # ((path, mtime_ns, size), manifest): kit_manifest_known's disk read

    def ready(self, data):
        """(any thread) a kit.ready: the version it says (a login or a reload of this game process)"""
        version = data.get("version") if isinstance(data, dict) else None
        self.kit_seen = version if isinstance(version, str) and version else None
        self.kit_missing = False
        self.kit_heard += 1

    def game_gone(self):
        """(worker thread) the game process went: which WuxianKit the next one runs is not known"""
        self.kit_seen, self.kit_missing = None, False

    def kit_outdated(self):
        """{needs, has} while the WuxianKit this game process runs is older than KIT_NEEDS (status's kit.outdated:
        the App says so and offers the update), else None: none seen in this game process, one that is new enough,
        or a version that is no row of numbers (a development build: not judged)"""
        has = self.kit_seen
        if local_manifest.unmet({"kit": KIT_NEEDS}, kit=has):
            return dict(needs=KIT_NEEDS, has=has)
        return None

    def kit_status(self):
        """status's kit: {version: of the WuxianKit this game process runs, None while none was seen}, and, only
        while that one is too old, outdated: {needs, has}"""
        old = self.kit_outdated()
        return dict(version=self.kit_seen, **({"outdated": old} if old else {}))

    async def kit_asked(self):
        """(reconcile_local_apps) the version of the WuxianKit in the game when no kit.ready of this game process
        said it (this program started while the game ran on): its manifest's, the one known when its revision is
        still the game's, else read from the game; kept as kit_seen. None: no WuxianKit answers (kit_missing: the
        game said it runs none: not installed, disabled, or loaded before WoWBridge)"""
        if self.kit_seen is not None:
            return self.kit_seen
        heard = self.kit_heard
        try:
            said = await self.kit_read("kit.revision")
            self.kit_missing = False
            revision = said.get("revision") if isinstance(said, dict) else None
            manifest = self.kit_manifest_known()
            if not (isinstance(manifest, dict) and revision is not None and manifest.get("revision") == revision):
                manifest = await self.kit_read("kit.manifest")
        except ApiError as e:
            if e.code == "call_failed" and NO_KIT in str(e.message or "") and self.kit_heard == heard:
                self.kit_missing = True
            return self.kit_seen
        if self.kit_heard != heard:           # a kit.ready came meanwhile: its word is the later one
            return self.kit_seen
        version = manifest.get("kit") if isinstance(manifest, dict) else None
        self.kit_seen = version if isinstance(version, str) and version else None
        return self.kit_seen

    async def kit_read(self, name, args=None):
        """a read of WuxianKit for the pages (neither counted nor listed in the game): its result"""
        cached = name in ("kit.revision", "kit.manifest")       # (what the kit cache answers: asked without most)
        ms = KIT_LONG_MS if name == "kit.manifest" else KIT_CALL_MS   # (a manifest is some 56 KB: 11 s at p50)
        answer = await self.call_exposed(KIT, name, args, ms, shared=True, **({} if cached else {"most": KIT_MOST}))
        return (answer or {}).get("result")

    async def kit_revision(self, fresh=False):
        """WuxianKit's revision now (the hash of its manifest, which has every app's declaration), as the kit cache
        knows it from the last minute (its events say each change), else read; fresh: read from the game (right
        after a declaration of ours the cache may still have the one before). None when it cannot be read"""
        try:
            if fresh:
                said = ((await self.call_exposed(KIT, "kit.revision", None, KIT_CALL_MS, shared=True, most=KIT_MOST))
                        or {}).get("result")
            else:
                said = await self.kit_read("kit.revision")
        except ApiError:
            return None
        revision = said.get("revision") if isinstance(said, dict) else None
        return revision if isinstance(revision, str) and revision else None

    def kit_manifest_used(self, manifest):
        """(a view of WuxianKit, start) the manifest of the game's WuxianKit in force (None: none): what WuxianKit
        enforces (its limits, I2: local/validate.py rules) and which extensions are its own (builtin / official)
        are read from it (local/manifest.py use_kit), and the topics the game need not ring for (its quiet topics
        and the events it marks quiet: daemon/quiet.py); without them, the built-in ones"""
        local_manifest.use_kit(manifest)
        self.quiet.use(quiet_base(manifest))

    def kit_manifest_known(self):
        """the WuxianKit manifest known now without asking the game: a view's, the kit cache's newest, the one kept on
        disk; None"""
        manifest = getattr(self.view(), "manifest", None)
        if isinstance(manifest, dict):
            return manifest
        kept = list(self.kit_cache.manifests.values())
        if kept:
            return kept[-1]
        from ..paths import state_dir
        path = state_dir() / "kit-manifest.json"
        try:                                  # (each round asks: read again only when the file changed)
            st = path.stat()
            mark = (str(path), st.st_mtime_ns, st.st_size)
            if self.manifest_read is not None and self.manifest_read[0] == mark:
                return self.manifest_read[1]
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        manifest = manifest if isinstance(manifest, dict) else None
        self.manifest_read = (mark, manifest)
        return manifest

    def kit_extension_ids(self):
        """(the local host's taken) the ids of the extensions WuxianKit lists in the manifest known now, each with
        the addon that brings it ({id: addon}): a local extension that is not registered yet cannot have one of them,
        but for one in the game only whose own addon it is; {} when no manifest is known"""
        manifest = self.kit_manifest_known() or {}
        return {x["id"]: x.get("addon") for x in manifest.get("extensions") or []
                if isinstance(x, dict) and isinstance(x.get("id"), str)}

    def game_side_known(self):
        """(the local host's game_side) what the game says of the extensions' game halves now: {online: the game can
        be reached (the link is up, or stands by: a call opens a session), extensions: {id: {addon, state, version,
        and an addon's gate, unmet, built, floor: why WuxianKit did not load it (outdated / too_old)}} as the WuxianKit
        manifest known now lists them}"""
        manifest = self.kit_manifest_known() or {}
        keys = ("addon", "state", "version", "gate", "unmet", "built", "floor")
        return dict(online=bool(self.link_is_up()) or self.link_word() == "standby",
                    extensions={x["id"]: {k: x.get(k) for k in keys}
                                for x in manifest.get("extensions") or []
                                if isinstance(x, dict) and isinstance(x.get("id"), str)})

    def kit_version_known(self):
        """(the local host's kit_version) the version of WuxianKit in the manifest known now (its kit), or None"""
        version = (self.kit_manifest_known() or {}).get("kit")
        return version if isinstance(version, str) and version else None

    @staticmethod
    def kit_kind(manifest, cap):
        """the kind of a capability of the game's WuxianKit as its manifest says (one that answers with a proposal,
        proposes, counts as do); None when no extension that is on has it"""
        for ext in (manifest or {}).get("extensions") or []:
            if not isinstance(ext, dict) or ext.get("state") != "on":
                continue
            for c in ext.get("capabilities") or []:
                if isinstance(c, dict) and c.get("id") == cap:
                    return "do" if c.get("proposes") else c.get("kind")
        return None
