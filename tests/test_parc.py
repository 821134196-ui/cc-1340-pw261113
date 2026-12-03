"""Unit + integration tests for the PARC resource controller.

Run with:  python3 run_tests.py   (or PYTHONPATH=src python3 -m unittest discover -s tests)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from parc.engine import Engine, SimConfig  # noqa: E402
from parc.ledger import ShardLedger  # noqa: E402
from parc.metrics import aggregate, extract_summary  # noqa: E402
from parc.model import (  # noqa: E402
    CompletionReceipt,
    GrantReceipt,
    JobState,
)
from parc.scenarios import churn_revoke_script  # noqa: E402
from parc.verification import completion_race_probe  # noqa: E402


def run_churn(seed: int, mode: str, num_shards: int = 48) -> Engine:
    script = churn_revoke_script(revoke_mode=mode)
    eng = Engine(seed=seed, script=script, revoke_mode=mode,
                 config=SimConfig(num_shards=num_shards))
    eng.run()
    return eng


class LedgerOwnershipTests(unittest.TestCase):
    def test_claim_commit_happy_path(self):
        led = ShardLedger(num_shards=2, work_durations=[1.0, 2.0])
        t = led.claim(0.0, "E1", generation=1)
        self.assertIsNotNone(t)
        r = led.commit(CompletionReceipt("C1", 0, t, "E1", 1.0), 2.0, 1)
        self.assertTrue(r.accepted, r.reason)
        self.assertEqual(led.committed_count(), 1)
        self.assertEqual(led.duplicate_output_records(), 0)

    def test_stale_ticket_after_requeue_rejected(self):
        led = ShardLedger(num_shards=1, work_durations=[1.0])
        t1 = led.claim(0.0, "E-old", generation=1)
        led.requeue(0, 3.0, "whole_revoke")
        t2 = led.claim(3.1, "E-new", generation=2)
        # Old owner's late receipt: generation + ticket both stale.
        old = CompletionReceipt("C-old", 0, t1, "E-old", 2.0)
        r = led.commit(old, 6.0, current_generation=2)
        self.assertFalse(r.accepted)
        self.assertEqual(r.reason, "stale_generation_completion")
        # New owner commits fine.
        new = CompletionReceipt("C-new", 0, t2, "E-new", 6.0)
        r2 = led.commit(new, 6.2, current_generation=2)
        self.assertTrue(r2.accepted)
        self.assertEqual(len(led.outputs), 1)

    def test_duplicate_completion_receipt_idempotent(self):
        led = ShardLedger(num_shards=1)
        t = led.claim(0.0, "E1", 1)
        rcpt = CompletionReceipt("C1", 0, t, "E1", 1.0)
        self.assertTrue(led.commit(rcpt, 2.0, 1).accepted)
        again = led.commit(rcpt, 2.1, 1)
        self.assertFalse(again.accepted)
        self.assertEqual(again.reason, "duplicate_completion_receipt")
        self.assertEqual(len(led.outputs), 1)

    def test_unsafe_mode_records_duplicate_output(self):
        led = ShardLedger(num_shards=1, verify_ownership=False)
        t1 = led.claim(0.0, "E-old", 1)
        led.requeue(0, 3.0, "race")
        t2 = led.claim(3.1, "E-new", 2)
        led.commit(CompletionReceipt("C-old", 0, t1, "E-old", 2.0), 6.0, 2)
        led.commit(CompletionReceipt("C-new", 0, t2, "E-new", 6.0), 6.2, 2)
        self.assertEqual(len(led.outputs), 2)
        self.assertEqual(led.duplicate_output_records(), 1)

    def test_reshuffle_migration_fences_claim(self):
        import random
        led = ShardLedger(num_shards=6)
        tickets = []
        for _ in range(6):
            tickets.append(led.claim(0.0, f"E{_}", 1))
        info = led.reshuffle(10.0, random.Random(1), migrate_prob=1.0)
        self.assertEqual(len(info["migrated"]), 6)
        self.assertEqual(led.claimed_count(), 0)
        self.assertEqual(led.pending_count(), 6)
        # Every old ticket is now invalid.
        for t in tickets:
            r = led.commit(CompletionReceipt(f"C-{t.nonce}", t.shard_id, t,
                                             t.executor_id, 11.0), 12.0, 1)
            self.assertFalse(r.accepted)


class GrantReceiptValidationTests(unittest.TestCase):
    def _controller(self, seed=1):
        eng = Engine(seed=seed, script=[], revoke_mode="whole_kill",
                     config=SimConfig(num_shards=4, max_time=10))
        return eng, eng.controller

    def test_partial_then_scale_down_budget_caps_acceptance(self):
        eng, c = self._controller()
        c.set_desired(0.0, 8)
        rid = next(iter(c.requests))
        req = c.requests[rid]
        c.set_desired(2.0, 3)  # scale down before the grant arrives
        receipt = GrantReceipt("GR-T1", rid, 1, 8, decided_at=2.0, generation=1)
        c.on_grant(5.0, receipt)
        self.assertEqual(c.counters["grant_accepted_after_scale_down"], 1)
        self.assertEqual(c.active_alloc_count(), 3)  # budget = desired 3
        self.assertEqual(c.counters["grant_slots_returned"], 5)  # excess returned
        self.assertEqual(len(c.executors), 3)
        self.assertTrue(all(e.state.value == "starting" for e in c.executors.values()))

    def test_late_grant_after_terminal_cancel_rejected_and_returned(self):
        eng, c = self._controller(seed=2)
        c.set_desired(0.0, 6)
        rid = next(iter(c.requests))
        req = c.requests[rid]
        c.cancel_terminal(5.0, "unit-cancel")
        self.assertEqual(c.state, JobState.CANCELED)
        late = GrantReceipt("GR-LATE", rid, 1, 4, decided_at=5.0,
                            generation=req.generation)
        c.on_grant(8.0, late)
        self.assertEqual(c.counters["grant_late_grant_after_cancel"], 1)
        self.assertEqual(c.active_alloc_count(), 0)
        # The rejected grant's quota was released back to the scheduler.
        self.assertGreaterEqual(c.scheduler.released_slots, 4)

    def test_duplicate_grant_receipt_idempotent(self):
        eng, c = self._controller()
        c.set_desired(0.0, 4)
        rid = next(iter(c.requests))
        rcpt = GrantReceipt("GR-DUP", rid, 1, 4, 0.0, 1)
        c.on_grant(1.0, rcpt)
        n_exec = len(c.executors)
        c.on_grant(1.1, GrantReceipt("GR-DUP", rid, 1, 4, 0.0, 1))
        self.assertEqual(c.counters["grant_duplicate_receipt"], 1)
        self.assertEqual(len(c.executors), n_exec)

    def test_whole_revoke_generation_fences_old_grant(self):
        eng, c = self._controller(seed=3)
        c.set_desired(0.0, 6)
        old_rid = next(iter(c.requests))
        c.revoke_whole_kill(5.0, "unit-revoke")
        self.assertEqual(c.generation, 2)
        # Old-generation receipt -> stale generation.
        c.on_grant(6.0, GrantReceipt("GR-OLD", old_rid, 1, 6, 5.0, generation=1))
        self.assertEqual(c.counters["grant_stale_generation_grant"], 1)
        # Same old request id but echoed under new generation -> request canceled.
        c.on_grant(7.0, GrantReceipt("GR-NEWGEN", old_rid, 2, 6, 6.0, generation=2))
        self.assertEqual(c.counters["grant_canceled_request_late_grant"], 1)


class RevocationPolicyE2ETests(unittest.TestCase):
    def test_whole_kill_reclaims_claimed_shards_and_completes(self):
        for seed in (1, 4):
            with self.subTest(seed=seed):
                eng = run_churn(seed, "whole_kill")
                self.assertEqual(eng.stop_reason, "all_committed")
                self.assertEqual(eng.ledger.committed_count(), 48)
                self.assertTrue(eng.controller.revoke_count >= 1)
                self.assertGreaterEqual(
                    eng.controller.counters["shards_reclaimed_by_revoke"], 1)
                self.assertEqual(eng.ledger.duplicate_output_records(), 0)
                self.assertGreater(eng.controller.counters["executors_killed"], 0)

    def test_drain_return_has_zero_revoke_reclaim_and_completes(self):
        for seed in (1, 4):
            with self.subTest(seed=seed):
                eng = run_churn(seed, "return_unused_drain")
                self.assertEqual(eng.stop_reason, "all_committed")
                self.assertEqual(eng.ledger.committed_count(), 48)
                self.assertEqual(
                    eng.controller.counters["shards_reclaimed_by_revoke"], 0)
                self.assertEqual(eng.ledger.duplicate_output_records(), 0)
                handled = (
                    eng.controller.counters["executors_draining"]
                    + eng.controller.counters["unused_alloc_slots_returned_at_revoke"]
                    + eng.controller.counters["pending_request_slots_canceled_at_revoke"]
                )
                self.assertGreater(handled, 0)
                # Draining executors must eventually exit gracefully.
                self.assertGreater(eng.controller.counters["executors_exited_gracefully"], 0)

    def test_paired_runs_deterministic(self):
        a = run_churn(7, "whole_kill")
        b = run_churn(7, "whole_kill")
        sa = extract_summary(a, seed=7, policy="whole_kill", scenario="churn_revoke")
        sb = extract_summary(b, seed=7, policy="whole_kill", scenario="churn_revoke")
        for key in ("finish_time", "duplicate_attempts", "claims_total",
                    "total_queue_wait_s", "shards_reclaimed_by_revoke"):
            self.assertEqual(sa[key], sb[key], key)

    def test_ownership_race_probe(self):
        probe = completion_race_probe()
        self.assertTrue(probe["ownership_check_prevents_duplicate"])
        self.assertEqual(probe["arms"]["validated"]["duplicate_outputs"], 0)
        self.assertEqual(probe["arms"]["unvalidated"]["duplicate_outputs"], 1)


class CancelArmAndPipelineTests(unittest.TestCase):
    def test_cancel_verification_arm_invariants(self):
        from parc.experiment import run_cancel_verification
        runs = run_cancel_verification([0])
        r = runs[0]
        self.assertEqual(r["controller_state"], "canceled")
        self.assertEqual(r["pool_allocated_at_end"], 0)
        self.assertGreaterEqual(
            r["grant_decisions"].get("grant_late_grant_after_cancel", 0), 1)
        self.assertGreaterEqual(
            r["grant_decisions"].get("grant_duplicate_receipt", 0), 1)

    def test_full_pipeline_writes_artifacts_and_valid_svg(self):
        from parc.experiment import run_all
        from parc.report import build_report
        from parc.charts import make_all_charts
        with tempfile.TemporaryDirectory() as td:
            data = run_all([0], td)
            for name in ("runs.csv", "aggregate.json", "raw_runs.json",
                         "showcase.json", "cancel_verification.json",
                         "ownership_probe.json"):
                p = os.path.join(td, name)
                self.assertTrue(os.path.isfile(p), name)
                self.assertGreater(os.path.getsize(p), 0)
            # JSON files parse.
            with open(os.path.join(td, "aggregate.json"), encoding="utf-8") as fh:
                agg = json.load(fh)
            self.assertIn("whole_kill", agg)
            self.assertIn("return_unused_drain", agg)
            with open(os.path.join(td, "cancel_verification.json"), encoding="utf-8") as fh:
                cancel_doc = json.load(fh)
            self.assertEqual(cancel_doc["seeds"], 1)
            self.assertEqual(cancel_doc["injected_late_receipts_total"], 1)
            self.assertGreaterEqual(cancel_doc["duplicate_receipts_rejected_total"], 1)
            self.assertTrue(cancel_doc["all_pool_returned"])
            self.assertTrue(cancel_doc["all_controller_canceled"])
            # Charts + report build and SVGs are well-formed XML.
            report = build_report(td, data)
            self.assertTrue(os.path.isfile(report["markdown"]))
            self.assertTrue(os.path.isfile(report["html"]))
            self.assertEqual(set(report["charts"]),
                             {"comparison", "timeline", "revocation", "ownership"})
            for name, path in report["charts"].items():
                self.assertTrue(os.path.isfile(path), name)
                ET.parse(path)  # raises if malformed
                with open(path, encoding="utf-8") as fh:
                    self.assertIn("<svg", fh.read(200))
            # HTML is self-contained: all four SVGs inlined.
            html_text = open(report["html"], encoding="utf-8").read()
            self.assertEqual(html_text.count("<svg"), 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
