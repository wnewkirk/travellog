"""Look for possible celebrities in trip notes, highlights and scans - by rules, no AI.

It only ever SUGGESTS. Dad confirms each one (fixing spelling if needed) or
dismisses it, and dismissals are remembered per trip.

What it looks for:
  1. names already in his celebrity list (or their nicknames)
  2. names after cue words: "Met Dolly Parton", "entertained by Elton John"
  3. names before cue words: "Jhon Denver ... entertained"
  4. run-together names: "BeachBoys" -> "Beach Boys"
  5. comma lists of capitalized names: "Brenda Lee,Dion,RightousBros"
It filters out names already in his other lists (friends, places, hotels...).
"""
import re

from . import db

NAME = r"[A-Z][\w'’.\-]*(?:\s+(?:of\s+the\s+|of\s+|and\s+|&\s+)?[A-Z][\w'’.\-]*){0,4}"
# Cue words ignore case; the NAME part must still be Capitalized.
MET = re.compile(r"\b(?i:met|meeting|meet)\s+(?i:with\s+)?(" + NAME + ")")
SAW = re.compile(r"\b(?i:saw|seen|watched|entertained\s+by|performance\s+by|performed\s+by|concert\s+by|show\s+by|"
                 r"starring|featuring|special\s+guest)\s+(" + NAME + ")")
BEFORE = re.compile(r"(" + NAME + r")(?:\s+of\s+[A-Z][\w,'’ ]+?)?\s+(?:entertained|performed|sang|played|gave\s+a\s+concert)")
CAMEL = re.compile(r"\b([A-Z][a-z]+(?:[A-Z][a-z]+)+)\b")

STOP = set("""
a an the and or of in on at to for with by from our we us my i it is was were be been this that these those
first second third last next new old pre post early late great good fun trip trips tour tours cruise cruises
hotel room suite resort inn museum park national state lake mount mt st ft dr mr mrs ms jr sr capt island
beach bay river harbor port day days night nights week weekend year years eve morning evening
january february march april may june july august september october november december
jan feb mar apr jun jul aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday
christmas easter thanksgiving new years ny anniversary birthday reunion wedding conference meeting
disney disneyworld wdw universal epcot pirates fireworks character meetings movies hot tub mystery
scavenger hunt dual bathroom aquaduck photos pictures need sorting drive thru lot family dinners
north south east west northern southern old town city village center centre tl lj ljn bn bnb rcl pgv hbr
road also both other others several many some all much more et al see highlights visited stayed went
took toured saw met had got rented flew drove trans pacific atlantic world memorial gardens flight
restaurants restaurant tavern pub bar lounge deck cafe market markets cathedral church chapel palace castle tower
""".split())

LEAD = set("visited saw met took toured went with see and also then".split())

# Run-together words that are normal spellings, not two names stuck together
CAMEL_OK = re.compile(r"^(?:Mc|Mac|De|Di|Da|La|Le|Van|Von|Du|O)[A-Z]")
# Run-together words that are usually places or trip words, not performers
CAMEL_STOP = set("trans disney san santa st world pacific atlantic land fest sea fanta auto".split())


def _known_words(conn):
    """Words from Dad's non-celebrity lists, used to filter out friends and places."""
    words, names = set(), set()
    rows = conn.execute("SELECT i.name FROM items i WHERE i.kind != 'celebrity' AND "
                        "(EXISTS (SELECT 1 FROM trip_items ti WHERE ti.item_id=i.id) OR i.kind NOT IN ('country','state'))").fetchall()
    rows += conn.execute("SELECT a.alias name FROM item_aliases a WHERE a.kind != 'celebrity'").fetchall()
    for r in rows:
        n = r["name"].lower()
        names.add(n.replace(" and ", " & "))
        words.update(w for w in re.split(r"[\s&,/()]+", n) if w)
    for r in conn.execute("SELECT name FROM items WHERE kind='country'"):  # all countries, visited or not
        names.add(r["name"].lower())
    return words, names


def _split_camel(s):
    return " ".join(w if CAMEL_OK.match(w) else re.sub(r"(?<=[a-z])(?=[A-Z])", " ", w) for w in s.split())


def _clean(name):
    name = name.strip(" .,;:-–—'’\"()")
    name = re.sub(r"\s+(?:and|&|of|the)$", "", name, flags=re.I)
    words = name.split()
    while words and words[0].lower() in LEAD:  # "Visited Lorna" -> "Lorna"
        words.pop(0)
    return " ".join(words)


def _context(text, start, end, width=70):
    a, b = max(0, start - width), min(len(text), end + width)
    return ("…" if a else "") + text[a:b].replace("\n", " ") + ("…" if b < len(text) else "")


