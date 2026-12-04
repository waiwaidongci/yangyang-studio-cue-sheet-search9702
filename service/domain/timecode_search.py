"""Search effective, audience-scoped evidence and explain the business decision."""

import re
import unicodedata

from . import session_access, cue_editions
from .cue_editions import identifier, integer, label


def normalized(value):
    return "".join(character for character in unicodedata.normalize("NFKD", value).casefold()
                   if not unicodedata.combining(character))


def terms(value):
    return set(re.findall(r"[^\W_]+", normalized(value), re.UNICODE))


def enum(value, options, field):
    if not isinstance(value, str) or value not in options:
        raise ValueError(f"Unknown {field}")
    return value


def identifiers(value, field, limit=32):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"{field} must be an array of at most {limit} identifiers")
    items = [identifier(item) for item in value]
    if len(set(items)) != len(items):
        raise ValueError(f"{field} contains duplicates")
    return items


def request(data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    raw_query = data["query"]
    if not isinstance(raw_query, dict):
        raise ValueError("query must be a JSON object")
    return desk, at, parse_query(raw_query)


def retrieval(db, desk, at, query):
    policy = session_access.effective(db, desk, at)
    entries = cue_editions.eligible(db, policy["audiences"], at)
    matches, report = evaluate(entries, query)
    return {
        "desk": desk,
        "policy_revision": policy["revision"],
        "source_generation": cue_editions.current_generation(db),
        "report": report,
        "citations": [cue_editions.citation(item) for item in matches],
    }


def search(db, data):
    desk, at, query = request(data)
    result = retrieval(db, desk, at, query)
    result["query"] = query
    return result


def search_explain(db, data):
    result = search(db, data)
    return {
        "desk": result["desk"],
        "policy_revision": result["policy_revision"],
        "sources_used": [item["id"] for item in result["citations"]],
        "decision": result["report"].get("status"),
    }

RATES = {24, 25, 30, 48, 50, 60}
TRACKS = {"dialogue", "effects", "music", "atmosphere"}
TAKES = {"approved", "provisional", "rejected"}


def frame(value, fps):
    if type(value) is int:
        return integer(value, "frame", 0, 10_000_000)
    if not isinstance(value, str) or not re.fullmatch(r"\d\d:\d\d:\d\d:\d\d", value):
        raise ValueError("Use integer frames or HH:MM:SS:FF")
    hour, minute, second, number = (int(part) for part in value.split(":"))
    if minute >= 60 or second >= 60 or number >= fps:
        raise ValueError("Timecode components are out of range")
    return ((hour * 60 + minute) * 60 + second) * fps + number


def timebase(value):
    fps = integer(value, "fps", 24, 60)
    if fps not in RATES:
        raise ValueError("Unsupported integer timebase")
    return fps


def bounds(value):
    fps = timebase(value["fps"])
    start, end = frame(value["in"], fps), frame(value["out"], fps)
    if start >= end:
        raise ValueError("A cue must end after it begins")
    # Frame rates divide 1200 evenly, so conversion never introduces float drift.
    ticks = 1200 // fps
    return start * ticks, end * ticks


def parse_record(value):
    start, end = bounds(value)
    return {
        "scene": identifier(value["scene"]),
        "track": enum(value["track"], TRACKS, "track"),
        "take": enum(value["take"], TAKES, "take status"),
        "artist": label(value["artist"], 100),
        "asset": identifier(value["asset"]),
        "start_tick": start,
        "end_tick": end,
        "priority": integer(value.get("priority", 0), "priority", 0, 100),
    }


def parse_query(value):
    start, end = bounds(value)
    track = value.get("track")
    if track is not None:
        enum(track, TRACKS, "track")
    phrase = value.get("artist")
    if phrase is not None:
        phrase = sorted(terms(label(phrase, 100)))
        if not phrase:
            raise ValueError("Artist query needs at least one word")
    return {"scene": identifier(value["scene"]), "track": track, "artist_terms": phrase,
            "start_tick": start, "end_tick": end, "fps": value["fps"]}


def relevant(entries, query):
    groups = {}
    for item in entries:
        detail = item["details"]
        if detail["scene"] != query["scene"] or detail["take"] == "rejected":
            continue
        if query["track"] and detail["track"] != query["track"]:
            continue
        if query["artist_terms"] and not set(query["artist_terms"]) <= terms(detail["artist"]):
            continue
        intersect = intersection(detail, query)
        if intersect:
            key = (detail["asset"], detail["track"])
            groups.setdefault(key, []).append((intersect, item))
    return groups


def intersection(cue, query):
    start = max(cue["start_tick"], query["start_tick"])
    end = min(cue["end_tick"], query["end_tick"])
    return (start, end) if end > start else None


def pick(rows):
    return min(rows, key=lambda parent: (parent[1]["details"]["take"] != "approved",
                                         -parent[1]["details"]["priority"],
                                         parent[0][0] - parent[0][1], parent[1]["source"]))


def coverage(ranges):
    total = 0
    current_end = 0
    for start, end in sorted(ranges):
        total += max(0, end - max(start, current_end))
        current_end = max(current_end, end)
    return total


def evaluate(entries, query):
    grouped = relevant(entries, query)
    selected = sorted((pick(options) for options in grouped.values()),
                      key=lambda pair: (pair[0][0], pair[0][1], pair[1]["source"]))
    rows = [{"asset": item["details"]["asset"], "track": item["details"]["track"],
             "start_tick": span[0], "end_tick": span[1], "take": item["details"]["take"],
             "source": item["source"]} for span, item in selected]
    duration = query["end_tick"] - query["start_tick"]
    covered = coverage(span for span, item in selected if item["details"]["take"] == "approved")
    status = "complete" if covered == duration else "partial" if rows else "empty"
    return [item for _, item in selected], {"status": status, "segment_ticks": duration,
                                           "approved_ticks": covered, "cue_list": rows}
