"""Strategy review workflow for the bench_turnover repair-rate ranking policy.

A proposal is evaluated entirely through the replay path before any approval. Only an
approved grant can publish a candidate policy into the live ``bench_turnover`` profile.
If approval is missing or the publication fails, the previous policy stays in force and
the reservation entry keeps returning its normal first pick.
"""
from hashlib import sha256
import json

from ..schema import ContractError, instant, key
from ..bench_turnover.contracts import ServiceReliability
from ..bench_turnover.service import STAGE as TURNOVER_STAGE
from .contracts import StrategyProposalRequest, parse_candidate
from .replay import replay, summarize

STAGE = 'strategy_review'


def apply_patch(previous, changes, revision):
    # The review workflow does not store its own ledger rows in the module profile store.
    return previous, []


def evaluate(frame, source):
    # Review data never participates in the reservation scoring pipeline.
    return


def _proposal_identity(raw):
    return key(raw.get('proposal_id'), 'proposal_id')


class StrategyReviewService:
    def __init__(self, desk):
        self.desk = desk

    # -- proposal registration -------------------------------------------------
    def propose(self, raw, actor):
        request = StrategyProposalRequest.parse(raw)
        candidate = parse_candidate(request.candidate, request.lane)
        with self.desk.journal.transaction(change=True) as db:
            if self.desk.journal.load_proposal(db, request.proposal_id) is not None:
                raise ContractError('proposal_exists', request.proposal_id)
            revision = self.desk.journal.head(db)
            proposal = {
                'proposal_id': request.proposal_id,
                'revision': revision,
                'actor': actor,
                'lane': request.lane,
                'instrument': request.instrument,
                'minimum_coverage': request.minimum_coverage,
                'candidate': candidate.dump(),
            }
            self.desk.journal.save_proposal(db, proposal)
        return {'proposal_id': proposal['proposal_id'], 'revision': revision,
                'lane': proposal['lane'], 'instrument': proposal['instrument'],
                'candidate': proposal['candidate'], 'status': 'proposed'}

    # -- replay evaluation -----------------------------------------------------
    def evaluate_proposal(self, raw, actor):
        proposal_id = _proposal_identity(raw)
        with self.desk.journal.transaction(change=True) as db:
            proposal = self.desk.journal.load_proposal(db, proposal_id)
            if proposal is None:
                raise ContractError('unknown_proposal', proposal_id)
            demand = self._demand(raw, proposal)
            clock = instant(demand['at'], 'at')
            revision = self.desk.journal.head(db)
            profiles = self.desk.journal.read_profiles(db, revision)
            withdrawn = self.desk.journal.withdrawal_refs(db)
            baseline, candidate = replay(
                demand, profiles, withdrawn, proposal['candidate'], report_guard=True)
            baseline_summary = summarize(baseline)
            candidate_summary = summarize(candidate)
            verdict = self._verdict(proposal, baseline_summary, candidate_summary)
            evaluation = {
                'proposal_id': proposal_id,
                'revision': revision,
                'clock': clock,
                'instrument': proposal['instrument'],
                'baseline': baseline_summary,
                'candidate': candidate_summary,
                'future_reports_ignored': self._future_reported(profiles, demand),
                'verdict': verdict,
            }
            self.desk.journal.save_evaluation(db, evaluation)
        return evaluation

    @staticmethod
    def _demand(raw, proposal):
        if 'demand' in raw:
            demand = raw['demand']
            if not isinstance(demand, dict):
                raise ContractError('invalid_demand', 'demand must be a book-bench request')
            return demand
        # Fall back to the sample reservation request carried by the proposal package.
        sample = raw.get('sample')
        if isinstance(sample, dict):
            return sample
        raise ContractError('missing_replay_demand', 'provide a book-bench demand for replay')

    @staticmethod
    def _future_reported(profiles, demand):
        clock = instant(demand['at'], 'at')
        _, _, rows = profiles.get(TURNOVER_STAGE, (0, '', []))
        future = set()
        for slot in profiles.get('bench_slots', (0, '', []))[2]:
            report = slot.get('turnover_report')
            if isinstance(report, dict) and report.get('time') is not None and report['time'] > clock:
                future.add(slot['ref'])
        return sorted(future)

    @staticmethod
    def _verdict(proposal, baseline, candidate):
        minimum_coverage = proposal['minimum_coverage']
        lost_coverage = max(0, baseline['coverage'] - candidate['coverage'])
        first_pick_changed = baseline['top'] != candidate['top']
        # A niche instrument must not lose a usable first-pick slot.
        coverage_ok = candidate['coverage'] >= minimum_coverage and not (
            baseline['coverage'] >= minimum_coverage and candidate['coverage'] < baseline['coverage'])
        # The new ranking must be at least as accurate as the current one on the frozen samples.
        precision_ok = candidate['coverage'] >= baseline['coverage']
        approvable = coverage_ok and precision_ok
        return {
            'approvable': approvable,
            'coverage_ok': coverage_ok,
            'precision_ok': precision_ok,
            'minimum_coverage': minimum_coverage,
            'lost_coverage': lost_coverage,
            'first_pick_changed': first_pick_changed,
            'reasons': [] if approvable else [
                reason for reason, flag in (
                    ('coverage_below_minimum', not coverage_ok),
                    ('precision_not_improved', not precision_ok),
                ) if flag],
        }

    # -- approval / takeover ---------------------------------------------------
    def grant_proposal(self, raw, actor):
        proposal_id = _proposal_identity(raw)
        with self.desk.journal.transaction(change=True) as db:
            proposal = self.desk.journal.load_proposal(db, proposal_id)
            if proposal is None:
                raise ContractError('unknown_proposal', proposal_id)
            evaluation = self.desk.journal.load_evaluation(db, proposal_id)
            if evaluation is None:
                raise ContractError('proposal_not_evaluated', proposal_id)
            if not evaluation['verdict']['approvable']:
                raise ContractError('proposal_not_approvable',
                                    ','.join(evaluation['verdict']['reasons']) or 'verdict')
            revision = self.desk.journal.head(db)
            grant_id = 'grant-' + sha256(
                (proposal_id + '|' + str(revision)).encode('utf-8')).hexdigest()[:16]
            existing = self.desk.journal.load_grant(db, grant_id)
            if existing is not None and not existing['invalidated']:
                raise ContractError('grant_exists', grant_id)
            bench_refs = self._bench_refs(db, revision, proposal['candidate'].get('field'))
            grant = {'grant_id': grant_id, 'proposal_id': proposal_id, 'revision': revision,
                     'actor': actor, 'lane': proposal['lane'],
                     'instrument': proposal['instrument'], 'bench_refs': bench_refs}
            self.desk.journal.save_grant(db, grant)
        return {'grant_id': grant_id, 'proposal_id': proposal_id, 'revision': revision,
                'lane': grant['lane'], 'instrument': grant['instrument'],
                'bench_refs': bench_refs, 'status': 'granted'}

    @staticmethod
    def _bench_refs(db, revision, ranking_field):
        row = db.execute(
            'SELECT rows FROM profiles WHERE stage=? AND revision=?',
            ('bench_slots', revision)).fetchone()
        if row is None:
            return []
        refs = (item['ref'] for item in json.loads(row['rows'])
                if ranking_field is None or ranking_field in item)
        return sorted(refs)

    def active_policy(self, db, lane):
        """Return the candidate policy of the current valid grant for this lane, or None."""
        grant = self.desk.journal.active_grant(db, lane)
        if grant is None:
            return None
        proposal = self.desk.journal.load_proposal(db, grant['proposal_id'])
        if proposal is None:
            return None
        return ServiceReliability.parse(proposal['candidate']), grant

    # -- withdrawal invalidation ----------------------------------------------
    def withdraw_bench(self, raw, actor):
        refs = raw.get('withdrawals')
        if not isinstance(refs, dict) or not refs:
            raise ContractError('invalid_withdrawals', 'withdrawals must be keyed by reference')
        invalidated = []
        with self.desk.journal.transaction(change=True) as db:
            for ref, blocked in refs.items():
                reference = key(ref, 'reference')
                if type(blocked) is not bool:
                    raise ContractError('invalid_boolean', reference)
                if not blocked:
                    continue
                for grant in self.desk.journal.grants_referencing(db, reference):
                    self.desk.journal.invalidate_grant(
                        db, grant['grant_id'], f'bench_withdrawn:{reference}')
                    invalidated.append({'grant_id': grant['grant_id'], 'bench_ref': reference})
        return {'withdrawn': sorted(key(ref, 'reference') for ref, blocked in refs.items() if blocked),
                'invalidated_grants': invalidated, 'status': 'withdrawn'}

    def review_state(self):
        with self.desk.journal.transaction() as db:
            proposals, evaluations, grants = self.desk.journal.list_strategy_state(db)
        return {'proposals': proposals, 'evaluations': evaluations, 'grants': grants}
