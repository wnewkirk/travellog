"""Release notes shown once on the home page after an update (newest first).

Add an entry here with every release. Keep it short and in plain language -
this is how Dad finds out what changed. No personal details (repo is public).
"""

NOTES = [
    ("1.0.3", [
        "<b>Help</b> is now in the top menu — step-by-step instructions for everything, plus a one-page quick start you can print.",
        "<b>Pictures of people.</b> Open anyone's page (a friend or a celebrity) and add photos. The first one becomes their main picture, "
        "shown on People We've Met and on trips. To pick a different one, click a photo and choose “Use as main picture”.",
        "You can also use a photo from a trip or an encounter as someone's main picture.",
        "<b>Sections on each trip.</b> Files are now grouped into Photos, Tickets, Documents, Celebrities and Shows. "
        "Use the small “Move to…” menu under any file to put it in a different section — or choose “New section…” "
        "to make one (like Maps or Brochures). A section only shows on a trip when something is in it.",
    ]),
    ("1.0.2", [
        "Import trips from a spreadsheet (Settings → Import).",
        "Nicknames: any person, place or ship can have other names (“Bob”, “NYC”).",
        "Look for celebrities in trip notes (People We've Met).",
        "“Still to scan” on the Trips page.",
    ]),
    ("1.0.1", [
        "“Go back to the previous version” in Settings, in case an update causes trouble.",
        "Text recognition status shown on Settings and Scans.",
    ]),
    ("1.0.0", ["First version of TravelLog."]),
]


def _v(s):
    return tuple(int("".join(c for c in p if c.isdigit()) or 0) for p in s.split("."))


def unseen(current, seen):
    """Notes for versions newer than `seen` (just the current one if never seen)."""
    if not seen:
        return [n for n in NOTES if n[0] == current]
    return [n for n in NOTES if _v(seen) < _v(n[0]) <= _v(current)]
