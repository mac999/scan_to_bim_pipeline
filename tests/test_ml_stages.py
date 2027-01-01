import os, sys, json
import numpy as np
import pytest
from conftest import ROOT, has_module, requires_open3d, run_module, write_json

pytestmark = [requires_open3d, pytest.mark.skipif(not has_module('laspy'), reason='laspy not installed')]

sys.path.insert(0, os.path.join(ROOT, 'pcd_to_seg_ml'))

def stage():
    import pcd_to_seg_ml
    return pcd_to_seg_ml

def by_height(points, feat):
    # stands in for the network: floor below 0.5 m, ceiling above 2.5 m, wall between
    return np.where(points[:, 2] < 0.5, 1, np.where(points[:, 2] > 2.5, 0, 2))

def room_points(n=2000, seed=0):
    rng = np.random.default_rng(seed)
    return rng.uniform([0, 0, 0], [4, 3, 3], (n, 3)), rng.uniform(0, 1, (n, 3))

def write_colored_pcd(path, points, colors):
    import open3d as o3d
    pcd = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(points))
    pcd.colors = o3d.utility.Vector3dVector(colors)
    o3d.io.write_point_cloud(str(path), pcd)
    return str(path)

def write_las(path, points, colors, intensity):
    import laspy
    header = laspy.LasHeader(point_format=3, version='1.2')
    header.offsets = points.min(axis=0)
    header.scales = [0.001, 0.001, 0.001]
    las = laspy.LasData(header)
    las.x, las.y, las.z = points[:, 0], points[:, 1], points[:, 2]
    rgb = (colors * 65535).astype(np.uint16)
    las.red, las.green, las.blue = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    las.intensity = intensity
    las.write(str(path))
    return str(path)

def test_labels_go_to_classification_and_class_color(tmp_path):
    import laspy
    m = stage()
    model = m.load_model_file('model_randlanet_s3dis.json')
    points, colors = room_points()
    infile = write_colored_pcd(tmp_path / 'room.pcd', points, colors)
    results = m.segment_files([infile], str(tmp_path / 'seg'), model, by_height)

    las = laspy.read(str(tmp_path / 'seg.las'))
    expected = by_height(points, None)
    assert len(las.points) == len(points)
    assert np.allclose(np.c_[las.x, las.y, las.z], points, atol=0.001)
    assert (np.asarray(las.classification) == expected).all()
    wall = expected == 2
    assert (np.asarray(las.red)[wall] == 179 * 257).all()
    assert results[0]['classes']['wall'] == wall.sum()
    assert results[0]['classes']['sofa'] == 0

def test_las_input_keeps_its_dimensions_and_colors(tmp_path):
    import laspy
    m = stage()
    model = m.load_model_file('model_randlanet_s3dis.json')
    points, colors = room_points()
    intensity = np.arange(len(points), dtype=np.uint16)
    infile = write_las(tmp_path / 'room.las', points, colors, intensity)
    m.segment_files([infile], str(tmp_path / 'seg'), model, by_height, output_format='laz', color='original')

    las = laspy.read(str(tmp_path / 'seg.laz'))
    assert (np.asarray(las.intensity) == intensity).all()
    assert (np.asarray(las.red) == (colors[:, 0] * 65535).astype(np.uint16)).all()
    assert (np.asarray(las.classification) == by_height(points, None)).all()

def test_rgb_model_rejects_a_cloud_without_colors(tmp_path):
    import open3d as o3d
    m = stage()
    pcd = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(room_points()[0]))
    with pytest.raises(ValueError):
        m.get_features(pcd, 'rgb')
    points, feat = m.get_features(pcd, 'normal')
    assert feat.shape == points.shape

def test_model_file_is_checked(tmp_path):
    m = stage()
    good = m.load_model_file('model_randlanet_s3dis.json')
    assert len(good['classes']) == 13
    assert os.path.isfile(m.resolve(good['model_config']))
    for change in ({'framework': 'tensorflow'}, {'feature': 'intensity'},
                   {'classes': [{'name': str(i), 'color': [0, 0, 0]} for i in range(33)]}):
        bad = write_json(tmp_path / 'bad.json', dict(good, **change))
        with pytest.raises(ValueError):
            m.load_model_file(bad)

def test_failed_download_leaves_no_checkpoint(tmp_path):
    m = stage()
    ckpt = tmp_path / 'logs' / 'model.pth'
    with pytest.raises(Exception):
        m.download((tmp_path / 'missing.pth').as_uri(), str(ckpt))
    assert not os.path.exists(ckpt)

def test_missing_input_fails(tmp_path):
    ret = run_module('pcd_to_seg_ml/pcd_to_seg_ml.py', '--input', tmp_path / 'none', '--output', tmp_path / 'seg')
    assert ret.returncode == 1
    assert 'no point cloud file' in ret.stdout

