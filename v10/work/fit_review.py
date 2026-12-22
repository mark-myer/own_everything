"""How the parts of a saved revision fit together where they are drawn: every pair of solids closer than withinMm, measured on the exact
shapes. overlaps: common material (volume, where, how deep); contacts; gaps (the closest points); round fits: a pin, screw or shaft in a bore
(both diameters, the clearance, how far off centre); holes of two parts that nearly line up; and parts that touch nothing.
A pair that could not be measured is listed under notMeasured, never counted as good. Read-only.

  python3 fit_review.py <project>      stdin: {revision, withinMm?, parts?: [ids]} -> JSON"""
import json
import math
from pathlib import Path
import sys
import time

import cad_history as cad
import kernel_log
import projects

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'page'))
VOLUME_MM3 = 1e-6          # (as installed_fit.py)
TOUCH_MM = 1e-5
SECONDS = 330          # (the agent's CAD worker stops at 420 s: what is left is listed as not measured)
ROWS = 60
MOST = 2.          # mm: a rod this much thinner than the bore round it is no fit
ALIGN = .5          # two bores whose axes are this share of the smaller radius apart are meant to line up


def r3(v):
    return round(float(v), 3) + 0.


def axes_gap(a, b):
    """how far apart two parallel axes are, and how long they run beside each other (None: not parallel)"""
    import numpy as np
    if abs(abs(float(np.dot(a['axis'], b['axis']))) - 1) > 1e-6:
        return None
    apart = b['start'] - a['start']
    along = float(np.dot(apart, a['axis']))
    off = float(np.linalg.norm(apart - a['axis'] * along))
    turned = 1 if np.dot(a['axis'], b['axis']) > 0 else -1
    ends = sorted((along, along + turned * b['length']))
    return off, min(a['length'], ends[1]) - max(0., ends[0]), ends


def round_fits(first, second, a, b):
    """pins in bores, and bores that nearly line up, between two parts"""
    fits, holes = [], []
    for (hole_part, hole_list), (pin_part, pin_list) in (((a, first), (b, second)), ((b, second), (a, first))):
        for hole in (c for c in hole_list if c['bore']):
            for pin in (c for c in pin_list if not c['bore']):
                measured = axes_gap(hole, pin)
                clearance = 2 * (hole['radius'] - pin['radius'])
                if measured is None or measured[1] <= 1e-3 or measured[0] > hole['radius'] or not -MOST <= clearance <= MOST:
                    continue
                fits.append(dict(hole=hole_part, pin=pin_part, holeMm=r3(2 * hole['radius']), pinMm=r3(2 * pin['radius']), clearanceMm=r3(clearance),
                                 offCentreMm=r3(measured[0]), lengthMm=r3(measured[1]), atMm=[r3(v) for v in hole['start']]))
    for one in (c for c in first if c['bore']):
        for two in (c for c in second if c['bore']):
            measured = axes_gap(one, two)
            small = min(one['radius'], two['radius'])
            if measured is None or not 1e-3 < measured[0] <= ALIGN * small or max(measured[2][0] - one['length'], -measured[2][1]) > 2 * small:
                continue
            holes.append(dict(parts=[a, b], diametersMm=[r3(2 * one['radius']), r3(2 * two['radius'])], offMm=r3(measured[0]), atMm=[r3(v) for v in one['start']]))
    return fits, holes


