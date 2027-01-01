import os, glob, json, subprocess
import numpy as np
from conftest import ROOT, requires_build, requires_open3d
from fixtures import plane_points, write_pcd

pytestmark = [requires_build, requires_open3d]

def run_bin(name, *args):
    cmd = [os.path.join(ROOT, 'bin', name)] + [str(a) for a in args]
    return subprocess.run(cmd, capture_output=True, text=True)

def write_room(path):
    pts = np.vstack([
        plane_points([0, 0, 0], [5, 0, 0], [0, 4, 0], nu=60, nv=50),           # floor
        plane_points([0, 0, 0], [5, 0, 0], [0, 0, 3], nu=60, nv=40, seed=1),   # wall y=0
        plane_points([0, 0, 0], [0, 4, 0], [0, 0, 3], nu=50, nv=40, seed=2),   # wall x=0
    ])
    return write_pcd(path, pts)

def test_pcd_to_seg_finds_each_plane(tmp_path):
    write_room(tmp_path / 'room.pcd')
    ret = run_bin('pcd_to_seg', '--input', tmp_path / 'room.pcd', '--output', tmp_path / 'pcd_to_seg',
                  '--iteration', 1000, '--threshold', 0.05, '--projection', 'true', '--min_points_ratio', 0.05)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    assert len(glob.glob(str(tmp_path / 'pcd_to_seg_@*.pcd'))) == 3

def write_split_wall(path):
    # one plane with a 1 m gap, like the wall on both sides of an open door
    pts = np.vstack([plane_points([0, 0, 0], [2, 0, 0], [0, 0, 3], nu=40, nv=60),
                     plane_points([3, 0, 0], [2, 0, 0], [0, 0, 3], nu=40, nv=60, seed=1)])
    return write_pcd(path, pts)

def test_pcd_to_seg_splits_a_plane_into_parts(tmp_path):
    write_split_wall(tmp_path / 'wall.pcd')
    common = ['--input', tmp_path / 'wall.pcd', '--iteration', 500, '--threshold', 0.05, '--min_points_ratio', 0.05]
    ret = run_bin('pcd_to_seg', *common, '--output', tmp_path / 'whole')
    assert ret.returncode == 0, ret.stdout + ret.stderr
    assert len(glob.glob(str(tmp_path / 'whole_@*.pcd'))) == 1
    ret = run_bin('pcd_to_seg', *common, '--output', tmp_path / 'split', '--cluster_tolerance', 0.3, '--cluster_min_points', 20)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    assert len(glob.glob(str(tmp_path / 'split_@*.pcd'))) == 2
    with open(tmp_path / 'split_log.json') as f:
        log = json.load(f)
    assert (log['planes'], log['segments']) == (1, 2)
    assert [s['plane'] for s in log['segment_list']] == [0, 0]
    assert sum(s['points'] for s in log['segment_list']) + log['dropped_points'] == 4800

def test_pcd_to_seg_reports_unknown_option(tmp_path):
    write_room(tmp_path / 'room.pcd')
    ret = run_bin('pcd_to_seg', '--input', tmp_path / 'room.pcd', '--output', tmp_path / 'pcd_to_seg',
                  '--remove_overlap_distance', 0.1)
    assert 'unknown option ignored: --remove_overlap_distance' in ret.stdout

def test_pcd_to_seg_requires_input(tmp_path):
    ret = run_bin('pcd_to_seg', '--output', tmp_path / 'pcd_to_seg')
    assert ret.returncode != 0

def test_seg_to_geo_writes_hull_per_segment(tmp_path):
    write_room(tmp_path / 'room.pcd')
    run_bin('pcd_to_seg', '--input', tmp_path / 'room.pcd', '--output', tmp_path / 'pcd_to_seg',
            '--iteration', 1000, '--threshold', 0.05, '--min_points_ratio', 0.05)
    ret = run_bin('seg_to_geo', '--input', tmp_path / 'pcd_to_seg', '--output', tmp_path / 'seg_to_geo', '--alpha', 0.15)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    assert len(glob.glob(str(tmp_path / 'seg_to_geo_@*.json'))) == 3
    assert len(glob.glob(str(tmp_path / 'seg_to_geo_@*.pcd'))) == 3

def test_pcd_density_writes_density_per_point(tmp_path):
    write_room(tmp_path / 'room.pcd')
    ret = run_bin('pcd_density', tmp_path / 'room.pcd', tmp_path / 'density.pcd', 8)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    header = lambda f: open(f, 'rb').read(400).decode('ascii', 'ignore').splitlines()
    points = lambda f: [l for l in header(f) if l.startswith('POINTS')]
    assert any('intensity' in l for l in header(tmp_path / 'density.pcd') if l.startswith('FIELDS'))
    assert points(tmp_path / 'density.pcd') == points(tmp_path / 'room.pcd')
