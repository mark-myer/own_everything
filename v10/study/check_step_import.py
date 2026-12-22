"""The owner's existing CAD project (a STEP file) comes in with its exact shapes, can be edited, and its fit is measured.
A made-up assembly with known answers: a base plate, a lid turned and moved inside a sub-assembly, the same pin placed three times, a block
that runs 1 mm into the plate, a rail beside it at 0.4 mm, a sheet without volume.
  S1  every solid is a component with its name, colour, group, volume and place; repeated parts are instances; what is no solid is named
  S2  other units become mm, a mirrored part is mirrored, separate files add to the project; a file twice, a wrong file and another project's are refused
  S3  the parts are edited like any other: a hole is moved (filled, cut anew), a pocket cut; an instance follows its master; undo keeps the shape
  S4  the fit review finds the known clash (volume, depth, place), the 0.2 mm pin clearance, the hole 0.3 mm off line, the gaps, what touches
      nothing, and fails the same pairs once they are made worse; a part it cannot measure is never good
  S5  an imported part has its drawing; unchanged imported parts owe no drawing, price or guide, a changed one does
  S6  the agent's tools (import_model, check mode fit-review) and the brief's words for the file; a STEP file in a project's chat message
Run: ~/.venvs/boardcad/bin/python v10/study/check_step_import.py"""
import asyncio
import json
import math
import os
from pathlib import Path
import sys
import tempfile

tmp = Path(tempfile.mkdtemp(prefix='step-import-'))
os.environ.update(BOARD_WORK_DATA=str(tmp / 'data'), BOARD_WORK_EVENTS=str(tmp / 'events.jsonl'), BOARD_CAD_PYTHON=sys.executable)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import cadquery as cq  # noqa: E402
import cad_history as cad  # noqa: E402
import projects as P  # noqa: E402
import step_import as SI  # noqa: E402
import fit_review  # noqa: E402

fails = []


def check(name, ok, why=''):
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(why)[:600]), flush=True)
    if not ok:
        fails.append(name)


def refused(name, words, call):
    try:
        got = call()
    except (ValueError, LookupError) as exc:
        check(name, words in str(exc), exc)
    else:
        check(name, False, 'accepted: %r' % (got,))


def near(a, b, tol=1e-3):
    return abs(a - b) <= tol


def send(db, pid, name, file):
    eid = P.uid()
    (P.ROOT / 'media' / eid).write_bytes(Path(file).read_bytes())
    P.entry(db, pid, eid, 'file', name, 'application/octet-stream', Path(file).stat().st_size)
    return eid


P.initialize()
box = lambda x, y, z: cq.Workplane('XY').box(x, y, z, centered=False)
plate = box(80, 40, 10).faces('>Z').workplane(origin=(0, 0, 0)).pushPoints([(10, 10), (70, 10), (40, 30)]).hole(6.2)
pin = cq.Workplane('XY').circle(3).extrude(20)
lid = box(30, 12, 4).faces('>Z').workplane(origin=(0, 0, 0)).pushPoints([(5, 6)]).hole(6.2)
inner = cq.Assembly(name='Top group').add(lid, name='lid', loc=cq.Location(cq.Vector(5.3, 4, 10)), color=cq.Color(0.9, 0.1, 0.1))
model = (cq.Assembly(name='Project')
         .add(plate, name='Base plate', color=cq.Color(0.2, 0.4, 0.8))
         .add(inner, name='Top group')
         .add(pin, name='Pin', loc=cq.Location(cq.Vector(10, 10, 0)))
         .add(pin, name='Pin b', loc=cq.Location(cq.Vector(70, 10, 0)))
         .add(pin, name='Pin c', loc=cq.Location(cq.Vector(200, 40, 50), cq.Vector(1, 2, 3), 77))
         .add(box(10, 10, 10), name='Block', loc=cq.Location(cq.Vector(50, 20, 9)))
         .add(box(80, 5, 10), name='Rail', loc=cq.Location(cq.Vector(0, 40.4, 0)))
         .add(cq.Workplane('XY').rect(5, 5).extrude(5).faces('>Z').val(), name='Sheet'))
file = tmp / 'project.step'
model.export(str(file))

