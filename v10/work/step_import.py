"""An existing CAD project (a STEP file) becomes this project's components: every solid with its exact shape, name, colour and place.

A STEP file holds finished shapes, not the sketches and features they came from. Each solid is kept as one BREP file in the project's
folder (workspaces/<project>/imports/<sha256>.brep) and its component starts with one feature {type: import, model: '<project>/<sha256>'};
every later feature (holes, pockets, fillets, combines) works on it as on any other solid. A part placed several times in the file is one
master and its instances. What cannot become a valid solid is reported with why, never left out in silence.

The server and the agent call listing() and add(); this file run in the CAD Python (python3 step_import.py <project> <file>) reads the file
and prints its parts as JSON."""
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import cad_history as cad
import feature_schema as schema
import projects as P

MAX_BYTES = 256 * 1024 * 1024
MAX_PARTS = 400
READ_SECONDS = 900          # one large assembly: read, checked and meshed
HEAD = b'ISO-10303-21'
SUFFIXES = ('.step', '.stp')


def is_step(path):
    try:
        with Path(path).open('rb') as f:
            return HEAD in f.read(512).upper()
    except OSError:
        return False


def product_names(path, limit=40):
    """the part names in the file's own text (no CAD library: the brief agent's Python has none)"""
    names = []
    with Path(path).open('rb') as f:
        for name in re.findall(rb"\bPRODUCT\s*\(\s*'((?:[^']|'')*)'\s*,\s*'((?:[^']|'')*)'", f.read(MAX_BYTES)):
            text = (name[1] or name[0]).decode('utf-8', 'replace').replace("''", "'").strip()
            if text and text not in names:
                names.append(text[:80])
    return names[:limit], len(names)


def listing(db, pid):
    """the STEP files the owner sent to this project, newest first"""
    out = []
    for row in db.execute("SELECT id,content,size FROM entry WHERE project=? AND kind='file' ORDER BY created DESC,rowid DESC", (pid,)):
        if is_step(P.ROOT / 'media' / row['id']):
            out.append(dict(id=row['id'], name=row['content'], bytes=row['size']))
    return out


def imported(part):
    """the component starts from an imported solid"""
    features = part.get('features') or []
    return bool(features) and features[0].get('type') == 'import'


def untouched(part):
    """an imported component as it came: nothing was changed on it, and nobody said how it is made or bought"""
    return imported(part) and len(part['features'][:part.get('tip', 0)]) <= 1 and not part.get('manufacturing')


def slug(name, taken):
    base = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:60] or 'part'
    key, n = base, 1
    while key in taken:
        n += 1
        key = f'{base}-{n}'
    taken.add(key)
    return key


def read(pid, file):
    """the file's parts, read and checked by the CAD Python"""
    import kernel_log
    proc = subprocess.run([cad.cad_python(), str(Path(__file__).resolve()), pid, str(file)], env=kernel_log.child_env(project=pid),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=READ_SECONDS)
    if proc.returncode:
        raise ValueError('The STEP file could not be read. ' + (proc.stderr.decode(errors='replace').strip().split('\n') or [''])[-1][:300])
    return json.loads(proc.stdout)          # (the worker sends whatever the CAD kernel prints to stderr)


