"""Bind operations for the CLI and HTTP entry points."""

from . import cue_editions, session_access, timecode_search, mix_reports, edit_handoffs


def configure(db):
    cue_editions.configure(db)
    session_access.configure(db)
    mix_reports.configure(db)
    edit_handoffs.configure(db)


ACTIONS = {
    "publish-source": cue_editions.publish,
    "withdraw-source": cue_editions.withdraw,
    "source-history": cue_editions.history,
    "grant-desk": session_access.grant,
    "desk-access": session_access.inspect,
    "block-desk": session_access.freeze,
    "desk-history": session_access.history,
    "desk-version-status": session_access.version_status,
    "preview-grant": session_access.preview_change,
    "find-overlapping-cues": timecode_search.search,
    "explain-find-overlapping-cues": timecode_search.search_explain,
    "build-mix-reference": mix_reports.build,
    "read-answer": mix_reports.read,
    "answer-metadata": mix_reports.metadata,
    "answer-diff": mix_reports.diff,
    "confirm-answer-digest": mix_reports.confirm_digest,
    "queue-delivery": edit_handoffs.enqueue,
    "preview-delivery": edit_handoffs.preview,
    "acknowledge-delivery": edit_handoffs.acknowledge,
    "cancel-delivery": edit_handoffs.cancel,
    "delivery-history": edit_handoffs.history,
    "reconcile-deliveries": edit_handoffs.reconcile,
}

# Permission checks and publication invalidation always use live state.
REPLAY_ACTIONS = {"publish-source", "withdraw-source", "grant-desk", "block-desk"}
