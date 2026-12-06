"""The pace of an app's wakes, one place for the drive (local/drive.py), `wuxian listen` (cli/main.py) and the views of
WuxianKit (mcp/kit.py): how often a heartbeat goes, how much a catch-up reads, how long a game that stands by and does
not answer is left alone. Pure, standard library only and nothing else imported, so the command line loads it at no
cost. (The Python SDK carries its own copy of beat_rule: it is a single file.)"""

LEASE = 600                   # an app's lease when its status gives none
CATCHUP = 100                 # the items a catch-up asks kit.app.recent for: all an app keeps (WuxianKit's ring)
AWAY_TRIES, AWAY_IDLE = 3, 900.0     # asks in a row a game that stands by did not answer, after which it is asked
                                     # only every AWAY_IDLE s (each ask opens a session and takes a slot of the game's
                                     # mailbox); the link back or a kit.ready asks at once


CARRIES = (0, 10, 3)          # the WuxianKit and WoWBridge from which the game keeps a run its local program drives
                              # alive while WoWBridge hears the App (WuxianKit's Run.lua Carried: driver "local" only)


def version_of(text):
    """(major, minor, patch) of a version such as "0.10.4" (or "0.10.4-dev"); None for anything else"""
    if not isinstance(text, str):
        return None
    parts = text.split("-", 1)[0].split(".")
    if len(parts) < 3 or not all(p.isdigit() for p in parts[:3]):
        return None
    return tuple(int(p) for p in parts[:3])


def carried(status, app):
    """whether a heartbeat of the app is needed not while the link stands by: the game keeps its run alive itself.
    status: the daemon's (GET /api/status: link.addon_version is WoWBridge's, kit.version WuxianKit's), app: the
    app's kit.app.status. Only an app its local extension's program drives (driver "local"), and only with both
    0.10.3 or later (the drive has it so, local/drive.py due); an agent's app would end at its lease without one"""
    if not isinstance(status, dict) or not isinstance(app, dict):
        return False
    if app.get("driver") != "local" and app.get("by") != "local":
        return False
    link, kit = status.get("link"), status.get("kit")
    bridge = version_of(link.get("addon_version")) if isinstance(link, dict) else None
    kit = version_of(kit.get("version")) if isinstance(kit, dict) else None
    return bridge is not None and kit is not None and bridge >= CARRIES and kit >= CARRIES


def beat_rule(lease):
    """(every, slack) of an app's heartbeat for its lease in seconds (LEASE when it gives none), as `wuxian listen`
    and the SDK's Client.app have it: kit.app.status every max(30, lease / 3) s while the link to the game is online;
    while it stands by (a heartbeat would open a session for itself alone) not before lease - max(90, lease / 3) s
    since the last one. (None, None) for a lease of 0: an app without one needs no heartbeat"""
    if lease == 0 and not isinstance(lease, bool):
        return None, None
    lease = lease if isinstance(lease, (int, float)) and not isinstance(lease, bool) and lease > 0 else LEASE
    return max(30.0, lease / 3), lease - max(90.0, lease / 3)
