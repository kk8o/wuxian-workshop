"""The pace of an app's wakes, one place for the drive (local/drive.py), `wuxian listen` (cli/main.py) and the views of
WuxianKit (mcp/kit.py): how often a heartbeat goes, how much a catch-up reads, how long a game that stands by and does
not answer is left alone. Pure, standard library only and nothing else imported, so the command line loads it at no
cost. (The Python SDK carries its own copy of beat_rule: it is a single file.)"""

LEASE = 600                   # an app's lease when its status gives none
CATCHUP = 100                 # the items a catch-up asks kit.app.recent for: all an app keeps (WuxianKit's ring)
AWAY_TRIES, AWAY_IDLE = 3, 900.0     # asks in a row a game that stands by did not answer, after which it is asked
                                     # only every AWAY_IDLE s (each ask opens a session and takes a slot of the game's
                                     # mailbox); the link back or a kit.ready asks at once


def beat_rule(lease):
    """(every, slack) of an app's heartbeat for its lease in seconds (LEASE when it gives none), as `wuxian listen`
    and the SDK's Client.app have it: kit.app.status every max(30, lease / 3) s while the link to the game is online;
    while it stands by (a heartbeat would open a session for itself alone) not before lease - max(90, lease / 3) s
    since the last one. (None, None) for a lease of 0: an app without one needs no heartbeat"""
    if lease == 0 and not isinstance(lease, bool):
        return None, None
    lease = lease if isinstance(lease, (int, float)) and not isinstance(lease, bool) and lease > 0 else LEASE
    return max(30.0, lease / 3), lease - max(90.0, lease / 3)
