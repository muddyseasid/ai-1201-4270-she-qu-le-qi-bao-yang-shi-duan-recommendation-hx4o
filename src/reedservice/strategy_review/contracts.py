from dataclasses import dataclass

from ..schema import ContractError, key, text
from ..bench_turnover.contracts import ServiceReliability

# A niche instrument must keep at least this many deliverable first-pick slots.
DEFAULT_MINIMUM_COVERAGE = 1


@dataclass(frozen=True, slots=True)
class StrategyProposalRequest:
    proposal_id: str
    lane: str
    instrument: str
    minimum_coverage: int
    candidate: dict

    @classmethod
    def parse(cls, raw):
        unexpected = raw.keys() - {'proposal_id', 'lane', 'instrument', 'minimum_coverage', 'candidate'}
        if unexpected:
            raise ContractError('unknown_proposal_field', min(unexpected))
        candidate = raw.get('candidate')
        if not isinstance(candidate, dict):
            raise ContractError('invalid_candidate', 'candidate must be a bench_turnover policy object')
        lane = key(raw.get('lane', 'global'), 'lane')
        instrument = text(raw.get('instrument', 'default'), 'instrument', 160)
        minimum_coverage = raw.get('minimum_coverage', DEFAULT_MINIMUM_COVERAGE)
        if type(minimum_coverage) is not int or not 0 <= minimum_coverage <= 20:
            raise ContractError('invalid_minimum_coverage', 'minimum_coverage')
        return cls(key(raw.get('proposal_id'), 'proposal_id'), lane, instrument,
                   minimum_coverage, candidate)


def parse_candidate(candidate, lane):
    # The candidate is validated through the same contract the live ledger uses.
    payload = dict(candidate)
    payload.setdefault('lane', lane)
    payload.setdefault('ref', key(candidate.get('ref', 'candidate-policy'), 'ref'))
    return ServiceReliability.parse(payload)