def add(db, pid, eid, actor, up='Z'):
    """Every solid of the STEP file as a component, saved as ONE revision -> what came in and what did not."""
    if pid == P.BOARD:
        raise ValueError('The example board keeps its own CAD: import into another project.')
    if up not in ('Y', 'Z'):
        raise ValueError('up is Z or Y: the axis that points up in the file.')
    row = db.execute("SELECT content,size FROM entry WHERE id=? AND project=? AND kind='file'", (str(eid), pid)).fetchone()
    file = P.ROOT / 'media' / str(eid)
    if row is None or not is_step(file):
        raise ValueError('Choose a STEP file (.step or .stp) the owner sent to this project: call this without an id to list them.')
    if row['size'] > MAX_BYTES:
        raise ValueError(f'This file is over {MAX_BYTES // 1024 ** 2} MB: export the parts that matter as a smaller STEP file.')
    head, doc = cad.rev(db, pid)
    parts = doc['parts']
    found = read(pid, file)
    if not found['parts']:
        raise ValueError('No solid could be imported from this file. ' + '; '.join(s['name'] + ': ' + s['why'] for s in found['skipped'][:6]))
    known = {f.get('model') for p in parts.values() for f in p.get('features') or []}
    if all(item['model'] in known for item in found['parts']):
        raise ValueError('This file is already in the project: change its components with edit or design_step.')
    if up == 'Y' and not parts:
        doc['upAxis'] = 'Y'
    import project_rules
    taken, masters, new, volumes = set(parts), {}, [], {}
    for item in found['parts']:
        key = slug(item['name'], taken)
        part = dict(id=key, name=P.clean(item['name'], 500, 'a component name'), policy='parametric', mates=[], moves=[], frame=cad.IDENTITY,
                    placement=dict(origin=item['origin'], rotation=item['rotation']))
        if item.get('color'):
            part['color'] = item['color']
        if item.get('group'):
            part['group'] = item['group']
        if item['model'] in masters:
            part['instanceOf'] = masters[item['model']]
            cad.sync_occurrence(part, parts[part['instanceOf']])
        else:
            masters[item['model']] = key
            part.update(features=[dict(id='imported', type='import', args={}, model=item['model'])], tip=1)
            part['role'] = project_rules.settle(part)
        cad.check_features(part)
        parts[key] = part
        new.append(key)
        volumes[key] = item['volumeMm3']
    geometry = cad.kernel(cad.resolve(parts, new), project=pid, revision=head, timeout=READ_SECONDS)
    changed = [k for k in new if abs(geometry[k]['volume'] - volumes[k]) > max(1e-3, volumes[k] * 1e-4)]
    if changed:
        raise ValueError('The saved shape differs from the file for ' + ', '.join(changed[:6]) + ': nothing was imported.')
    doc['working'] = True
    revision = cad.append(db, pid, head, doc, actor, 'Import ' + ' '.join(str(row['content']).split())[:120], new, geometry)
    return dict(revision=revision, file=row['content'], skipped=found['skipped'],
                components=[dict(id=k, name=parts[k]['name'], sizeMm=item['sizeMm'], volumeMm3=item['volumeMm3'],
                                 **({'instanceOf': parts[k]['instanceOf']} if 'instanceOf' in parts[k] else {}))
                            for k, item in zip(new, found['parts'])],
                summary='%d component%s imported' % (len(new), '' if len(new) == 1 else 's') +
                        (', %d not' % len(found['skipped']) if found['skipped'] else ''))


# ------------------------------------------------------------------------------------------------
# In the CAD Python: the STEP file's assembly tree

def euler(m):
    """placement.rotation (degrees about X, then Y, then Z) of a rotation matrix, as cad_history.resolve applies it"""
    y = math.asin(max(-1., min(1., -m[2][0])))
    if abs(m[2][0]) < 1 - 1e-12:
        x, z = math.atan2(m[2][1], m[2][2]), math.atan2(m[1][0], m[0][0])
    else:          # (straight up or down: X and Z turn about one axis)
        x, z = math.atan2(-m[1][2], m[1][1]), 0.
    return [round(math.degrees(v), 10) + 0. for v in (x, y, z)]