@kernel_log.watched('fit review', project='pid', revision='revision')
def measure(db, pid, revision, within=1., only=None):
    import numpy as np
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from feature_cad import make
    from solid_dimensions import cylinders
    if type(revision) is not int or revision < 1:
        raise ValueError('Choose a saved CAD revision.')
    if type(within) not in (int, float) or not 0 <= within <= 50:
        raise ValueError('withinMm: the largest gap to report, 0 to 50 mm.')
    rid, doc = cad.rev(db, pid, revision)
    parts = doc['parts']
    only = set(only or [])
    if only - set(parts):
        raise ValueError('Unknown component: ' + ', '.join(sorted(only - set(parts))[:6]))
    end = time.monotonic() + SECONDS
    solid = [k for k, p in parts.items() if p.get('tip')]
    native = cad.resolve(parts, solid)
    shapes = {k: make(native[k], part=k) for k in solid}
    boxes = {}
    for k, s in shapes.items():
        b = s.BoundingBox()
        boxes[k] = (np.array([b.xmin, b.ymin, b.zmin]), np.array([b.xmax, b.ymax, b.zmax]))
    round_ = {}
    overlaps, contacts, gaps, fits, holes, missed, touching, close = [], [], [], [], [], [], set(), 0
    order = sorted(solid, key=lambda k: boxes[k][0][0])
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            if boxes[b][0][0] > boxes[a][1][0] + within:
                break
            if only and not only & {a, b}:
                continue
            if np.any(np.maximum(boxes[a][0], boxes[b][0]) - np.minimum(boxes[a][1], boxes[b][1]) > within):
                continue
            pair = [a, b]
            if time.monotonic() > end:
                missed.append(dict(parts=pair, why='out of time'))
                continue
            try:
                closest = BRepExtrema_DistShapeShape(shapes[a].wrapped, shapes[b].wrapped)
                if not closest.IsDone() or not closest.NbSolution():
                    raise ValueError('no closest points found')
                gap = closest.Value()
                if gap > within:
                    continue
                close += 1
                p, q = closest.PointOnShape1(1), closest.PointOnShape2(1)
                if gap > TOUCH_MM:
                    gaps.append(dict(parts=pair, gapMm=round(gap, 4), pointsMm=[[r3(p.X()), r3(p.Y()), r3(p.Z())], [r3(q.X()), r3(q.Y()), r3(q.Z())]]))
                else:
                    touching.update(pair)
                    common = shapes[a].intersect(shapes[b])
                    volume = abs(common.Volume())
                    if not math.isfinite(volume) or (volume > VOLUME_MM3 and not common.isValid()):
                        raise ValueError('the common material could not be measured')
                    if volume > VOLUME_MM3:
                        box, area = common.BoundingBox(), abs(common.Area())
                        row = dict(parts=pair, volumeMm3=round(volume, 4), depthMm=r3(2 * volume / area) if area else None,
                                   atMm=[r3((box.xmin + box.xmax) / 2), r3((box.ymin + box.ymax) / 2), r3((box.zmin + box.zmax) / 2)],
                                   sizeMm=[r3(box.xlen), r3(box.ylen), r3(box.zlen)])
                        if cad.designed(volume, area, cad.squeeze(parts, a, b)):
                            row['designedFit'] = True          # (the press or snap fit saved on their mate)
                        overlaps.append(row)
                    else:
                        contacts.append(dict(parts=pair, atMm=[r3(p.X()), r3(p.Y()), r3(p.Z())]))
                for k in pair:
                    if k not in round_:
                        round_[k] = cylinders(shapes[k])
                found, lined = round_fits(round_[a], round_[b], a, b)
                fits += found
                holes += lined
            except Exception as exc:
                missed.append(dict(parts=pair, why=str(exc)[:160] or type(exc).__name__))
    overlaps.sort(key=lambda x: -x['volumeMm3'])
    gaps.sort(key=lambda x: x['gapMm'])
    fits.sort(key=lambda x: (x['clearanceMm'], -x['offCentreMm']))
    holes.sort(key=lambda x: -x['offMm'])
    missed += [dict(parts=[k], why='no native solid') for k in parts if k not in shapes and (not only or k in only)]
    alone = [k for k in solid if k not in touching and (not only or k in only)]
    clash = [x for x in overlaps if not x.get('designedFit')]
    out = dict(kind='fit-review', revision=rid, withinMm=within, position='as drawn', closePairs=close,
               status='overlaps found' if clash else 'incomplete' if missed else 'no overlaps',
               counts=dict(overlaps=len(overlaps), contacts=len(contacts), gaps=len(gaps), roundFits=len(fits), holesOff=len(holes), touchNothing=len(alone),
                           notMeasured=len(missed)))
    for name, rows in dict(overlaps=overlaps, contacts=contacts, gaps=gaps, roundFits=fits, holesOff=holes, touchNothing=alone, notMeasured=missed).items():
        out[name] = rows[:ROWS]
    out['summary'] = '%d overlap%s · %d contacts · %d gaps up to %g mm · %d round fits%s%s' % (
        len(clash), '' if len(clash) == 1 else 's', len(contacts), len(gaps), within, len(fits),
        ' · %d holes off line' % len(holes) if holes else '', ' · %d not measured' % len(missed) if missed else '')
    return out


if __name__ == '__main__':
    import os
    answer = os.fdopen(os.dup(1), 'w')
    os.dup2(2, 1)
    try:
        ask = json.load(sys.stdin)
        with projects.database() as db:
            json.dump(measure(db, sys.argv[1], ask.get('revision'), ask.get('withinMm', 1.), ask.get('parts')), answer, allow_nan=False)
        answer.close()
    except Exception as exc:
        print(str(exc) or type(exc).__name__, file=sys.stderr)
        sys.exit(1)
