import os, sys
import numpy as np
import pytest
from conftest import ROOT, requires_gdal

sys.path.insert(0, os.path.join(ROOT, 'benchmark'))
import bench_lib, outdoor_scene, indoor_scene

def test_mask_scores():
    truth = np.zeros((10, 10), bool)
    truth[2:6, 2:6] = True
    pred = np.zeros_like(truth)
    pred[2:6, 4:8] = True
    s = bench_lib.mask_scores(pred, truth)
    assert s['iou'] == pytest.approx(8 / 24)
    assert s['precision'] == s['recall'] == pytest.approx(0.5)

def test_instance_f1_matches_one_to_one():
    truth = np.zeros((10, 20), np.int32)
    truth[1:5, 1:5], truth[1:5, 10:14] = 1, 2
    pred = np.zeros_like(truth)
    pred[1:5, 1:5] = 7                # exact
    pred[1:5, 10:11] = 8              # too small, iou 0.25
    pred[7:9, 7:9] = 9                # false
    s = bench_lib.instance_f1(pred, truth)
    assert (s['tp'], s['fp'], s['fn']) == (1, 2, 1)

def test_boundary_f1_tolerance():
    truth = np.zeros((20, 20), bool)
    truth[5:15, 5:15] = True
    shifted = np.roll(truth, 1, axis=1)
    assert bench_lib.boundary_f1(truth, truth, 0) == 1.0
    assert bench_lib.boundary_f1(shifted, truth, 0) < 1.0
    assert bench_lib.boundary_f1(shifted, truth, 1.0) == 1.0

def test_bootstrap_ci_holds_the_mean():
    mean, lo, hi = bench_lib.bootstrap_ci([0.1, 0.2, 0.3, 0.4])
    assert mean == pytest.approx(0.25)
    assert lo <= mean <= hi

FAMILY = {'name': 'hilly', 'terrain': 'hilly', 'buildings': 4, 'size': [10, 16], 'height': [5, 10],
          'gable': [1, 2], 'gable_ratio': 0.5, 'trees': 3}

def test_scene_truth_matches_the_buildings():
    scene = outdoor_scene.make_scene(FAMILY, 1, 80.0, 0.5)
    t = scene['truth']
    assert len(scene['buildings']) == 4
    assert set(np.unique(t['ids'])) == {0, 1, 2, 3, 4}
    height = (t['roof'] - t['base'])[t['mask']]
    assert height.min() >= 5.0 - 1e-6 and height.max() <= 12.0 + 1e-6
    assert np.allclose(t['roof'][~t['mask']], t['terrain'][~t['mask']])

def test_scene_is_reproducible():
    a = outdoor_scene.make_scene(FAMILY, 3, 80.0, 0.5)
    b = outdoor_scene.make_scene(FAMILY, 3, 80.0, 0.5)
    assert np.array_equal(a['truth']['ids'], b['truth']['ids'])
    pa, _ = outdoor_scene.sample_points(a, 2.0, 0.03, np.random.default_rng(3))
    pb, _ = outdoor_scene.sample_points(b, 2.0, 0.03, np.random.default_rng(3))
    assert np.array_equal(pa, pb)

def test_corruptions():
    rng = np.random.default_rng(0)
    pts = np.c_[rng.uniform(0, 100, (10000, 2)), np.zeros(10000)]
    cls = np.zeros(10000, np.uint8)
    kept, _ = outdoor_scene.corrupt(pts, cls, {'retain': 0.25}, 100.0, rng)
    assert 0.2 < len(kept) / len(pts) < 0.3
    kept, _ = outdoor_scene.corrupt(pts, cls, {'strip': 0.2}, 100.0, rng)
    assert 0.75 < len(kept) / len(pts) < 0.85
    noisy, _ = outdoor_scene.corrupt(pts, cls, {'z_noise': 0.5}, 100.0, rng)
    assert noisy[:, 2].std() == pytest.approx(0.5, rel=0.1)

@requires_gdal
def test_score_of_the_truth_is_perfect():
    import bench_outdoor
    scene = outdoor_scene.make_scene(dict(FAMILY, gable_ratio=0.0), 2, 80.0, 0.5)
    origin = (0.0, 80.0)
    buildings = [{'footprint': np.asarray(b['polygon'].exterior.coords), 'height': b['height'], 'ground': b['base']}
                 for b in scene['buildings']]
    s = bench_outdoor.score(buildings, scene['truth'], origin, 0.5)
    assert s['iou'] > 0.97 and s['instance_f1'] == 1.0
    assert s['height_mae'] < 1e-6 and s['volume_iou'] > 0.97

def test_room_pair_labels_and_instances():
    conf = {'room_width': [4, 4], 'room_depth': [5, 5], 'room_height': [3, 3], 'partition': 0.3, 'spacing': 0.1,
            'noise': 0.0, 'tables': [1, 2], 'table_height': 0.75, 'cabinet_ratio': 0.0}
    xyz, label, inst = indoor_scene.make_room_pair(0, conf)
    assert set(np.unique(label)) == {0, 1, 2, 7}
    walls = np.unique(inst[label == 2])
    assert len(walls) == 8    # four walls per room, the partition counted once per side
    assert np.allclose(xyz[label == 7][:, 2], 0.75)
