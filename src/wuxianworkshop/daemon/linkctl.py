"""The link's setting and who holds it (Service.linkctl): link_mode "auto" keeps a session always while an app that
wants the link live runs (its link "live": the holders), "always" keeps one always. The worker's loop is told when that,
or the titles of the holders, changed (link_settings: the addon's panel names them). Needs only the worker (a getter:
tests put another one in) and a note function."""
import threading
import time

from ..transport.link import IDLE

# the settings' link_mode: "auto" a session always while an app that wants it runs (its link "live"), else one while
# things pass; "always" a session always. Anything else that is kept (0.9.14's "demand") is read as "auto"
LINK_MODES = ("auto", "always")
HOLD_KEPT = 900.0            # seconds after the game exited (or another process came) that the apps which held the link
                             # still hold it, till kit.apps says which run in the new one: then openings that failed give
                             # them up


class LinkControl:
    def __init__(self, worker, note):
        self.worker_of, self.note = worker, note
        self.link_mode = "auto"          # the settings' link_mode in use
        self.holding = threading.Lock()  # the holders and what the loop was told of them
        self.holders = set()             # the apps that run and want the link live (link_mode auto: a session always)
        self.holders_kept = None         # time.monotonic() the game went while they held it: kept, not known to run
        self.app_titles = {}             # app -> its title as kit.apps or a local declaration said it (status)
        self.link_always = None          # what the loop was last told: a session always ...
        self.link_by = ()                # ... and the titles of the apps that keep it (the game's panel names them)

    @staticmethod
    def link_mode_of(stored):
        """the link_mode the settings kept: "always", else "auto" (none kept, or 0.9.14's "demand")"""
        mode = stored.get("link_mode")
        return mode if mode in LINK_MODES else "auto"

    def link_settings_from(self, stored):
        """the link's setting kept (link_mode) to the loop: a session always, or one while things pass (the addon ends
        it link.IDLE s after what passes is done); auto: always while an app holds the link (hold)"""
        with self.holding:
            self.link_mode = self.link_mode_of(stored)
            self.apply_link(force=True)
        return self.link_mode

    def apply_link(self, force=False):
        """(under self.holding) the loop told whether a session is to be there always: link_mode always, or auto with
        an app that holds the link, and then the titles of the apps that do (by id, as held_by gives them: the addon's
        panel names them); only when that changed (force: anyway)"""
        always = self.link_mode == "always" or self.link_mode == "auto" and bool(self.holders)
        by = tuple(self.app_titles.get(app) or app for app in sorted(self.holders)) if self.link_mode == "auto" else ()
        if (force or (always, by) != (self.link_always, self.link_by)) and hasattr(self.worker_of(), "link_settings"):
            self.worker_of().link_settings(always, IDLE, by)
        self.link_by = by
        if self.link_always is not None and always != self.link_always:
            self.note("link: a session always, kept by the app " + ", ".join(sorted(self.holders))
                      if always and self.link_mode == "auto" else
                      "link: a session always" if always else "link: a session while things pass")
        self.link_always = always

    def hold(self, app, live):
        """(any thread) an app that runs and wants the link live (its link "live") holds it; one that stopped or does
        not want it lets go"""
        with self.holding:
            if live == (app in self.holders):
                return
            if live:
                self.holders.add(app)
            else:
                self.holders.discard(app)
            self.apply_link()

    def holders_are(self, apps):
        """(any thread) the apps that hold the link now, all of them (kit.apps read again; none: the game exited). The
        loop hears of it when they, or their titles, changed"""
        with self.holding:
            self.holders, self.holders_kept = set(apps), None
            self.apply_link()

    def held_by(self):
        """the apps that keep the link a session always now (link_mode auto), [{id, title}] by id (title: as kit.apps
        or its declaration said it, else the id); [] with link_mode always"""
        with self.holding:
            apps = sorted(self.holders) if self.link_mode == "auto" else []
        return [dict(id=app, title=self.app_titles.get(app) or app) for app in apps]

    def game_gone(self):
        """(worker thread) the game process went: the apps that held the link hold it on (Service.game_gone)"""
        with self.holding:
            if self.holders:
                self.holders_kept = time.monotonic()
                self.note("link: the game process went; the apps that held the link (" + ", ".join(sorted(self.holders))
                          + ") hold it on until the game says which run")

    def open_failed(self):
        """(worker thread) an opening failed: apps kept holding the link across a game process let go of it once that
        is HOLD_KEPT s ago"""
        with self.holding:
            if self.holders_kept is not None and time.monotonic() - self.holders_kept >= HOLD_KEPT:
                self.note("link: the game has not said for a while which apps run: the ones that held the link before "
                          "let go of it")
                self.holders, self.holders_kept = set(), None
                self.apply_link()
