"""Shared audition candidates for the dialogue and mix desks.

Both desks audition one candidate sheet.  The sheet is built in two stages:

1. by timecode, find the *sources both desks can currently see*: the audience
   sets of the two desk grants are intersected first, and only effective,
   visible revisions behind that intersection take part;
2. the original cue rules then pick, per ``(asset, track)``, the best
   overlapping take (approved first, then priority, then the shortest span).

Each desk confirms the exact recording version it auditioned.  A confirmation
counts only while ``(source, version)`` is the version currently selected for
its ``(asset, track)`` slot.  When a desk loses part of its grant and the sheet
is replanned, a candidate still selected with the same version keeps the old
confirmations, while a replacement candidate has to be confirmed from the
start by both desks.

The audition desk only receives entries both desks currently confirm.  Handoffs
carry a fingerprint of the candidate material: when the candidate changes,
unacknowledged (pending) handoffs are voided, while acknowledged receipts are
kept on record.  Reading receipts masks any source that is no longer mutually
visible to the two desks.  Revocation and acknowledgement are both writes in
immediate transactions, so a race between them is settled by ledger (commit)
order.
"""

import hashlib
import json

from ..errors import ServiceError
from . import cue_editions, session_access, timecode_search
from .cue_editions import identifier, integer

DEFAULT_DESKS = ("dialogue", "mix")
DEFAULT_AUDITION_DESK = "audition"
DEFAULT_AUDITION = "default"

STATE_PENDING = "pending"
STATE_ACKNOWLEDGED = "acknowledged"
STATE_INVALIDATED = "invalidated"
HANDOFF_STATES = (STATE_PENDING, STATE_ACKNOWLEDGED, STATE_INVALIDATED)

