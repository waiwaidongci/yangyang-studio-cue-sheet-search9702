from concurrent.futures import ThreadPoolExecutor
import unittest

from service.errors import ServiceError
from tests.business_support import DeskCase


class AuditionCase(DeskCase):
    def setUp(self):
        super().setUp()
        self.query["at"] = self.stamp
        self.audition = "sheet-1"
        self._seeded = False
        self.desk_policy = {
            "dialogue": ["field", "commercial"],
            "mix": ["field", "commercial"],
            "audition": ["field"],
        }
        for desk, allow in self.desk_policy.items():
            self.grant(desk, allow=allow)

    def grant(self, desk, allow, deny=(), revision=None, at=None):
        data = {"desk": desk, "revision": revision or 1,
                "allow": list(allow), "deny": list(deny)}
        if at is not None:
            data["active_at"] = at
        return self.call("grant-desk", data)

    def record(self, source, asset, start, end, take="approved", audience="field",
               track="effects", version=1, scene="plaza-4"):
        if source == "lead" and version == 1:
            self._seeded = True
        return self.call("publish-source", {
            "source": source, "version": version, "caption": "take",
            "effective": 0, "expires": 750000, "audience": audience,
            "details": {"scene": scene, "fps": 24, "in": start, "out": end,
                        "track": track, "take": take, "artist": "Noémie Park",
                        "asset": asset},
        })

    def plan(self, **patch):
        data = {"audition": self.audition, "desks": ["dialogue", "mix"],
                "at": self.stamp, "query": self.case["query"], **patch}
        return self.call("plan-audition", data)

    def confirm(self, desk, asset, **patch):
        data = {"audition": self.audition, "desk": desk, "asset": asset,
                "track": "effects", "at": self.stamp, **patch}
        return self.call("confirm-audition", data)

    def read(self, **patch):
        return self.call("read-audition", {"audition": self.audition,
                                          "at": self.stamp, **patch})

    def receipts(self, **patch):
        return self.call("read-audition-handoffs",
                         {"audition": self.audition, "at": self.stamp, **patch})

    def acknowledge(self, asset, **patch):
        return self.call("acknowledge-audition",
                         {"audition": self.audition, "asset": asset,
                          "track": "effects", "at": self.stamp, **patch})

    def seed_sheet(self, asset="tram"):
        if not self._seeded:
            self.record("lead", asset, 240, 300)
            self._seeded = True
        self.plan()
        self.confirm("dialogue", asset)
        self.confirm("mix", asset)


class SharedCandidates(AuditionCase):
    def test_sheet_only_uses_sources_both_desks_see(self):
        self.record("lead", "tram", 240, 300)
        self.record("other", "boom", 240, 300, audience="commercial")
        planned = self.plan()
        self.assertEqual(planned["shared_audiences"], ["commercial", "field"])
        self.assertEqual([c["asset"] for c in planned["candidates"]], ["boom", "tram"])

    def test_reduced_grant_hides_previously_shared_source(self):
        self.record("lead", "tram", 240, 300, audience="field")
        self.record("wide", "boom", 240, 300, audience="commercial")
        self.grant("mix", ["field"], revision=2, at=self.stamp)
        planned = self.plan()
        self.assertEqual(planned["shared_audiences"], ["field"])
        self.assertEqual([c["source"] for c in planned["candidates"]], ["lead"])

    def test_best_take_per_asset_and_track(self):
        self.record("lead", "tram", 240, 300)
        self.record("alt", "tram", 240, 300, take="provisional")
        self.record("boom", "tram", 240, 260, track="dialogue")
        planned = self.plan(query={"scene": "plaza-4", "fps": 24,
                                   "in": "00:00:10:00", "out": "00:00:12:00"})
        pairs = {(c["asset"], c["track"], c["source"]) for c in planned["candidates"]}
        self.assertEqual(pairs, {("tram", "effects", "lead"),
                                 ("tram", "dialogue", "boom")})

    def test_missing_desk_grant_yields_unshared_sheet(self):
        self.grant("mix", [], revision=2, at=self.stamp)
        planned = self.plan()
        self.assertEqual(planned["shared_audiences"], [])
        self.assertEqual(planned["candidates"], [])

    def test_empty_inbox_until_both_confirm(self):
        self.record("lead", "tram", 240, 300)
        self.plan()
        self.assertEqual(self.read()["inbox"], [])
        self.confirm("dialogue", "tram")
        self.assertEqual(self.read()["inbox"], [])
        self.confirm("mix", "tram")
        inbox = self.read()["inbox"]
        self.assertEqual([(entry["asset"], entry["source"]) for entry in inbox],
                         [("tram", "lead")])