FAKE_PESN = """import argparse, laspy, numpy as np
p = argparse.ArgumentParser()
for a in ['--domain', '-m', '-i', '-o', '--protocol', '--batch_size']:
    p.add_argument(a)
p.add_argument('--no_vis', action='store_true')
a = p.parse_args()
las = laspy.read(a.i)
z = np.asarray(las.z)
las.classification = np.where(z < 0.5, 1, np.where(z > 2.5, 0, 2)).astype(np.uint8)
las.write(a.o)
open('called_from_root', 'w').write(a.domain)
"""

def fake_pesn_root(tmp_path):
    root = tmp_path / 'pesn'
    os.makedirs(root / 'logs')
    (root / 'inference.py').write_text(FAKE_PESN)
    (root / 'logs' / 'model.pth').write_bytes(b'')
    return root

def test_pesn_model_runs_inference_from_its_root(tmp_path, monkeypatch):
    import laspy
    m = stage()
    root = fake_pesn_root(tmp_path)
    monkeypatch.setenv('PESN_ROOT', str(root))
    model = dict(m.load_model_file('model_pesn_room.json'), ckpt='logs/model.pth')
    points, colors = room_points()
    infile = write_colored_pcd(tmp_path / 'room.pcd', points, colors)
    results = m.segment_files([infile], str(tmp_path / 'seg'), model, m.load_predictor(model))
    las = laspy.read(str(tmp_path / 'seg.las'))
    assert (np.asarray(las.classification) == by_height(points, None)).all()
    assert (root / 'called_from_root').read_text() == 'room'
    assert results[0]['classes']['wall'] == (by_height(points, None) == 2).sum()

def test_pesn_model_needs_its_checkout(tmp_path, monkeypatch):
    m = stage()
    monkeypatch.setenv('PESN_ROOT', str(tmp_path / 'missing'))
    model = m.load_model_file('model_pesn_room.json')
    with pytest.raises(ValueError, match='PointEdgeSegNet not found'):
        m.load_predictor(model)

def test_log_lists_the_class_names(tmp_path, monkeypatch):
    root = fake_pesn_root(tmp_path)
    model = write_json(tmp_path / 'model.json', dict(stage().load_model_file('model_pesn_room.json'), ckpt='logs/model.pth', pesn_root=str(root)))
    points, colors = room_points()
    write_colored_pcd(tmp_path / 'room.pcd', points, colors)
    ret = run_module('pcd_to_seg_ml/pcd_to_seg_ml.py', '--input', tmp_path / 'room', '--output', tmp_path / 'seg', '--model', model)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    with open(tmp_path / 'seg_log.json') as f:
        log = json.load(f)
    assert log['class_names'][:3] == ['ceiling', 'floor', 'wall']
    assert log['files'][0]['seconds'] >= 0

def start_pesn_server(tmp_path, classes=13):
    import threading, pesn_server
    info = {'model': 'fake', 'ckpt': 'fake.pth', 'device': 'cpu', 'class_names': ['c%d' % i for i in range(classes)]}
    server = pesn_server.make_server(lambda xyz, rgb: (by_height(xyz, rgb), 1), info, port=0,
                                     log_file=str(tmp_path / 'server_log.jsonl'))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, 'http://127.0.0.1:%d' % server.server_address[1]

def test_pesn_server_labels_the_stage_input(tmp_path):
    import laspy
    server, url = start_pesn_server(tmp_path)
    try:
        # no checkout: with a server the stage needs only the url
        model = write_json(tmp_path / 'model.json', dict(stage().load_model_file('model_pesn_room.json'),
                                                         pesn_root=str(tmp_path / 'missing'), server=url))
        points, colors = room_points()
        write_colored_pcd(tmp_path / 'room.pcd', points, colors)
        ret = run_module('pcd_to_seg_ml/pcd_to_seg_ml.py', '--input', tmp_path / 'room', '--output', tmp_path / 'seg', '--model', model)
        assert ret.returncode == 0, ret.stdout + ret.stderr
    finally:
        server.shutdown()
    las = laspy.read(str(tmp_path / 'seg.las'))
    assert (np.asarray(las.classification) == by_height(np.asarray(las.xyz), None)).all()
    with open(tmp_path / 'seg_log.json') as f:
        assert json.load(f)['backend'] == 'pesn_server ' + url
    with open(tmp_path / 'server_log.jsonl') as f:
        records = [json.loads(line) for line in f]
    assert len(records) == 1 and records[0]['points'] == len(points)

def test_pesn_server_with_other_classes_is_refused(tmp_path, monkeypatch):
    server, url = start_pesn_server(tmp_path, classes=5)
    try:
        monkeypatch.setenv('PESN_SERVER', url)
        with pytest.raises(ValueError, match='5 classes'):
            stage().load_predictor(stage().load_model_file('model_pesn_room.json'))
    finally:
        server.shutdown()

def test_pesn_server_rejects_bad_input(tmp_path):
    import io, urllib.request, urllib.error
    server, url = start_pesn_server(tmp_path)
    try:
        with urllib.request.urlopen(url + '/health') as r:
            assert json.load(r)['requests'] == 0
        buf = io.BytesIO()
        np.savez(buf, points=np.zeros((10, 2)))
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(url + '/predict', data=buf.getvalue()))
        assert e.value.code == 400
    finally:
        server.shutdown()
