"""Recording summaries computed from retained, unthinned observations."""
from __future__ import annotations

import math

from rumble_rank.history import point_status


def recording_report(points: list[dict], sample_seconds: float = 30) -> dict:
    points = sorted(points, key=lambda p: p['t'])
    live = next((p for p in points if point_status(p) == 2), None)
    reported = next((p['s'] for p in points if isinstance(p.get('s'), (int, float))
                     and 0 < p['s'] <= p['t'] and point_status(p) != 1), None)
    origin = (live.get('s') or live['t']) if live else reported
    if live and (not isinstance(origin, (int, float)) or origin > live['t'] or origin <= 0):
        origin = live['t']
    basis = 'live_start' if live or reported else 'first_sample'
    if origin is None:
        origin = points[0]['t'] if points else None
    eligible = []
    state = None
    for point in points:
        observed = point_status(point)
        if observed is not None:
            state = observed
        if state in (0, 1) or (origin is not None and point['t'] < origin):
            continue
        eligible.append(point)
    def measured(key):
        return [p for p in eligible if isinstance(p.get(key), (int, float))
                and math.isfinite(p[key]) and p[key] >= 0]
    viewers, likes, ranks, chat = (measured(k) for k in ('v', 'l', 'r', 'm'))
    ranks = [p for p in ranks if p['r'] > 0]
    weighted = covered = 0.0
    max_gap = max(90, float(sample_seconds or 30) * 3)
    # Never bridge a missing viewer sample, a waiting/ended interval, or a gap.
    eligible_ids = {id(p) for p in eligible}
    for a, b in zip(points, points[1:]):
        dt = b['t'] - a['t']
        if (id(a) in eligible_ids and id(b) in eligible_ids and 0 < dt <= max_gap
                and isinstance(a.get('v'), (int, float)) and math.isfinite(a['v']) and a['v'] >= 0
                and isinstance(b.get('v'), (int, float)) and math.isfinite(b['v']) and b['v'] >= 0):
            weighted += a['v'] * dt
            covered += dt
    peak = max(viewers, key=lambda p: p['v']) if viewers else None
    busiest = max(chat, key=lambda p: p['m']) if chat else None
    return {
        'scope': 'retained_recording', 'alignment_at': origin, 'alignment_basis': basis,
        'first_at': eligible[0]['t'] if eligible else None,
        'last_at': eligible[-1]['t'] if eligible else None,
        'samples': len(eligible), 'total_samples': len(points),
        'observed_seconds': eligible[-1]['t'] - eligible[0]['t'] if eligible else 0,
        'viewer_coverage_seconds': covered,
        'average_viewers': round(weighted / covered, 1) if covered else None,
        'peak_viewers': peak['v'] if peak else None,
        'peak_viewers_at': peak['t'] if peak else None,
        'best_rank': min(p['r'] for p in ranks) if ranks else None,
        'likes_change': likes[-1]['l'] - likes[0]['l'] if len(likes) >= 2 else None,
        'likes_first_at': likes[0]['t'] if likes else None,
        'likes_last_at': likes[-1]['t'] if likes else None,
        'peak_chat_per_minute': busiest['m'] if busiest else None,
        'peak_chat_at': busiest['t'] if busiest else None,
        'max_gap_seconds': max_gap,
    }
