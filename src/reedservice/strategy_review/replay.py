"""Replay a bench_turnover policy against frozen sample data.

The replay never writes to the live ledger and never promotes a policy. It builds two
independent review frames over the same frozen profiles: one using the current ranking
policy and one using the candidate policy. Reports dated later than the replay clock are
excluded from ranking scoring (``report_guard``) so late reports cannot game the replay.
"""
from ..schema import BenchInquiry, WorkshopReview
from ..bench_turnover.contracts import ServiceReliability
from ..instrument_terms import service as terms_module
from ..bench_slots import service as slots_module
from ..booking_feature_map import service as feature_module
from ..repair_skillband import service as skill_module
from ..bench_turnover import service as turnover_module
from ..capacity_calendar import service as calendar_module
from ..appointment_options import service as options_module

PIPELINE = (
    terms_module, slots_module, feature_module, skill_module,
    turnover_module, calendar_module, options_module,
)


def build_frame(demand, profiles, withdrawn, report_guard):
    inquiry = BenchInquiry.parse(demand)
    frame = WorkshopReview(inquiry, withdrawn=set(withdrawn), report_guard=report_guard)
    source = {stage: [row for row in rows] for stage, (_, _, rows) in profiles.items()}
    for module in PIPELINE:
        profile, digest, _ = profiles.get(module.STAGE, (0, '', []))
        frame.bench_profiles[module.STAGE] = {'version': profile, 'digest': digest[:16]}
        module.evaluate(frame, source.get(module.STAGE, []))
    return frame


def overlay_candidate(turnover_rows, candidate):
    """Replace the matching-lane production policy with the candidate for one replay."""
    record = ServiceReliability.parse(candidate)
    rows = [dict(row) for row in turnover_rows if not (
        row.get('lane', 'global') == record.lane and row.get('ref') != record.ref)]
    rows.append(record.dump())
    return rows


def replay(demand, profiles, withdrawn, candidate, report_guard=True):
    """Return baseline and candidate frames over identical frozen input."""
    baseline = build_frame(demand, profiles, withdrawn, report_guard)
    candidate_profiles = dict(profiles)
    version, digest, rows = candidate_profiles[turnover_module.STAGE]
    candidate_profiles[turnover_module.STAGE] = (
        version, digest, overlay_candidate(rows, candidate))
    candidate_frame = build_frame(demand, candidate_profiles, withdrawn, report_guard)
    return baseline, candidate_frame


def summarize(frame):
    return {
        'top': frame.service_slots[0]['ref'] if frame.service_slots else None,
        'ordered': [slot['ref'] for slot in frame.service_slots],
        'coverage': len(frame.service_slots),
        'reasons': dict(sorted(frame.turnaround_issues.items())),
    }