def read_file(pid, file):
    import cadquery as cq
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.ShapeFix import ShapeFix_Shape
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDF import TDF_Label, TDF_LabelSequence, TDF_Tool
    from OCP.TCollection import TCollection_AsciiString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool, XCAFDoc_ShapeTool
    import feature_cad

    Interface_Static.SetCVal_s('xstep.cascade.unit', 'MM')          # (any unit in the file becomes mm)
    document = TDocStd_Document(TCollection_ExtendedString('step'))
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    if reader.ReadFile(str(file)) != IFSelect_RetDone or not reader.Transfer(document):
        raise ValueError('The file is damaged or is not a STEP model.')
    shapes, colors = XCAFDoc_DocumentTool.ShapeTool_s(document.Main()), XCAFDoc_DocumentTool.ColorTool_s(document.Main())
    folder = P.ROOT / 'workspaces' / pid / 'imports'
    folder.mkdir(parents=True, exist_ok=True)
    parts, skipped, solids = [], [], {}

    def name_of(label):
        found = TDataStd_Name()
        text = found.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), found) else ''
        return ' '.join(text.split())[:200]

    def color_of(target):
        c = Quantity_Color()
        for kind in (XCAFDoc_ColorSurf, XCAFDoc_ColorGen):
            if (XCAFDoc_ColorTool_get(target, kind, c)):
                r, g, b = c.Values(Quantity_TOC_sRGB)
                return [round(v, 3) for v in (r, g, b)]
        return None

    def XCAFDoc_ColorTool_get(target, kind, c):
        return colors.GetColor_s(target, kind, c) if isinstance(target, TDF_Label) else colors.GetColor(target, kind, c)

    def entry_of(label):
        text = TCollection_AsciiString()
        TDF_Tool.Entry_s(label, text)
        return text.ToCString()

    def keep(solid, bake):
        """one solid in its own coordinates -> its file and measures; bake: a mirroring or scaling placement, made part of the shape"""
        shape = solid.wrapped.Located(TopLoc_Location())
        if bake is not None:
            shape = BRepBuilderAPI_Transform(shape, bake, True).Shape()
        body = cq.Shape.cast(shape)
        if not body.isValid():
            fixer = ShapeFix_Shape(shape)
            fixer.Perform()
            repaired = cq.Shape.cast(fixer.Shape()).Solids()
            if len(repaired) != 1 or not repaired[0].isValid():
                raise ValueError('its surfaces are broken (not a valid solid)')
            body = repaired[0]
        if body.Volume() < 0:
            body = cq.Shape.cast(body.wrapped.Reversed())
        volume, box = body.Volume(), body.BoundingBox()
        if not math.isfinite(volume) or volume <= 1e-6:
            raise ValueError('it has no volume')
        if max(abs(v) for v in (box.xmin, box.xmax, box.ymin, box.ymax, box.zmin, box.zmax)) > 100000:
            raise ValueError('it lies more than 100 m from the origin')
        with tempfile.NamedTemporaryFile(dir=folder, suffix='.part', delete=False) as out:
            stage = Path(out.name)
        try:
            body.exportBrep(str(stage))
            digest = hashlib.sha256(stage.read_bytes()).hexdigest()
            stage.replace(folder / (digest + '.brep'))
        finally:
            stage.unlink(missing_ok=True)
        model = pid + '/' + digest
        placed = feature_cad.placed_solid(feature_cad.imported_solid(model), cad.IDENTITY)          # (as every later rebuild makes it)
        return dict(model=model, volumeMm3=round(placed.Volume(), 5), sizeMm=[round(v, 3) for v in (box.xlen, box.ylen, box.zlen)])

    def leaf(label, location, name, group, color):
        shape = XCAFDoc_ShapeTool.GetShape_s(label)
        found = [] if shape is None or shape.IsNull() else cq.Shape.cast(shape).Solids()
        if not found:
            skipped.append(dict(name=name, why='it has surfaces or curves only, no solid'))
            return
        for i, solid in enumerate(found):
            title = name if len(found) == 1 else f'{name} {i + 1}'
            if len(parts) >= MAX_PARTS:
                raise ValueError(f'The file has more than {MAX_PARTS} parts: export the assembly you want to change as a smaller STEP file.')
            place = location.Multiplied(solid.wrapped.Location()).Transformation()
            m = [[place.Value(r, c) for c in range(1, 5)] for r in range(1, 4)]
            rigid = abs(place.ScaleFactor() - 1) < 1e-9 and not place.IsNegative()
            key = (entry_of(label), i, None if rigid else tuple(round(v, 9) for r in m for v in r))
            if key not in solids:
                try:
                    solids[key] = keep(solid, None if rigid else place)
                except Exception as exc:
                    solids[key] = str(exc)[:200] or type(exc).__name__
            made = solids[key]
            if isinstance(made, str):
                skipped.append(dict(name=title, why=made))
                continue
            shade = color or color_of(solid.wrapped) or color_of(label)
            parts.append(dict(made, name=title, group=group, color=shade,
                              origin=[round(r[3], 9) + 0. for r in m] if rigid else [0., 0., 0.], rotation=euler(m) if rigid else [0., 0., 0.]))

    def walk(label, location, group, depth, inherited=None):
        name, color, target = name_of(label), color_of(label) or inherited, label
        if XCAFDoc_ShapeTool.IsReference_s(label):
            target = TDF_Label()
            XCAFDoc_ShapeTool.GetReferredShape_s(label, target)
            location = location.Multiplied(XCAFDoc_ShapeTool.GetLocation_s(label))
            name = name_of(target) or name          # (the product's name: an occurrence is often only numbered)
        if XCAFDoc_ShapeTool.IsAssembly_s(target):
            inside = TDF_LabelSequence()
            XCAFDoc_ShapeTool.GetComponents_s(target, inside, False)
            for i in range(1, inside.Length() + 1):
                walk(inside.Value(i), location, (name or group) if depth else group, depth + 1, color)
        else:
            leaf(target, location, name or 'Part', group, color)

    roots = TDF_LabelSequence()
    shapes.GetFreeShapes(roots)
    for i in range(1, roots.Length() + 1):
        walk(roots.Value(i), TopLoc_Location(), '', 0)
    return dict(parts=parts, skipped=skipped)


if __name__ == '__main__':
    import os
    answer = os.fdopen(os.dup(1), 'w')
    os.dup2(2, 1)          # (the CAD kernel's own messages never mix with the answer)
    try:
        json.dump(read_file(sys.argv[1], sys.argv[2]), answer, allow_nan=False)
        answer.close()
    except Exception as exc:
        print(str(exc) or type(exc).__name__, file=sys.stderr)
        sys.exit(1)
