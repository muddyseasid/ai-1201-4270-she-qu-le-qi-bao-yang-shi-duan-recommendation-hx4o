import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from reedservice.desk import BenchDesk
from reedservice.schema import BenchInquiry, ContractError, RepairSlot, WorkshopReview
from reedservice.bench_turnover import decisions as engine
from reedservice.bench_turnover.contracts import ServiceReliability
from reedservice.strategy_review.replay import replay

SAMPLE = json.loads(
    (Path(__file__).resolve().parents[1] / 'sample_data' / 'reed_bench_availability.json').read_text(
        encoding='utf-8'))
DEMAND = SAMPLE['demand']


def candidate(ref='candidate-policy', *, neutral=0.3, temperature=0.2, weight=0.9, ceiling=0.82, field='return_ratio'):
    return {'ref': ref, 'lane': 'global', 'weight': weight, 'starts': 19100,
            'field': field, 'neutral': neutral, 'temperature': temperature, 'ceiling': ceiling}


def policy_rows():
    return [ServiceReliability.parse({
        'ref': 'p', 'lane': 'global', 'weight': 0.55, 'starts': 19100,
        'field': 'return_ratio', 'neutral': 0.3, 'temperature': 0.2, 'ceiling': 0.82})]


class StrategyDesk(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.desk = BenchDesk(Path(root.name) / 'strategy.sqlite')
        self.desk.publish(SAMPLE['seed'])

    def propose(self, pid='repair-rate-v2', minimum_coverage=1, **overrides):
        payload = {'proposal_id': pid, 'lane': 'global', 'instrument': '单簧管',
                   'minimum_coverage': minimum_coverage, 'candidate': candidate(**overrides)}
        return self.desk.propose_strategy(payload, 'operator')

    def evaluate(self, pid='repair-rate-v2', demand=None):
        return self.desk.evaluate_strategy(
            {'proposal_id': pid, 'demand': demand or DEMAND}, 'operator')

    def grant(self, pid='repair-rate-v2'):
        return self.desk.grant_strategy({'proposal_id': pid}, 'operator')


class TestFutureReportGuard(TestCase):
    def _frame(self, guard):
        inquiry = BenchInquiry.parse(SAMPLE['demand'])
        frame = WorkshopReview(inquiry, report_guard=guard)
        frame.available_benches['future-bench'] = RepairSlot(
            'future-bench', 'future', 'north',
            {'return_ratio': 0.4,
             'turnover_report': {'major': 2, 'unit': 'hours', 'time': DEMAND['at'] + 1, 'value': 2.0}})
        frame.available_benches['stale-bench'] = RepairSlot(
            'stale-bench', 'stale', 'north',
            {'return_ratio': 0.4,
             'turnover_report': {'major': 2, 'unit': 'hours', 'time': DEMAND['at'] - 1, 'value': 2.0}})
        return frame

    def test_report_later_than_query_clock_is_excluded_from_replay_scoring(self):
        guarded = self._frame(True)
        engine.evaluate_priority(guarded, policy_rows())
        self.assertNotIn('future-bench', guarded.available_benches)
        self.assertIn('stale-bench', guarded.available_benches)
        self.assertEqual(guarded.turnaround_issues['future_turnover_report'], 1)

    def test_live_path_without_guard_keeps_future_report(self):
        unguarded = self._frame(False)
        engine.evaluate_priority(unguarded, policy_rows())
        self.assertIn('future-bench', unguarded.available_benches)
        self.assertNotIn('future_turnover_report', unguarded.turnaround_issues)


class TestReplayIsolation(StrategyDesk):
    def test_replay_does_not_promote_policy_or_change_revision(self):
        revision = self.desk.status()['revision']
        self.propose()
        evaluation = self.evaluate()
        # The replay produces both frames but never writes a release.
        self.assertEqual(self.desk.status()['revision'], revision)
        self.assertEqual(evaluation['clock'], DEMAND['at'])
        self.assertTrue(evaluation['baseline']['ordered'])
        # The reservation entry still answers with the old policy before approval.
        live = self.desk.lookup(DEMAND)
        self.assertNotIn('strategy_grant', live['context'])

    def test_future_dated_sample_report_is_flagged_in_evaluation(self):
        self.propose()
        evaluation = self.evaluate()
        # replacement-c carries turnover_report.time=20001, later than the 20000 query clock.
        self.assertIn('replacement-c', evaluation['future_reports_ignored'])

    def test_replay_frames_use_identical_frozen_profiles(self):
        with self.desk.journal.transaction() as db:
            profiles = self.desk.journal.read_profiles(db, self.desk.journal.head(db))
            withdrawn = self.desk.journal.withdrawal_refs(db)
        baseline, candidate_frame = replay(DEMAND, profiles, withdrawn, candidate(), report_guard=True)
        self.assertEqual(baseline.bench_profiles, candidate_frame.bench_profiles)
        self.assertTrue(baseline.report_guard and candidate_frame.report_guard)


class TestApprovalAndTakeover(StrategyDesk):
    def test_grant_requires_evaluation(self):
        self.propose(pid='not-evaluated')
        with self.assertRaises(ContractError) as seen:
            self.grant('not-evaluated')
        self.assertEqual(seen.exception.code, 'proposal_not_evaluated')

    def test_approved_policy_takes_over_reservation_first_pick(self):
        self.propose()
        evaluation = self.evaluate()
        self.assertTrue(evaluation['verdict']['approvable'])
        grant = self.grant()
        live = self.desk.lookup(DEMAND)
        self.assertEqual(live['context']['strategy_grant']['grant_id'], grant['grant_id'])
        self.assertEqual(live['context']['strategy_grant']['policy_ref'], 'candidate-policy')
        self.assertEqual([slot['ref'] for slot in live['result']], evaluation['candidate']['ordered'])

    def test_unapproved_candidate_keeps_old_policy_and_normal_first_pick(self):
        before = [slot['ref'] for slot in self.desk.lookup(DEMAND)['result']]
        # A strict ceiling removes every deliverable bench, so the verdict is not approvable.
        self.propose(pid='strict', ceiling=0.30)
        evaluation = self.evaluate('strict')
        self.assertEqual(evaluation['candidate']['coverage'], 0)
        self.assertFalse(evaluation['verdict']['approvable'])
        with self.assertRaises(ContractError) as seen:
            self.grant('strict')
        self.assertEqual(seen.exception.code, 'proposal_not_approvable')
        live = self.desk.lookup(DEMAND)
        self.assertNotIn('strategy_grant', live['context'])
        self.assertEqual([slot['ref'] for slot in live['result']], before)

    def test_niche_instrument_must_not_lose_a_first_pick_slot(self):
        # Require at least one surviving choice; the strict candidate offers zero.
        self.propose(pid='niche', minimum_coverage=1, ceiling=0.30)
        evaluation = self.evaluate('niche')
        self.assertLess(evaluation['candidate']['coverage'], 1)
        self.assertFalse(evaluation['verdict']['coverage_ok'])
        self.assertIn('coverage_below_minimum', evaluation['verdict']['reasons'])

    def test_unknown_proposal_is_rejected(self):
        with self.assertRaises(ContractError) as seen:
            self.evaluate('missing')
        self.assertEqual(seen.exception.code, 'unknown_proposal')

    def test_re_evaluation_is_repeatable_and_keeps_verdict(self):
        self.propose()
        first = self.evaluate()
        second = self.evaluate()
        self.assertEqual(first['verdict'], second['verdict'])
        self.assertEqual(first['candidate']['ordered'], second['candidate']['ordered'])

    def test_evaluation_requires_a_demand(self):
        self.propose(pid='no-demand')
        with self.assertRaises(ContractError) as seen:
            self.desk.evaluate_strategy({'proposal_id': 'no-demand'}, 'operator')
        self.assertEqual(seen.exception.code, 'missing_replay_demand')

    def test_invalid_candidate_policy_is_rejected_at_proposal(self):
        with self.assertRaises(ContractError) as seen:
            self.desk.propose_strategy(
                {'proposal_id': 'bad', 'lane': 'global', 'instrument': '单簧管',
                 'minimum_coverage': 1,
                 'candidate': {'ref': 'bad-policy', 'field': 'return_ratio'}}, 'operator')
        self.assertEqual(seen.exception.code, 'missing_policy_field')

    def test_duplicate_proposal_identifier_is_rejected(self):
        self.propose(pid='dup')
        with self.assertRaises(ContractError) as seen:
            self.propose(pid='dup')
        self.assertEqual(seen.exception.code, 'proposal_exists')


class TestWithdrawalInvalidation(StrategyDesk):
    def _granted(self):
        self.propose()
        self.evaluate()
        return self.grant()

    def test_withdrawal_endpoint_invalidates_related_grant(self):
        grant = self._granted()
        self.assertIn('replacement-a', grant['bench_refs'])
        outcome = self.desk.withdraw_bench({'withdrawals': {'replacement-a': True}}, 'operator')
        self.assertTrue(any(item['grant_id'] == grant['grant_id']
                            for item in outcome['invalidated_grants']))
        self.assertNotIn('strategy_grant', self.desk.lookup(DEMAND)['context'])
        state = next(item for item in self.desk.review_status()['grants']
                     if item['grant_id'] == grant['grant_id'])
        self.assertTrue(state['invalidated'])
        self.assertEqual(state['invalid_reason'], 'bench_withdrawn:replacement-a')

    def test_release_withdrawal_invalidates_grant_and_keeps_old_policy(self):
        grant = self._granted()
        before = [slot['ref'] for slot in self.desk.lookup(DEMAND)['result']]
        self.desk.publish({'command': 'pull-bench', 'expected': 1, 'reason': '机台撤回',
                           'operations': {}, 'withdrawals': {'replacement-b': True}})
        state = next(item for item in self.desk.review_status()['grants']
                     if item['grant_id'] == grant['grant_id'])
        self.assertTrue(state['invalidated'])
        live = self.desk.lookup(DEMAND)
        self.assertNotIn('strategy_grant', live['context'])
        self.assertTrue(live['result'])

    def test_withdrawing_unrelated_bench_keeps_grant(self):
        grant = self._granted()
        unrelated = dict(SAMPLE['seed']['operations']['bench_slots'][0])
        unrelated.update({'ref': 'no-ratio-bench', 'starts': 19700, 'ends': 20240})
        unrelated.pop('return_ratio', None)
        self.desk.publish({'command': 'add-unrelated', 'expected': 1, 'reason': '无返修率机台',
                           'operations': {'bench_slots': [unrelated]}, 'withdrawals': {}})
        self.assertNotIn('no-ratio-bench', grant['bench_refs'])
        self.desk.withdraw_bench({'withdrawals': {'no-ratio-bench': True}}, 'operator')
        self.assertEqual(
            self.desk.lookup(DEMAND)['context']['strategy_grant']['grant_id'], grant['grant_id'])

    def test_re_approval_after_invalidation_reactivates_reservation_policy(self):
        grant = self._granted()
        self.desk.withdraw_bench({'withdrawals': {'replacement-a': True}}, 'operator')
        self.assertNotIn('strategy_grant', self.desk.lookup(DEMAND)['context'])
        # The same evaluated proposal can be re-approved once the bench situation is resolved.
        regrant = self.grant()
        self.assertEqual(regrant['grant_id'], grant['grant_id'])
        record = next(item for item in self.desk.review_status()['grants']
                      if item['grant_id'] == grant['grant_id'])
        self.assertFalse(record['invalidated'])
        self.assertEqual(
            self.desk.lookup(DEMAND)['context']['strategy_grant']['grant_id'], grant['grant_id'])


class TestReservationEntryReflectsEffectiveStrategy(StrategyDesk):
    def test_query_with_existing_samples_returns_effective_policy(self):
        # Before approval: old policy.
        old = self.desk.lookup(DEMAND)
        self.assertNotIn('strategy_grant', old['context'])
        # After approval: the reservation entry reports the granted policy.
        self.propose()
        self.evaluate()
        self.grant()
        granted = self.desk.lookup(DEMAND)
        self.assertEqual(granted['context']['strategy_grant']['policy_ref'], 'candidate-policy')
        # After withdrawal invalidation: old policy is effective again.
        self.desk.withdraw_bench({'withdrawals': {'replacement-a': True}}, 'operator')
        reverted = self.desk.lookup(DEMAND)
        self.assertNotIn('strategy_grant', reverted['context'])
        self.assertTrue(reverted['result'])
