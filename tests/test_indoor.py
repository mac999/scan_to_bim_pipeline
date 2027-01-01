import os, glob, json
import pytest
import numpy as np
from conftest import run_module, requires_open3d, requires_ifc
from fixtures import plane_points, write_pcd

pytestmark = requires_open3d

INDOOR_ARGS = ['--wall_min_angle', 30.0, '--wall_max_angle', 150.0,
               '--wall_height', 3.0, '--floor_max_height', 0.5]

def write_segments(folder):
    # the segment naming used by pcd_to_seg: <tag>_@<index>.pcd
    os.makedirs(folder)
    write_pcd(folder / 'seg_to_geo_@0.pcd', plane_points([0, 0, 0], [5, 0, 0], [0, 4, 0]))           # floor
    write_pcd(folder / 'seg_to_geo_@1.pcd', plane_points([0, 0, 0], [5, 0, 0], [0, 0, 3], seed=1))   # wall
    write_pcd(folder / 'seg_to_geo_@2.pcd', plane_points([0, 0, 3], [5, 0, 0], [0, 4, 0], seed=2))   # ceiling

def test_geo_to_bim_indoor_labels_segments(tmp_path):
    write_segments(tmp_path / 'seg_to_geo')
    os.makedirs(tmp_path / 'geo_to_bim_indoor')
    ret = run_module('geo_to_bim_indoor/geo_to_bim_indoor.py',
                     '--input', str(tmp_path / 'seg_to_geo' / 'seg_to_geo'),
                     '--output', tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor',
                     *INDOOR_ARGS, cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr

    out = str(tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor')
    for index, label in [(0, 'floor'), (1, 'wall'), (2, 'ceiling')]:
        prefix = f'{out}_@{index}_{label}'
        assert os.path.isfile(prefix + '.json'), sorted(os.listdir(tmp_path / 'geo_to_bim_indoor'))
        assert os.path.isfile(prefix + '_plane_3d.ply')

def test_geo_to_bim_indoor_saves_hull_of_3d_segment(tmp_path):
    # a 3D point set gives a mesh hull. its outline used to be saved empty
    write_segments(tmp_path / 'seg_to_geo')
    os.makedirs(tmp_path / 'geo_to_bim_indoor')
    ret = run_module('geo_to_bim_indoor/geo_to_bim_indoor.py',
                     '--input', str(tmp_path / 'seg_to_geo' / 'seg_to_geo'),
                     '--output', tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor',
                     *INDOOR_ARGS, cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    fnames = glob.glob(str(tmp_path / 'geo_to_bim_indoor' / '*_wall.json'))
    assert len(fnames) == 1
    for fname in fnames:
        with open(fname) as f:
            coords = json.load(f)['coordinates'][0][0]
        assert len(coords) >= 4

def test_pcd_to_clean_removes_isolated_points(tmp_path):
    import open3d as o3d
    pts = np.vstack([plane_points([0, 0, 0], [2, 0, 0], [0, 2, 0], nu=60, nv=60), [[10.0, 10.0, 10.0]]])
    write_pcd(tmp_path / 'seg_@0.pcd', pts)
    ret = run_module('pcd_to_clean/pcd_to_clean.py', '--input', tmp_path / 'seg', '--output', tmp_path / 'clean',
                     '--nb_radius_points', 5, '--nb_radius', 0.2, cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    cleaned = np.asarray(o3d.io.read_point_cloud(str(tmp_path / 'clean_@0.pcd')).points)
    assert cleaned.max() < 5.0

def test_pcd_to_clean_filters_can_be_disabled(tmp_path):
    import open3d as o3d
    pts = np.vstack([plane_points([0, 0, 0], [2, 0, 0], [0, 2, 0]), [[10.0, 10.0, 10.0]]])
    write_pcd(tmp_path / 'seg_@0.pcd', pts)
    ret = run_module('pcd_to_clean/pcd_to_clean.py', '--input', tmp_path / 'seg', '--output', tmp_path / 'clean',
                     '--stat_neighbors', 0, '--nb_radius_points', 0, cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    cleaned = np.asarray(o3d.io.read_point_cloud(str(tmp_path / 'clean_@0.pcd')).points)
    assert len(cleaned) == len(pts)

@requires_ifc
def test_geo_to_bim_indoor_writes_ifc_elements(tmp_path):
    import ifcopenshell
    write_segments(tmp_path / 'seg_to_geo')
    os.makedirs(tmp_path / 'geo_to_bim_indoor')
    ret = run_module('geo_to_bim_indoor/geo_to_bim_indoor.py',
                     '--input', str(tmp_path / 'seg_to_geo' / 'seg_to_geo'),
                     '--output', tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor',
                     *INDOOR_ARGS, '--storey_name', 'level 1', cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr

    ifc = ifcopenshell.open(str(tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor.ifc'))
    assert len(ifc.by_type('IfcWall')) == 1
    assert [s.PredefinedType for s in ifc.by_type('IfcSlab')] == ['FLOOR']
    assert [c.PredefinedType for c in ifc.by_type('IfcCovering')] == ['CEILING']
    assert ifc.by_type('IfcBuildingStorey')[0].Name == 'level 1'
    for e in ifc.by_type('IfcWall') + ifc.by_type('IfcSlab') + ifc.by_type('IfcCovering'):
        assert e.Representation is not None
        assert e.ContainedInStructure

def write_room_with_table(folder):
    os.makedirs(folder)
    write_pcd(folder / 'seg_to_geo_@0.pcd', plane_points([0, 0, 0], [5, 0, 0], [0, 4, 0]))                     # floor
    write_pcd(folder / 'seg_to_geo_@1.pcd', plane_points([0, 0, 0], [5, 0, 0], [0, 0, 3], seed=1))             # wall
    write_pcd(folder / 'seg_to_geo_@2.pcd', plane_points([0, 0, 3], [5, 0, 0], [0, 4, 0], seed=2))             # ceiling
    write_pcd(folder / 'seg_to_geo_@3.pcd', plane_points([1, 1, 0.75], [1.5, 0, 0], [0, 0.8, 0], seed=3))      # table

def run_indoor(tmp_path, *extra):
    os.makedirs(tmp_path / 'geo_to_bim_indoor', exist_ok=True)
    ret = run_module('geo_to_bim_indoor/geo_to_bim_indoor.py',
                     '--input', str(tmp_path / 'seg_to_geo' / 'seg_to_geo'),
                     '--output', tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor',
                     *INDOOR_ARGS, *extra, cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    with open(tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor_log.json') as f:
        log = json.load(f)
    return {r['file']: r['label'] for r in log['segment_list']}, log

def test_absolute_rule_takes_a_table_for_a_ceiling(tmp_path):
    write_room_with_table(tmp_path / 'seg_to_geo')
    labels, log = run_indoor(tmp_path)
    assert labels['seg_to_geo_@3.pcd'] == 'ceiling'
    assert log['labels'] == {'ceiling': 2, 'floor': 1, 'wall': 1}

def test_relative_rule_keeps_tables_out_of_slabs(tmp_path):
    write_room_with_table(tmp_path / 'seg_to_geo')
    labels, log = run_indoor(tmp_path, '--horizontal_rule', 'relative')
    assert labels == {'seg_to_geo_@0.pcd': 'floor', 'seg_to_geo_@1.pcd': 'wall',
                      'seg_to_geo_@2.pcd': 'ceiling', 'seg_to_geo_@3.pcd': 'other'}
    assert log['ifc_elements'] == 3
    assert log['room_range'][0] == pytest.approx(0.0, abs=0.05)
    assert log['room_range'][1] == pytest.approx(3.0, abs=0.05)

def write_labeled_cloud(path, names, points_by_class):
    import laspy
    pts = np.vstack([p for p, c in points_by_class])
    cls = np.concatenate([np.full(len(p), c) for p, c in points_by_class])
    las = laspy.create(point_format=3, file_version='1.2')
    las.header.offsets = pts.min(axis=0)
    las.header.scales = [0.001] * 3
    las.x, las.y, las.z = pts[:, 0], pts[:, 1], pts[:, 2]
    las.classification = cls.astype(np.uint8)
    las.write(str(path))
    with open(str(path)[:-4] + '_log.json', 'w') as f:
        json.dump({'class_names': names}, f)

def test_point_labels_replace_the_rule(tmp_path):
    write_room_with_table(tmp_path / 'seg_to_geo')
    names = ['ceiling', 'floor', 'wall', 'table']
    write_labeled_cloud(tmp_path / 'labels.las', names, [
        (plane_points([0, 0, 0], [5, 0, 0], [0, 4, 0]), 1),
        (plane_points([0, 0, 0], [5, 0, 0], [0, 0, 3], seed=1), 2),
        (plane_points([0, 0, 3], [5, 0, 0], [0, 4, 0], seed=2), 0),
        (plane_points([1, 1, 0.75], [1.5, 0, 0], [0, 0.8, 0], seed=3), 3)])
    labels, log = run_indoor(tmp_path, '--label_cloud', tmp_path / 'labels.las')
    assert labels['seg_to_geo_@3.pcd'] == 'other'   # table maps to other in label_map.json
    assert labels['seg_to_geo_@0.pcd'] == 'floor'
    table = next(r for r in log['segment_list'] if r['file'] == 'seg_to_geo_@3.pcd')
    assert (table['rule_label'], table['ml_label']) == ('ceiling', 'other')
    assert table['ml_share'] > 0.9

def test_point_labels_that_contradict_the_plane_are_ignored(tmp_path):
    write_room_with_table(tmp_path / 'seg_to_geo')
    # the wall points are labeled floor, which a vertical plane cannot be
    write_labeled_cloud(tmp_path / 'labels.las', ['ceiling', 'floor'], [
        (plane_points([0, 0, 0], [5, 0, 0], [0, 0, 3], seed=1), 1)])
    labels, log = run_indoor(tmp_path, '--label_cloud', tmp_path / 'labels.las')
    assert labels['seg_to_geo_@1.pcd'] == 'wall'

def test_wall_projected_exactly_on_its_plane_does_not_stop_the_stage(tmp_path):
    # pcd_to_seg projects the points on the plane. a vertical wall then lies on one line seen from above,
    # and the convex hull of alphashape is a line string, not a polygon
    os.makedirs(tmp_path / 'seg_to_geo')
    write_pcd(tmp_path / 'seg_to_geo' / 'seg_to_geo_@0.pcd', plane_points([0, 0, 0], [5, 0, 0], [0, 4, 0]))
    write_pcd(tmp_path / 'seg_to_geo' / 'seg_to_geo_@1.pcd', plane_points([0, 0, 0], [5, 0, 0], [0, 0, 3], noise=0.0))
    os.makedirs(tmp_path / 'geo_to_bim_indoor')
    ret = run_module('geo_to_bim_indoor/geo_to_bim_indoor.py',
                     '--input', str(tmp_path / 'seg_to_geo' / 'seg_to_geo'),
                     '--output', tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor',
                     *INDOOR_ARGS, cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    assert os.path.isfile(tmp_path / 'geo_to_bim_indoor' / 'geo_to_bim_indoor_@1_wall.json')

def test_pcd_to_clean_reads_point_clouds_only(tmp_path):
    write_pcd(tmp_path / 'seg_@0.pcd', plane_points([0, 0, 0], [2, 0, 0], [0, 2, 0]))
    (tmp_path / 'seg_log.json').write_text('{"stage": "pcd_to_seg"}')
    ret = run_module('pcd_to_clean/pcd_to_clean.py', '--input', tmp_path / 'seg', '--output', tmp_path / 'clean',
                     '--nb_radius_points', 0, cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    assert sorted(os.listdir(tmp_path)) == ['clean_@0.pcd', 'seg_@0.pcd', 'seg_log.json']