def candidates_in(text, known_words, known_names, celeb_lookup):
    """Return [(name, how, context)] found in one piece of text."""
    out = []

    def keep(name, how, m_start, m_end, allow_single=False, strong=True, strict=False):
        name = _clean(_split_camel(name))
        if len(name) < 3:
            return
        low = name.lower()
        if low in known_names or low.replace(" and ", " & ") in known_names:
            return
        words = [w for w in re.split(r"[\s&.,'’]+", low) if w and w not in ("and", "of", "the", "s")]
        if not words or all(w in STOP or w in known_words for w in words):
            return
        if strict and any(w in CAMEL_STOP or w in known_words for w in words):
            return
        if len(words) == 1 and not allow_single:
            return
        out.append((name, how, _context(text, m_start, m_end), strong))

    # 1. already-known celebrities and their nicknames
    low_text = " " + text.lower() + " "
    for needle, canonical in celeb_lookup:
        if len(needle) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(needle.lower()) + r"(?![a-z0-9])", low_text):
            i = low_text.find(needle.lower()) - 1
            out.append((canonical, HOW_DEFAULT_KNOWN, _context(text, max(i, 0), max(i, 0) + len(needle)), True))
    # 2-3. cue words
    for m in MET.finditer(text):
        keep(m.group(1), "Met in person", m.start(), m.end(), allow_single=True)
    for m in SAW.finditer(text):
        keep(m.group(1), "Saw perform", m.start(), m.end(), allow_single=True)
    for m in BEFORE.finditer(text):
        keep(m.group(1), "Saw perform", m.start(), m.end())
    # 4. run-together names
    for m in CAMEL.finditer(text):
        if not CAMEL_OK.match(m.group(1)):
            keep(m.group(1), "Saw perform", m.start(), m.end(), strong=False, strict=True)
    # 5. comma lists of capitalized names (at least 3 in a row)
    for seg in re.split(r"\s[-–—]\s?|[-–—]\s|\n|;", text):
        parts = [p.strip() for p in seg.split(",")]
        caps = [p for p in parts if p and re.fullmatch(r"(?:[A-Z][\w'’.]*\s?){1,4}", p) and len(p) <= 40]
        if len(parts) >= 3 and len(caps) >= 3:
            start = text.find(seg)
            for p in caps:
                keep(p, "Saw perform", start, start + len(seg), allow_single=True, strong=False)

    # Keep the strongest reason for each name.
    best = {}
    for name, how, ctx, strong in out:
        k = name.lower()
        if k not in best or (strong and not best[k][3]):
            best[k] = (name, how, ctx, strong)
    return list(best.values())


HOW_DEFAULT_KNOWN = "Saw in person"


def find_candidates(conn):
    """Suggestions grouped by trip: [{trip, items: [{name, how, context, known}]}]."""
    known_words, known_names = _known_words(conn)
    celeb_lookup = [(r["name"], r["name"]) for r in conn.execute("SELECT name FROM items WHERE kind='celebrity'")]
    celeb_lookup += [(r["alias"], r["name"]) for r in conn.execute(
        "SELECT a.alias, i.name FROM item_aliases a JOIN items i ON i.id=a.item_id WHERE a.kind='celebrity'")]
    known_celebs = {n.lower() for n, _ in celeb_lookup}
    groups = []
    for t in conn.execute("SELECT * FROM trips ORDER BY start_date"):
        texts = [t["description"] or ""]
        texts += [r["text"] for r in conn.execute("SELECT text FROM highlights WHERE trip_id=?", (t["id"],))]
        scan_text = " \n".join(r["ocr_text"] for r in conn.execute(
            "SELECT ocr_text FROM attachments WHERE owner_type='trip' AND owner_id=? AND ocr_text!=''", (t["id"],)))
        have = {r["name"].lower() for r in conn.execute(
            "SELECT i.name FROM encounters e JOIN items i ON i.id=e.celebrity_id WHERE e.trip_id=?", (t["id"],))}
        dismissed = {r["name"].lower() for r in conn.execute("SELECT name FROM celeb_dismissed WHERE trip_id=?", (t["id"],))}
        found = []
        for text in texts:
            found += candidates_in(text, known_words, known_names, celeb_lookup)
        if scan_text:  # scans are noisy: only names already in the celebrity list
            found += [c for c in candidates_in(scan_text, known_words, known_names, celeb_lookup) if c[0].lower() in known_celebs]
        items, seen = [], set()
        for name, how, ctx, strong in sorted(found, key=lambda c: not c[3]):
            canon = db.find_item(conn, "celebrity", name)
            canon_name = canon["name"] if canon else name
            key = canon_name.lower()
            if key in seen or key in have or name.lower() in dismissed or key in dismissed:
                continue
            seen.add(key)
            items.append({"name": canon_name, "raw": name, "how": how, "context": ctx, "known": bool(canon),
                          "strong": strong or bool(canon)})
        if items:
            groups.append({"trip": t, "items": items})
    # Trips with likely celebrities first; "less likely"-only trips after.
    groups.sort(key=lambda g: (not any(i["strong"] for i in g["items"]), g["trip"]["start_date"] or ""))
    return groups


def accept(conn, trip_id, raw, name, how):
    """Create the encounter. If Dad corrected the spelling, remember the original as a nickname."""
    t = conn.execute("SELECT * FROM trips WHERE id=?", (trip_id,)).fetchone()
    if not t or not name.strip():
        return None
    cid = db.get_or_create_item(conn, "celebrity", name)
    if raw and raw.strip().lower() != name.strip().lower():
        db.add_alias(conn, cid, raw)
    if not conn.execute("SELECT 1 FROM encounters WHERE celebrity_id=? AND trip_id=?", (cid, trip_id)).fetchone():
        conn.execute("INSERT INTO encounters(celebrity_id,how,encounter_date,trip_id,created_at) VALUES (?,?,?,?,?)",
                     (cid, how or "Saw in person", t["start_date"], trip_id, db.now()))
    return cid


def dismiss(conn, trip_id, raw):
    conn.execute("INSERT OR IGNORE INTO celeb_dismissed(trip_id,name) VALUES (?,?)", (trip_id, raw.strip()))