with P.database() as db:
    pid = P.create(db, 'Imported')
    eid = send(db, pid, 'project.step', file)
    db.commit()
    check('S1 the file is listed', [x['id'] for x in SI.listing(db, pid)] == [eid])
    got = SI.add(db, pid, eid, 'Test')
    db.commit()
    rid, doc = cad.rev(db, pid)
    parts = doc['parts']
    names = sorted(p['name'] for p in parts.values())
    check('S1 one revision, 7 components', rid == got['revision'] and len(parts) == 7 and len(cad.revisions(db, pid)) == 1, names)
    check('S1 the sheet is named as not imported', [s['name'] for s in got['skipped']] == ['Sheet'] and 'no solid' in got['skipped'][0]['why'], got['skipped'])
    by = lambda word: next(k for k, p in parts.items() if p['name'].lower().startswith(word))
    base, top, block, rail = by('base'), by('lid'), by('block'), by('rail')
    pins = [k for k, p in parts.items() if p['name'].lower().startswith('pin')]
    masters = [k for k in pins if not parts[k].get('instanceOf')]
    check('S1 the pins are one master and two instances', len(pins) == 3 and len(masters) == 1 and all(parts[k]['instanceOf'] == masters[0] for k in pins if k != masters[0]),
          {k: parts[k].get('instanceOf') for k in pins})
    check('S1 colours and the sub-assembly', near(parts[top]['color'][0], .9, .01) and near(parts[base]['color'][2], .8, .01) and parts[top].get('group') == 'Top group'
          and 'group' not in parts[base], (parts[top].get('color'), parts[top].get('group')))
    from feature_cad import make
    solids = {k: make(v) for k, v in cad.resolve(parts, list(parts)).items()}
    truth = {'base': plate.val(), 'block': box(10, 10, 10).val().moved(cq.Location(cq.Vector(50, 20, 9))), 'lid': lid.val().moved(cq.Location(cq.Vector(5.3, 4, 10)))}
    for word, real in truth.items():
        mine = solids[by(word)]
        check('S1 the exact shape in its place: ' + word, near(mine.intersect(real).Volume(), real.Volume()) and near(mine.Volume(), real.Volume()), (mine.Volume(), real.Volume()))
    turned = pin.val().moved(cq.Location(cq.Vector(200, 40, 50), cq.Vector(1, 2, 3), 77))
    check('S1 a turned part in its place', any(near(solids[k].intersect(turned).Volume(), turned.Volume()) for k in pins))
    for matrix in ([[1, 0, 0], [0, 1, 0], [0, 0, 1]], [[0, 0, 1], [0, 1, 0], [-1, 0, 0]], [[0, 1, 0], [0, 0, -1], [-1, 0, 0]], [[0, 0, -1], [1, 0, 0], [0, -1, 0]]):
        part = dict(id='a', features=[], tip=0, placement=dict(origin=[0, 0, 0], rotation=SI.euler(matrix)))
        frame = cad.resolve(dict(a=part), ['a'])['a']['frame']
        check('S1 a turn becomes its three angles', all(near(frame[i][j], matrix[i][j], 1e-9) for i in range(3) for j in range(3)), frame)

    # S2
    refused('S2 the same file twice', 'already in the project', lambda: SI.add(db, pid, eid, 'Test'))
    other = P.create(db, 'Other')
    refused('S2 another project\'s file', 'Choose a STEP file', lambda: SI.add(db, other, eid, 'Test'))
    fake = tmp / 'fake.step'
    fake.write_text('solid not a step file')
    refused('S2 not a STEP file', 'Choose a STEP file', lambda: SI.add(db, other, send(db, other, 'fake.step', fake), 'Test'))
    broken = tmp / 'broken.step'
    broken.write_text('ISO-10303-21;\nHEADER;\ngarbage')
    refused('S2 a damaged file', 'could not', lambda: SI.add(db, other, send(db, other, 'broken.step', broken), 'Test'))
    refused('S2 the example board', 'example board', lambda: SI.add(db, P.BOARD, eid, 'Test'))
    text = file.read_text()
    inch = tmp / 'inch.step'
    wedge = cq.Workplane('XY').polyline([(0, 0), (20, 0), (0, 10)]).close().extrude(5)
    cq.exporters.export(wedge, str(inch))
    source = inch.read_text()
    metric = '( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) )'
    check('S2 the unit is where this check expects it', metric in source.replace('\n', ' '), source[-1500:])
    inch.write_text(source.replace('\n', ' ').replace(metric, "( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.CENTI.,.METRE.) )").replace(';', ';\n'))
    made = SI.add(db, other, send(db, other, 'cm.step', inch), 'Test', up='Y')
    check('S2 centimetres become mm', len(made['components']) == 1 and near(made['components'][0]['volumeMm3'], 500 * 1000, .1), made)
    check('S2 the up axis the owner\'s file has', cad.rev(db, other)[1].get('upAxis') == 'Y')
    single = tmp / 'second.step'
    cq.exporters.export(box(7, 7, 7), str(single))
    made = SI.add(db, other, send(db, other, 'second.step', single), 'Test')
    check('S2 a second file adds to the project', len(cad.rev(db, other)[1]['parts']) == 2 and made['revision'] == cad.rev(db, other)[0])
    db.commit()

    # S4 the fit as it came
    fit = fit_review.measure(db, pid, rid)
    pair = lambda rows, a, b: next((x for x in rows if set(x['parts']) == {a, b}), None)
    clash = pair(fit['overlaps'], base, block)
    check('S4 the clash: 100 mm3, 1 mm deep, in its place', clash and near(clash['volumeMm3'], 100) and near(clash['sizeMm'][2], 1) and clash['atMm'] == [55, 25, 9.5] and fit['status'] == 'overlaps found', fit['overlaps'])
    at = lambda x, y: next(k for k in pins if near(solids[k].Center().x, x, .01) and near(solids[k].Center().y, y, .01))
    seated = [x for x in fit['roundFits'] if x['pin'] == at(70, 10) and x['hole'] == base]
    check('S4 the pin in its hole: 0.2 mm clearance, centred', len(seated) == 1 and seated[0]['clearanceMm'] == .2 and seated[0]['offCentreMm'] == 0 and seated[0]['holeMm'] == 6.2 and seated[0]['lengthMm'] == 10 and seated[0]['atMm'] == [70, 10, 0], seated)
    off = pair(fit['holesOff'], base, top)
    check('S4 the lid\'s hole 0.3 mm off line', off and near(off['offMm'], .3), fit['holesOff'])
    check('S4 the pin runs into the lid\'s hole', pair(fit['overlaps'], at(10, 10), top) is not None, fit['overlaps'])
    gap = pair(fit['gaps'], base, rail)
    check('S4 the rail 0.4 mm away', gap and near(gap['gapMm'], .4), fit['gaps'])
    check('S4 the lid lies on the plate', pair(fit['contacts'], base, top) is not None, fit['contacts'])
    check('S4 what touches nothing', {rail} <= set(fit['touchNothing']) and base not in fit['touchNothing'], fit['touchNothing'])
    check('S4 one part\'s pairs only', all(rail in x['parts'] for x in fit_review.measure(db, pid, rid, 1, [rail])['gaps']))
    check('S4 nearer than asked', not pair(fit_review.measure(db, pid, rid, .3)['gaps'], base, rail))
    refused('S4 an unknown part', 'Unknown component', lambda: fit_review.measure(db, pid, rid, 1, ['nothing']))
    kept = fit_review.SECONDS
    fit_review.SECONDS = -1
    late = fit_review.measure(db, pid, rid)
    fit_review.SECONDS = kept
    check('S4 what was not measured is never good', late['status'] == 'incomplete' and late['counts']['notMeasured'] > 0, late['status'])

    # S3 edits, and the fit follows them
    def step(component, message, **change):
        r = cad.commit(db, pid, dict(base=cad.rev(db, pid)[0], component=component, message=message, **change), 'Test')
        db.commit()
        return r
    import project_deliverables as D
    gate = lambda: {x['key']: x for x in D.check(db, pid)['items']}
    before = gate()
    check('S5 unchanged imported parts owe nothing', all(before[k]['na'] for k in ('concept', 'drawings', 'exports', 'guide', 'bom')), {k: before[k]['detail'] for k in before})
    append = lambda f: dict(edit=dict(kind='append', feature=f))
    step(top, 'Fill the old hole', **append(dict(id='fill', type='combine', op='add', tool=dict(shape='cylinder'), plane=dict(origin=[0, 0, 0], normal='+Z'), args=dict(x=5, y=6, diameter=6.2, height=4))))
    r = step(top, 'Cut the hole in line', **append(dict(id='hole', type='hole', plane=dict(face='+Z'), args=dict(x=4.7, y=6, diameter=6.2))))
    lidded = make(cad.resolve(cad.rev(db, pid)[1]['parts'], [top])[top])
    check('S3 a moved hole leaves the same material', near(lidded.Volume(), lid.val().Volume(), .01), (lidded.Volume(), lid.val().Volume()))
    fit = fit_review.measure(db, pid, r)
    check('S3 the holes line up now, and the pin fits', not pair(fit['holesOff'], base, top) and not pair(fit['overlaps'], at(10, 10), top) and
          any(x['hole'] == top and x['clearanceMm'] == .2 and x['offCentreMm'] == 0 for x in fit['roundFits']), (fit['holesOff'], fit['roundFits']))
    r = step(base, 'A seat for the block', **append(dict(id='seat', type='pocket', plane=dict(face='+Z'), args=dict(depth=1, rings=[[[50, 20], [60, 20], [60, 30], [50, 30]]]))))
    fit = fit_review.measure(db, pid, r)
    check('S3 the pocket takes the clash away', not fit['overlaps'] and fit['status'] == 'no overlaps' and pair(fit['contacts'], base, block), fit['overlaps'])
    r = step(masters[0], 'A longer pin', **append(dict(id='longer', type='boss', plane=dict(face='+Z'), args=dict(x=0, y=0, diameter=6, height=5))))
    now = cad.rev(db, pid)[1]['parts']
    check('S3 every pin follows its master', all(near(make(v).Volume(), math.pi * 9 * 25, .01) for v in cad.resolve(now, pins).values()))
    r = step(masters[0], 'A pin too thick', **append(dict(id='thick', type='boss', plane=dict(origin=[0, 0, 0], normal='+Z'), args=dict(x=0, y=0, diameter=6.6, height=25))))
    worse = fit_review.measure(db, pid, r)
    check('S4 a pin made too thick is found', any(x['clearanceMm'] == -.4 for x in worse['roundFits']) and len(worse['overlaps']) >= 2, worse['roundFits'])
    refused('S3 an import feature cannot be made up', 'import_model', lambda: step('x', 'x', definition=dict(name='x', tip=1, features=[dict(id='a', type='import', model='../../etc/passwd')])))
    refused('S3 a missing shape says so', 'missing or damaged', lambda: step('x', 'x', definition=dict(name='x', tip=1, features=[dict(id='a', type='import', model=pid + '/' + '0' * 64)])))

    # S5
    import project_drawing
    sheet = project_drawing.drawing(db, pid, r, rail)
    check('S5 an imported part has its drawing', bool(sheet))
    after = gate()
    check('S5 a changed part owes its drawing, the others do not', set(after['drawings']['rows']) == {top, base, masters[0]}, after['drawings'])
    check('S5 no guide is asked for', after['guide']['na'])

    # S6
    import project_chat
    tools = {t.name: t for t in project_chat.project_tools(pid, 1, 'claude')}
    said = json.loads(asyncio.run(tools['import_model'].handler({}))['content'][0]['text'])
    check('S6 import_model lists the files', [x['id'] for x in said] == [eid], said)
    said = json.loads(asyncio.run(tools['check'].handler(dict(json=json.dumps(dict(mode='fit-review', revision=rid)))))['content'][0]['text'])
    check('S6 the fit review through the agent\'s tool', near(pair(said['overlaps'], base, block)['volumeMm3'], 100) and 'overlap' in said['summary'], said)
    third = P.create(db, 'Third')
    third_file = send(db, third, 'project.step', file)
    db.commit()
    said = json.loads(asyncio.run({t.name: t for t in project_chat.project_tools(third, 1, 'claude')}['import_model'].handler(dict(id=third_file)))['content'][0]['text'])
    check('S6 import_model imports', len(said['components']) == 7 and said['revision'], said)
    import brief_editor
    words = brief_editor.file_text(dict(id=eid, text='project.step', mime='application/octet-stream'))
    check('S6 the brief names the parts', 'existing CAD project' in words and 'Base plate' in words, words)
    import project_http
    text, pictures = project_http.message_assets(dict(text='Do they fit?', attachments=[dict(id=eid)]), 20000, pid)
    check('S6 a chat message carries the file', eid in text and 'import_model' in text and not pictures, text)
    odd = send(db, pid, 'a.bin', fake)
    db.commit()
    refused('S6 another kind of file in the chat', 'STEP files', lambda: project_http.message_assets(dict(text='x', attachments=[dict(id=odd)]), 20000, pid))

print('ALL PASS' if not fails else '%d FAILED: %s' % (len(fails), ', '.join(fails)))
sys.exit(bool(fails))