class VersionConfirmation(AuditionCase):
    def test_confirmations_bind_exact_version(self):
        self.record("lead", "tram", 240, 300)
        self.plan()
        result = self.confirm("dialogue", "tram")
        self.assertEqual((result["source"], result["version"]), ("lead", 1))
        self.assertEqual(result["confirmed_by"], ["dialogue"])

    def test_desk_outside_sheet_cannot_confirm(self):
        self.record("lead", "tram", 240, 300)
        self.plan()
        with self.assertRaises(ServiceError) as caught:
            self.call("confirm-audition", {"audition": self.audition,
                                           "desk": "audition", "asset": "tram",
                                           "track": "effects", "at": self.stamp})
        self.assertEqual(caught.exception.code, "desk_not_on_audition")

    def test_confirming_superseded_version_is_rejected(self):
        self.record("lead", "tram", 240, 300)
        self.plan()
        self.record("lead", "tram", 240, 300, version=2)
        with self.assertRaises(ServiceError) as caught:
            self.confirm("dialogue", "tram", version=1)
        self.assertEqual(caught.exception.code, "recording_superseded")

    def test_same_version_survives_permission_trim(self):
        self.record("lead", "tram", 240, 300)
        self.plan()
        self.confirm("dialogue", "tram")
        self.grant("dialogue", ["field"], revision=2, at=self.stamp)
        replanned = self.plan()
        tram, = replanned["candidates"]
        self.assertEqual(tram["confirmed_by"], ["dialogue"])
        self.assertEqual(tram["missing_desks"], ["mix"])

    def test_replacement_candidate_starts_confirmation_over(self):
        self.record("lead", "tram", 240, 300)
        self.record("sub", "boom", 240, 300)
        self.plan()
        self.confirm("dialogue", "boom")
        self.grant("mix", ["field"], revision=2, at=self.stamp)
        self.record("annex", "boom", 240, 300)
        replanned = self.plan()
        boom, = [c for c in replanned["candidates"] if c["asset"] == "boom"]
        self.assertEqual(boom["source"], "annex")
        self.assertEqual(boom["confirmed_by"], [])

    def test_new_revision_requires_fresh_confirmation(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        self.record("lead", "tram", 240, 300, version=2)
        replanned = self.plan()
        tram, = replanned["candidates"]
        self.assertEqual(tram["version"], 2)
        self.assertEqual(tram["confirmed_by"], [])


class Handoffs(AuditionCase):
    def test_handoff_created_only_when_both_confirmed(self):
        self.record("lead", "tram", 240, 300)
        self.plan()
        self.confirm("dialogue", "tram")
        self.assertEqual(self.receipts()["handoffs"], [])
        confirmed = self.confirm("mix", "tram")
        self.assertEqual(confirmed["handoff_state"], "pending")
        self.assertEqual(self.receipts()["pending"][0]["state"], "pending")

    def test_acknowledged_receipt_survives_candidate_change(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        self.acknowledge("tram")
        self.record("lead", "tram", 240, 300, version=2)
        self.plan()
        receipt, = self.receipts()["receipts"]
        self.assertEqual(receipt["state"], "acknowledged")

    def test_pending_handoff_voided_when_candidate_changes(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        self.record("lead", "tram", 240, 300, version=2)
        replanned = self.plan()
        history = self.receipts()["handoffs"]
        # The re-record write voids the pending handoff inside its transaction;
        # the replan must not resurrect it.
        self.assertEqual([row["state"] for row in history], ["invalidated"])
        self.assertEqual(replanned["pending_count"], 0)

    def test_stale_pending_handoff_cannot_be_acknowledged(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        self.record("lead", "tram", 240, 300, version=2)
        self.plan()
        with self.assertRaises(ServiceError) as caught:
            self.acknowledge("tram")
        self.assertEqual(caught.exception.code, "handoff_invalidated")

    def test_acknowledgement_is_idempotent(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        first = self.acknowledge("tram")
        second = self.acknowledge("tram")
        self.assertEqual((first["state"], first["already"]),
                         ("acknowledged", False))
        self.assertEqual((second["state"], second["already"]),
                         ("acknowledged", True))
        self.assertEqual(first["handoff"], second["handoff"])

    def test_fingerprint_mismatch_does_not_acknowledge(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        with self.assertRaises(ServiceError) as caught:
            self.acknowledge("tram", fingerprint="f" * 64)
        self.assertEqual(caught.exception.code, "handoff_conflict")
        self.assertEqual(self.receipts()["pending"][0]["state"], "pending")

    def test_receipts_mask_sources_no_longer_mutually_visible(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        self.acknowledge("tram")
        self.grant("mix", ["solo"], revision=2, at=self.stamp)
        receipt, = self.receipts()["receipts"]
        self.assertTrue(receipt["masked"])
        self.assertIsNone(receipt["source"])
        self.assertIsNone(receipt["version"])
        self.assertEqual(receipt["asset"], "tram")

    def test_revocation_first_invalidates_pending_handoff(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        self.grant("mix", ["solo"], revision=2, at=self.stamp)
        with self.assertRaises(ServiceError) as caught:
            self.acknowledge("tram")
        self.assertEqual(caught.exception.code, "handoff_invalidated")

    def test_race_settles_by_commit_order(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()

        def acknowledge(_):
            try:
                return self.call("acknowledge-audition",
                                 {"audition": self.audition, "asset": "tram",
                                  "track": "effects", "at": self.stamp})["state"]
            except ServiceError as exc:
                return exc.code

        def revoke(_):
            return self.call("grant-desk", {"desk": "mix", "revision": 2,
                                             "allow": [], "deny": [],
                                             "active_at": self.stamp})

        with ThreadPoolExecutor(max_workers=2) as pool:
            acknowledge_result, revoke_result = [
                future.result() for future in (pool.submit(acknowledge, 0),
                                               pool.submit(revoke, 0))]
        self.assertEqual(revoke_result["revision"], 2)
        history = self.receipts()["handoffs"]
        self.assertEqual(len(history), 1)
        # Either the acknowledgement committed first (kept, masked) or the
        # revocation committed first (pending handoff voided, ack refused).
        if acknowledge_result == "acknowledged":
            self.assertEqual(history[0]["state"], "acknowledged")
            self.assertTrue(history[0]["masked"])
        else:
            self.assertEqual(acknowledge_result, "handoff_invalidated")
            self.assertEqual(history[0]["state"], "invalidated")

    def test_same_version_pending_handoff_survives_replan(self):
        self.record("lead", "tram", 240, 300)
        self.record("sub", "boom", 240, 300)
        self.plan()
        self.confirm("dialogue", "boom")
        self.confirm("mix", "boom")
        pending = self.receipts()["pending"]
        self.assertEqual([row["asset"] for row in pending], ["boom"])
        # Trim a grant that never fed the boom candidate: the same recording
        # version stays selected and the pending handoff is kept, not voided.
        self.grant("dialogue", ["field"], revision=2, at=self.stamp)
        replanned = self.plan()
        self.assertEqual(replanned["pending_count"], 1)
        kept, = self.receipts()["pending"]
        self.assertEqual((kept["source"], kept["version"]), ("sub", 1))

    def test_sheet_inbox_only_lists_both_confirmed(self):
        self.record("lead", "tram", 240, 300)
        self.record("boom", "boom", 240, 300, audience="commercial")
        self.plan()
        self.confirm("dialogue", "tram")
        self.confirm("mix", "tram")
        self.confirm("dialogue", "boom")
        inbox = self.read()["inbox"]
        self.assertEqual([entry["asset"] for entry in inbox], ["tram"])

    def test_reconcile_reports_candidates_and_receipts(self):
        self.record("lead", "tram", 240, 300)
        self.seed_sheet()
        self.acknowledge("tram")
        result = self.call("reconcile-audition",
                           {"audition": self.audition, "at": self.stamp})
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(result["receipt_count"], 1)
        self.assertEqual(result["pending_count"], 0)