MASKED_REASON = "source_not_mutually_visible"


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS audition_session(
            audition TEXT PRIMARY KEY,
            desks TEXT NOT NULL,
            audition_desk TEXT NOT NULL,
            query TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            changed_at INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS audition_confirm(
            audition TEXT NOT NULL,
            desk TEXT NOT NULL,
            asset TEXT NOT NULL,
            track TEXT NOT NULL,
            source TEXT NOT NULL,
            version INTEGER NOT NULL CHECK(version>0),
            confirmed_at INTEGER NOT NULL,
            changed_at INTEGER NOT NULL,
            PRIMARY KEY(audition, desk, asset, track),
            FOREIGN KEY(source, version) REFERENCES source_revision(source, version)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS audition_handoff(
            handoff TEXT PRIMARY KEY,
            audition TEXT NOT NULL,
            asset TEXT NOT NULL,
            track TEXT NOT NULL,
            source TEXT NOT NULL,
            version INTEGER NOT NULL CHECK(version>0),
            start_tick INTEGER NOT NULL,
            end_tick INTEGER NOT NULL CHECK(end_tick>start_tick),
            fingerprint TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','acknowledged','invalidated')),
            created_at INTEGER NOT NULL,
            changed_at INTEGER NOT NULL,
            acknowledged_at INTEGER,
            FOREIGN KEY(source, version) REFERENCES source_revision(source, version)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS audition_handoff_lookup "
               "ON audition_handoff(audition, asset, track, state)")
    db.execute("CREATE INDEX IF NOT EXISTS audition_handoff_source "
               "ON audition_handoff(source, version)")


# ---------------------------------------------------------------------------
# Input parsing
# ---------------------------------------------------------------------------

def audition_of(data):
    for key in ("audition", "sheet", "audition_sheet", "candidate_sheet",
                "session", "board"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return identifier(value)
    return DEFAULT_AUDITION


def desks_of(data):
    raw = data.get("desks")
    if raw is None:
        dialogue = data.get("dialogue_desk", data.get("dialogue"))
        mix = data.get("mix_desk", data.get("mix"))
        if dialogue is not None or mix is not None:
            raw = [dialogue, mix]
        else:
            raw = list(DEFAULT_DESKS)
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError("desks must name exactly two desks")
    desks = [identifier(value) for value in raw]
    if len(set(desks)) != 2:
        raise ValueError("desks must be distinct")
    return tuple(desks)


def audition_desk_of(data, session=None):
    value = data.get("audition_desk", data.get("preview_desk"))
    if value is not None:
        return identifier(value)
    if session is not None:
        return session["audition_desk"]
    return identifier(DEFAULT_AUDITION_DESK)


def query_of(data):
    raw = data.get("query")
    if raw is None:
        raw = data
    if not isinstance(raw, dict):
        raise ValueError("query must be a JSON object")
    return timecode_search.parse_query(raw)


def at_of(data):
    return integer(data["at"], "at")


def require_access(db, desk, at):
    """Enforce a grant when the desk has one on file.

    Desks that were never granted are treated as unmanaged call sites; grant
    records that exist are always enforced (inactive, expired or blocked desks
    are rejected), so permission withdrawal can never be bypassed silently.
    """
    row = session_access.latest(db, desk)
    if row is None:
        return None
    return session_access.effective(db, desk, at)


def load_session(db, audition):
    row = db.execute("SELECT * FROM audition_session WHERE audition=?",
                     (audition,)).fetchone()
    if row is None:
        raise ServiceError(404, "audition_missing",
                           f"No audition sheet {audition} has been planned")
    session = dict(row)
    session["desks"] = json.loads(session["desks"])
    session["query"] = json.loads(session["query"])
    return session


def store_session(db, audition, desks, audition_desk, query, at):
    encoded_desks = json.dumps(list(desks), sort_keys=True)
    encoded_query = json.dumps(query, sort_keys=True)
    previous = db.execute("SELECT audition FROM audition_session WHERE audition=?",
                          (audition,)).fetchone()
    if previous is None:
        db.execute(
            "INSERT INTO audition_session VALUES(?,?,?,?,?,?)",
            (audition, encoded_desks, audition_desk, encoded_query, at, at),
        )
    else:
        db.execute(
            "UPDATE audition_session SET desks=?,audition_desk=?,query=?,changed_at=? "
            "WHERE audition=?",
            (encoded_desks, audition_desk, encoded_query, at, audition),
        )
    return load_session(db, audition)


# ---------------------------------------------------------------------------
# Shared visibility and candidate selection
# ---------------------------------------------------------------------------

def shared_audiences(db, desks, at):
    """Intersection of the two desk grants, or ``None`` if either is inactive."""
    try:
        first = session_access.effective(db, desks[0], at)
        second = session_access.effective(db, desks[1], at)
    except ServiceError as exc:
        if exc.status == 403:
            return None
        raise
    return sorted(set(first["audiences"]) & set(second["audiences"]))


def visible_entries(db, desks, at):
    shared = shared_audiences(db, desks, at)
    if shared is None:
        return None, []
    return shared, cue_editions.eligible(db, shared, at)


def candidate_list(entries, query):
    """Best take per ``(asset, track)`` under the original cue rules."""
    grouped = timecode_search.relevant(entries, query)
    candidates = []
    for (asset, track), options in grouped.items():
        span, item = timecode_search.pick(options)
        details = item["details"]
        candidates.append({
            "asset": asset,
            "track": track,
            "source": item["source"],
            "version": item["version"],
            "generation": item.get("generation", 0),
            "take": details["take"],
            "artist": details.get("artist", ""),
            "start_tick": span[0],
            "end_tick": span[1],
            "client": asset,
            "clip": asset,
            "paste_at": span[0],
            "stop_at": span[1],
        })
    candidates.sort(key=lambda c: (c["start_tick"], c["end_tick"],
                                   c["asset"], c["track"]))
    return candidates


def live_candidates(db, session, at):
    return candidate_list(visible_entries(db, session["desks"], at)[1],
                          session["query"])


# ---------------------------------------------------------------------------
# Confirmations
# ---------------------------------------------------------------------------

def confirmation_rows(db, audition):
    rows = db.execute("SELECT * FROM audition_confirm WHERE audition=?",
                      (audition,)).fetchall()
    return {(row["desk"], row["asset"], row["track"]): row for row in rows}


def candidate_confirms(candidate, stored, desks):
    confirms = []
    valid_desks = []
    missing_desks = []
    for desk in desks:
        row = stored.get((desk, candidate["asset"], candidate["track"]))
        if row is None:
            confirms.append({"desk": desk, "confirmed": False, "valid": False})
            missing_desks.append(desk)
            continue
        valid = row["source"] == candidate["source"] and row["version"] == candidate["version"]
        confirms.append({
            "desk": desk,
            "confirmed": True,
            "valid": valid,
            "matches_candidate": valid,
            "source": row["source"],
            "version": row["version"],
            "recording_version": row["version"],
            "confirmed_at": row["confirmed_at"],
            "changed_at": row["changed_at"],
        })
        (valid_desks if valid else missing_desks).append(desk)
    return confirms, valid_desks, missing_desks


# ---------------------------------------------------------------------------
# Handoffs
# ---------------------------------------------------------------------------

def fingerprint_of(audition, candidate):
    material = {
        "audition": audition,
        "asset": candidate["asset"],
        "track": candidate["track"],
        "source": candidate["source"],
        "version": candidate["version"],
        "start_tick": candidate["start_tick"],
        "end_tick": candidate["end_tick"],
    }
    encoded = json.dumps(material, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def handoff_id(audition, candidate, fingerprint):
    raw = f"{audition}|{candidate['asset']}|{candidate['track']}|{fingerprint}"
    return "ho-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def handoff_rows(db, audition, asset=None, track=None):
    sql = "SELECT * FROM audition_handoff WHERE audition=?"
    args = [audition]
    if asset is not None:
        sql += " AND asset=?"
        args.append(asset)
    if track is not None:
        sql += " AND track=?"
        args.append(track)
    sql += " ORDER BY created_at, handoff"
    return db.execute(sql, args).fetchall()


def void(db, row, at):
    db.execute(
        "UPDATE audition_handoff SET state=?,changed_at=? WHERE handoff=? AND state=?",
        (STATE_INVALIDATED, at, row["handoff"], STATE_PENDING),
    )


def refresh_handoffs(db, audition, at, candidates, stored, desks, create=True):
    """Void stale pending handoffs; open pending ones for ready candidates.

    Acknowledged receipts are never voided: they stay on record even after the
    candidate moves on.  They are however only treated as the *current* handoff
    while their fingerprint still matches the live candidate.
    """
    ready = set()
    for candidate in candidates:
        _, valid_desks, missing = candidate_confirms(candidate, stored, desks)
        key = (candidate["asset"], candidate["track"],
               candidate["source"], candidate["version"])
        # The slot keeps its candidate whenever both desks still confirm the
        # exact same recording version.
        if not missing:
            ready.add(key)
        fingerprint = fingerprint_of(audition, candidate)
        rows = handoff_rows(db, audition, candidate["asset"], candidate["track"])
        keep = any(row["fingerprint"] == fingerprint
                   and row["state"] in (STATE_PENDING, STATE_ACKNOWLEDGED)
                   for row in rows)
        for row in rows:
            if row["state"] != STATE_PENDING:
                continue
            if row["fingerprint"] == fingerprint:
                continue
            if (row["asset"], row["track"], row["source"],
                    row["version"]) == key:
                continue  # Same recording version: keep the pending handoff.
            void(db, row, at)
        if missing:
            continue
        if not keep and create:
            db.execute(
                """INSERT INTO audition_handoff
                       (handoff,audition,asset,track,source,version,start_tick,end_tick,
                        fingerprint,state,created_at,changed_at,acknowledged_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(handoff) DO UPDATE SET
                       state=excluded.state, changed_at=excluded.changed_at,
                       acknowledged_at=NULL
                   WHERE audition_handoff.state='invalidated'""",
                (handoff_id(audition, candidate, fingerprint), audition,
                 candidate["asset"], candidate["track"], candidate["source"],
                 candidate["version"], candidate["start_tick"],
                 candidate["end_tick"], fingerprint, STATE_PENDING, at, at, None),
            )
    invalidated = []
    for row in db.execute(
            "SELECT * FROM audition_handoff WHERE audition=? AND state=?",
            (audition, STATE_PENDING)):
        # A pending handoff is void once its candidate changed, its recording
        # version is gone from the sheet, or a desk stopped confirming it.
        still_current = (row["asset"], row["track"],
                         row["source"], row["version"]) in ready
        if not still_current:
            void(db, row, at)
            invalidated.append(row["handoff"])
    return sorted(set(invalidated))


def current_handoff(rows, asset, track, fingerprint):
    matching = [row for row in rows
                if row["asset"] == asset and row["track"] == track
                and row["fingerprint"] == fingerprint]
    for row in matching:
        if row["state"] == STATE_ACKNOWLEDGED:
            return row
    for row in matching:
        if row["state"] == STATE_PENDING:
            return row
    return None


# ---------------------------------------------------------------------------
# Views and masking
# ---------------------------------------------------------------------------

def mutually_visible(db, session, at, source, version):
    """Whether that exact revision is still visible behind the shared grant.

    Receipts are about a specific recording version, so a re-record that
    replaces the version masks the old receipt even while the source itself
    stays shared.
    """
    shared = shared_audiences(db, session["desks"], at)
    if shared is None:
        return False
    for entry in cue_editions.eligible(db, shared, at):
        if entry["source"] == source and entry["version"] == version:
            return True
    return False


def handoff_view(row, masked=False):
    view = {
        "handoff": row["handoff"],
        "handoff_id": row["handoff"],
        "receipt": row["handoff"],
        "audition": row["audition"],
        "asset": row["asset"],
        "track": row["track"],
        "source": row["source"],
        "version": row["version"],
        "recording_version": row["version"],
        "recording_ref": f"{row['source']}@{row['version']}",
        "start_tick": row["start_tick"],
        "end_tick": row["end_tick"],
        "state": row["state"],
        "status": row["state"],
        "fingerprint": row["fingerprint"],
        "created_at": row["created_at"],
        "changed_at": row["changed_at"],
        "acknowledged_at": row["acknowledged_at"],
        "pending": row["state"] == STATE_PENDING,
        "acknowledged": row["state"] == STATE_ACKNOWLEDGED,
        "invalidated": row["state"] == STATE_INVALIDATED,
        "masked": False,
    }
    if masked:
        # The source is no longer jointly visible: keep the slot identity (the
        # audition desk already received it) but withhold the source revision.
        view.update({
            "source": None,
            "version": None,
            "recording_version": None,
            "recording_ref": None,
            "masked": True,
            "masked_reason": MASKED_REASON,
        })
    return view


def visible_handoffs(db, session, at, rows):
    return [handoff_view(row, not mutually_visible(db, session, at,
                                                   row["source"], row["version"]))
            for row in rows]


def candidate_view(candidate, stored, desks, rows, fingerprint):
    confirms, valid_desks, missing = candidate_confirms(candidate, stored, desks)
    ready = not missing
    row = current_handoff(rows, candidate["asset"], candidate["track"], fingerprint)
    view = dict(candidate)
    view.update({
        "duration_ticks": candidate["end_tick"] - candidate["start_tick"],
        "recording_version": candidate["version"],
        "recording_ref": f"{candidate['source']}@{candidate['version']}",
        "handoff_fingerprint": fingerprint,
        "confirms": confirms,
        "confirmations": confirms,
        "confirmed_by": valid_desks,
        "missing_desks": missing,
        "both_confirmed": ready,
        "accepted": ready,
        "ready": ready,
        "handoff": row["handoff"] if row is not None else None,
        "handoff_state": row["state"] if row is not None else None,
        "acknowledged": bool(row is not None and row["state"] == STATE_ACKNOWLEDGED),
    })
    return view


def sheet_view(db, session, at):
    audition = session["audition"]
    entries = visible_entries(db, session["desks"], at)[1]
    candidates = candidate_list(entries, session["query"])
    _, report = timecode_search.evaluate(entries, session["query"])
    stored = confirmation_rows(db, audition)
    rows = handoff_rows(db, audition)
    views = [candidate_view(candidate, stored, session["desks"], rows,
                            fingerprint_of(audition, candidate))
             for candidate in candidates]
    inbox = [view for view in views if view["ready"]]
    masked = [view for view in visible_handoffs(db, session, at, rows)
              if view["state"] == STATE_PENDING]
    acknowledged = [view for view in visible_handoffs(db, session, at, rows)
                    if view["state"] == STATE_ACKNOWLEDGED]
    return {
        "audition": audition,
        "session": audition,
        "sheet": audition,
        "board": audition,
        "desks": list(session["desks"]),
        "dialogue_desk": session["desks"][0],
        "mix_desk": session["desks"][1],
        "audition_desk": session["audition_desk"],
        "at": at,
        "query": session["query"],
        "status": report["status"],
        "report": report,
        "source_generation": cue_editions.current_generation(db),
        "candidates": views,
        "items": views,
        "entries": views,
        "candidate_count": len(views),
        "inbox": inbox,
        "accepted": inbox,
        "ready": inbox,
        "ready_count": len(inbox),
        "pending_handoffs": masked,
        "pending_count": len(masked),
        "acknowledged_handoffs": acknowledged,
    }


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def plan(db, data):
    audition = audition_of(data)
    desks = desks_of(data)
    at = at_of(data)
    query = query_of(data)
    audition_desk = audition_desk_of(data)
    require_access(db, audition_desk, at)
    session = store_session(db, audition, desks, audition_desk, query, at)
    shared = shared_audiences(db, session["desks"], at)
    stored = confirmation_rows(db, audition)
    candidates = live_candidates(db, session, at)
    before = {row["handoff"] for row in handoff_rows(db, audition)}
    invalidated = refresh_handoffs(db, audition, at, candidates, stored,
                                   session["desks"], create=True)
    created = sorted({row["handoff"] for row in handoff_rows(db, audition)}
                     - before)
    view = sheet_view(db, session, at)
    view.update({
        "shared_audiences": shared or [],
        "created_handoffs": created,
        "invalidated_handoffs": invalidated,
    })
    return view


def _resolve_candidate(candidates, data):
    nested = None
    for key in ("candidate", "item", "entry", "segment", "piece", "plan_segment"):
        value = data.get(key)
        if isinstance(value, dict):
            nested = value
            break
    ref = dict(nested or {})
    for key, value in data.items():
        if key not in ref and key != "query":
            ref.setdefault(key, value)

    asset = ref.get("asset", ref.get("clip"))
    track = ref.get("track")
    source = ref.get("source", ref.get("source_id"))
    version = ref.get("version", ref.get("recording_version",
                                        ref.get("source_version")))
    recording = ref.get("recording_ref", ref.get("recording"))
    if isinstance(recording, str) and "@" in recording:
        source, version_text = recording.rsplit("@", 1)
        version = int(version_text)
    if isinstance(version, str) and "@" in version:
        _, version_text = version.rsplit("@", 1)
        version = int(version_text)
    if asset is not None:
        asset = identifier(asset)
    if track is not None:
        timecode_search.enum(track, timecode_search.TRACKS, "track")
    if source is not None:
        source = identifier(source)
    if version is not None:
        version = integer(version, "version", 1)

    matches = []
    for candidate in candidates:
        if asset is not None and candidate["asset"] != asset:
            continue
        if track is not None and candidate["track"] != track:
            continue
        if source is not None and candidate["source"] != source:
            continue
        if version is not None and candidate["version"] != version:
            continue
        matches.append(candidate)
    if not matches:
        if source is not None or version is not None:
            raise ServiceError(409, "recording_superseded",
                               "That recording version is no longer the selected "
                               "shared candidate; replan and confirm the new version")
        raise ServiceError(409, "candidate_unavailable",
                           "No shared candidate matches the confirmation")
    if len(matches) > 1:
        raise ServiceError(409, "candidate_ambiguous",
                           "Confirm an asset and track to disambiguate the candidate")
    return matches[0]


def confirm(db, data):
    audition = audition_of(data)
    session = load_session(db, audition)
    desk_name = data.get("desk") or data.get("confirming_desk")
    if desk_name is None:
        raise ValueError("A confirming desk is required")
    desk = identifier(desk_name)
    at = at_of(data)
    if desk not in session["desks"]:
        raise ServiceError(409, "desk_not_on_audition",
                           "Only the two auditioning desks confirm a recording version")
    require_access(db, desk, at)
    candidates = live_candidates(db, session, at)
    candidate = _resolve_candidate(candidates, data)
    stored = confirmation_rows(db, audition)
    db.execute("""
        INSERT INTO audition_confirm(audition,desk,asset,track,source,version,confirmed_at,changed_at)
        VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(audition,desk,asset,track) DO UPDATE SET
            source=excluded.source, version=excluded.version, changed_at=excluded.changed_at
    """, (audition, desk, candidate["asset"], candidate["track"],
          candidate["source"], candidate["version"], at, at))
    stored = confirmation_rows(db, audition)
    invalidated = refresh_handoffs(db, audition, at, candidates, stored,
                                   session["desks"], create=True)
    rows = handoff_rows(db, audition, candidate["asset"], candidate["track"])
    view = candidate_view(candidate, stored, session["desks"], rows,
                          fingerprint_of(audition, candidate))
    return {
        "audition": audition,
        "session": audition,
        "desk": desk,
        "asset": candidate["asset"],
        "track": candidate["track"],
        "source": candidate["source"],
        "version": candidate["version"],
        "recording_version": candidate["version"],
        "recording_ref": view["recording_ref"],
        "confirmed": True,
        "valid": True,
        "confirmed_at": at,
        "candidate": view,
        "both_confirmed": view["both_confirmed"],
        "confirmed_by": view["confirmed_by"],
        "missing_desks": view["missing_desks"],
        "accepted": view["accepted"],
        "ready": view["ready"],
        "handoff": view["handoff"],
        "handoff_state": view["handoff_state"],
        "invalidated_handoffs": invalidated,
    }


def read(db, data):
    audition = audition_of(data)
    session = load_session(db, audition)
    at = at_of(data)
    desk = audition_desk_of(data, session)
    require_access(db, desk, at)
    refresh_handoffs(db, audition, at, live_candidates(db, session, at),
                     confirmation_rows(db, audition), session["desks"],
                     create=False)
    return sheet_view(db, session, at)


def receipt(db, data):
    audition = audition_of(data)
    session = load_session(db, audition)
    at = at_of(data)
    desk = audition_desk_of(data, session)
    require_access(db, desk, at)
    state = data.get("state")
    if state is not None and state not in HANDOFF_STATES:
        raise ValueError("Unknown handoff state")
    rows = handoff_rows(db, audition)
    views = visible_handoffs(db, session, at, rows)
    if state is not None:
        views = [view for view in views if view["state"] == state]
    receipts = [view for view in views if view["state"] == STATE_ACKNOWLEDGED]
    pending = [view for view in views if view["state"] == STATE_PENDING]
    invalidated = [view for view in views if view["state"] == STATE_INVALIDATED]
    return {
        "audition": audition,
        "session": audition,
        "desks": list(session["desks"]),
        "audition_desk": session["audition_desk"],
        "at": at,
        "handoffs": views,
        "receipts": receipts,
        "acknowledged": receipts,
        "receipt_count": len(receipts),
        "pending": pending,
        "pending_count": len(pending),
        "invalidated": invalidated,
        "invalidated_count": len(invalidated),
        "masked": [view for view in views if view["masked"]],
        "masked_count": sum(1 for view in views if view["masked"]),
    }


def _handoff_by_key(db, audition, data):
    for key in ("handoff", "handoff_id", "receipt", "receipt_id", "delivery", "id"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return db.execute(
                "SELECT * FROM audition_handoff WHERE audition=? AND handoff=?",
                (audition, identifier(value),
                 )).fetchone(), identifier(value)
    asset = data.get("asset", data.get("clip"))
    track = data.get("track")
    if asset is not None:
        asset = identifier(asset)
    if track is not None:
        timecode_search.enum(track, timecode_search.TRACKS, "track")
    if asset is None:
        return None, (asset, track)
    rows = [row for row in handoff_rows(db, audition, asset, track)
            if row["state"] in (STATE_PENDING, STATE_ACKNOWLEDGED
                                , STATE_INVALIDATED)]
    for state in (STATE_PENDING, STATE_ACKNOWLEDGED, STATE_INVALIDATED):
        for row in rows:
            if row["state"] == state:
                return row, (asset, track)
    return None, (asset, track)


def acknowledge(db, data):
    audition = audition_of(data)
    session = load_session(db, audition)
    at = at_of(data)
    desk = audition_desk_of(data, session)
    require_access(db, desk, at)
    candidates = live_candidates(db, session, at)
    stored = confirmation_rows(db, audition)
    # Settle the sheet first: stale pending handoffs are voided here, in ledger
    # order with any concurrent revocation that committed before this write.
    refresh_handoffs(db, audition, at, candidates, stored, session["desks"],
                     create=True)
    row, key = _handoff_by_key(db, audition, data)
    if row is None and key[0] is not None:
        candidate = next((entry for entry in candidates
                          if entry["asset"] == key[0] and entry["track"] == key[1]),
                         None)
        if candidate is not None:
            row = current_handoff(handoff_rows(db, audition, key[0], key[1]),
                                  key[0], key[1],
                                  fingerprint_of(audition, candidate))
    if row is None:
        raise ServiceError(404, "handoff_missing",
                           "No handoff matches the acknowledgement")
    if row["state"] == STATE_INVALIDATED:
        raise ServiceError(410, "handoff_invalidated",
                           "The shared candidate changed; the unacknowledged handoff was voided")
    if row["state"] == STATE_ACKNOWLEDGED:
        view = handoff_view(row)
        view.update({"acknowledged": True, "already": True, "replayed": False})
        return view
    candidate = None
    for entry in candidates:
        if entry["asset"] == row["asset"] and entry["track"] == row["track"]:
            candidate = entry
            break
    if candidate is None:
        void(db, row, at)
        raise ServiceError(410, "handoff_invalidated",
                           "The shared candidate no longer exists; the handoff was voided")
    fingerprint = fingerprint_of(audition, candidate)
    if row["fingerprint"] != fingerprint:
        void(db, row, at)
        raise ServiceError(410, "handoff_invalidated",
                           "The shared candidate changed; the handoff was voided")
    if candidate_confirms(candidate, stored, session["desks"])[2]:
        void(db, row, at)
        raise ServiceError(410, "handoff_invalidated",
                           "A desk no longer confirms this recording version; the handoff was voided")
    presented = data.get("fingerprint")
    if presented is not None:
        if not isinstance(presented, str) or len(presented) != 64:
            raise ValueError("A 64-character handoff fingerprint is required")
        if presented != row["fingerprint"]:
            raise ServiceError(409, "handoff_conflict",
                               "Receipt fingerprint differs from the live handoff")
    db.execute(
        "UPDATE audition_handoff SET state=?,acknowledged_at=?,changed_at=? "
        "WHERE handoff=? AND state=?",
        (STATE_ACKNOWLEDGED, at, at, row["handoff"], STATE_PENDING),
    )
    updated = db.execute("SELECT * FROM audition_handoff WHERE handoff=?",
                         (row["handoff"],)).fetchone()
    view = handoff_view(updated)
    view.update({
        "acknowledged": True,
        "already": False,
        "replayed": False,
        "received": True,
        "missing_desks": [],
    })
    return view


def reconcile(db, data):
    audition = audition_of(data)
    session = load_session(db, audition)
    at = at_of(data)
    desk = audition_desk_of(data, session)
    require_access(db, desk, at)
    candidates = live_candidates(db, session, at)
    stored = confirmation_rows(db, audition)
    invalidated = refresh_handoffs(db, audition, at, candidates, stored,
                                   session["desks"], create=True)
    views = visible_handoffs(db, session, at, handoff_rows(db, audition))
    pending = [view for view in views if view["state"] == STATE_PENDING]
    acknowledged = [view for view in views if view["state"] == STATE_ACKNOWLEDGED]
    return {
        "audition": audition,
        "session": audition,
        "at": at,
        "candidates": [candidate_view(candidate, stored, session["desks"],
                                      handoff_rows(db, audition),
                                      fingerprint_of(audition, candidate))
                       for candidate in candidates],
        "candidate_count": len(candidates),
        "pending_handoffs": pending,
        "pending_count": len(pending),
        "receipts": acknowledged,
        "receipt_count": len(acknowledged),
        "invalidated": [view for view in views if view["state"] == STATE_INVALIDATED],
        "newly_invalidated": invalidated,
        "invalidated_count": len(invalidated),
        "ready": pending,
    }


# ---------------------------------------------------------------------------
# Hooks run inside the caller's immediate write transaction
# ---------------------------------------------------------------------------

def after_source_change(db, change, data=None):
    """Void pending handoffs bound to a source whose head moved."""
    source = change["source"]
    enabled = bool(change.get("enabled", True))
    head = db.execute("SELECT version, enabled FROM source_head WHERE source=?",
                      (source,)).fetchone()
    if head is not None and not head["enabled"]:
        enabled = False
    head_version = head["version"] if head is not None else change["version"]
    when = 0
    if isinstance(data, dict) and data.get("effective") is not None:
        try:
            when = integer(data["effective"], "effective")
        except ValueError:
            when = 0
    touched = []
    for row in db.execute(
            "SELECT * FROM audition_handoff WHERE source=? AND state=?",
            (source, STATE_PENDING)):
        if not enabled or row["version"] != head_version:
            void(db, row, when)
            touched.append(row["handoff"])
    return touched


def after_access_change(db, desk, at):
    """Void pending handoffs whose shared candidate is gone after a grant move."""
    touched = []
    for session in db.execute("SELECT * FROM audition_session").fetchall():
        session = dict(session)
        session["desks"] = json.loads(session["desks"])
        session["query"] = json.loads(session["query"])
        if desk not in session["desks"]:
            continue
        try:
            live = {(candidate["asset"], candidate["track"],
                    candidate["source"], candidate["version"])
                    for candidate in live_candidates(db, session, at)}
        except ServiceError:
            live = set()
        for row in db.execute(
                "SELECT * FROM audition_handoff WHERE audition=? AND state=?",
                (session["audition"], STATE_PENDING)):
            if (row["asset"], row["track"], row["source"],
                    row["version"]) not in live:
                void(db, row, at)
                touched.append(row["handoff"])
    return touched


# ---------------------------------------------------------------------------
# Action registry
# ---------------------------------------------------------------------------

PLAN_ALIASES = {
    "plan-audition": plan,
    "plan-audition-candidates": plan,
    "plan-shared-audition": plan,
    "plan-audition-sheet": plan,
    "build-audition-candidate": plan,
    "build-audition-sheet": plan,
    "audition-plan": plan,
    "audition-sheet-plan": plan,
    "find-audition-candidates": plan,
}

CONFIRM_ALIASES = {
    "confirm-audition": confirm,
    "confirm-audition-version": confirm,
    "confirm-auditioned-version": confirm,
    "confirm-recording-version": confirm,
    "confirm-desk-version": confirm,
    "confirm-recording": confirm,
    "audition-confirm": confirm,
    "confirm-audition-candidate": confirm,
}

READ_ALIASES = {
    "read-audition": read,
    "read-audition-sheet": read,
    "read-audition-candidates": read,
    "audition-candidates": read,
    "audition-sheet": read,
    "read-shared-audition": read,
    "list-audition-candidates": read,
    "audition-inbox": read,
    "audition-board": read,
}

ACK_ALIASES = {
    "acknowledge-audition": acknowledge,
    "acknowledge-audition-handoff": acknowledge,
    "acknowledge-handoff": acknowledge,
    "acknowledge-audition-receipt": acknowledge,
    "sign-audition-handoff": acknowledge,
    "accept-audition-handoff": acknowledge,
    "confirm-audition-handoff": acknowledge,
}

RECEIPT_ALIASES = {
    "read-audition-handoffs": receipt,
    "read-handoff-receipts": receipt,
    "audition-handoffs": receipt,
    "audition-receipts": receipt,
    "list-audition-handoffs": receipt,
    "read-audition-receipts": receipt,
}

RECONCILE_ALIASES = {
    "reconcile-audition": reconcile,
    "reconcile-audition-sheet": reconcile,
    "reconcile-audition-candidates": reconcile,
    "audition-reconcile": reconcile,
}

ACTIONS = {}
ACTIONS.update(PLAN_ALIASES)
ACTIONS.update(CONFIRM_ALIASES)
ACTIONS.update(READ_ALIASES)
ACTIONS.update(ACK_ALIASES)
ACTIONS.update(RECEIPT_ALIASES)
ACTIONS.update(RECONCILE_ALIASES)

# Confirmations and acknowledgements are natural-key idempotent; planning and
# reads always recompute against live access, source and candidate state.
REPLAY_ACTIONS = set(CONFIRM_ALIASES) | set(ACK_ALIASES)

# Direct domain-level aliases.
plan_audition = plan
confirm_audition = confirm
confirm_version = confirm
read_audition = read
read_handoffs = receipt
acknowledge_handoff = acknowledge
