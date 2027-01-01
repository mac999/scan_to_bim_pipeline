# title: shared helpers of the benchmarks
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: runs pipeline stages as separate processes the way pipeline/app.py does, scores raster masks
#       and summarizes runs with bootstrap intervals

import os, sys, json, subprocess, time
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def resolve(path, base=ROOT):
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(base, path))

def load_config(fname):
    with open(fname) as f:
        return json.load(f)

def stage_args(params):
    args = []
    for k, v in params.items():
        args += ['--' + k, json.dumps(v) if isinstance(v, (list, dict)) else str(v)]
    return args

def run_stage(name, input, output, params, program=None, env=None):
    # python stages run with this interpreter, C++ stages from bin/, like pipeline_stage.get_stage_config_params
    if program is None:
        module = os.path.join(ROOT, name, name + '.py')
        program = [sys.executable, module] if os.path.isfile(module) else [os.path.join(ROOT, 'bin', name)]
    cmd = list(program) + ['--input', str(input), '--output', str(output)] + stage_args(params)
    t0 = time.time()
    ret = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if ret.returncode != 0:
        raise RuntimeError(f'{name} failed ({ret.returncode}): {(ret.stdout + ret.stderr)[-2000:]}')
    return time.time() - t0

def read_log(output):
    fname = str(output) + '_log.json'
    if not os.path.isfile(fname):
        return {}
    with open(fname) as f:
        return json.load(f)

def mask_scores(pred, truth):
    tp = np.count_nonzero(pred & truth)
    fp = np.count_nonzero(pred & ~truth)
    fn = np.count_nonzero(~pred & truth)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    iou = tp / (tp + fp + fn) if tp + fp + fn else 1.0
    return {'iou': iou, 'precision': precision, 'recall': recall, 'f1': f1}

def boundary(mask):
    from scipy import ndimage
    return mask & ~ndimage.binary_erosion(mask)

def boundary_f1(pred, truth, tolerance_cells):
    # fraction of boundary cells of one mask within the tolerance of the other boundary
    from scipy import ndimage
    bp, bt = boundary(pred), boundary(truth)
    if not bp.any() and not bt.any():
        return 1.0
    if not bp.any() or not bt.any():
        return 0.0
    dt = ndimage.distance_transform_edt(~bt)
    dp = ndimage.distance_transform_edt(~bp)
    precision = np.mean(dt[bp] <= tolerance_cells)
    recall = np.mean(dp[bt] <= tolerance_cells)
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0

def instance_f1(pred_ids, truth_ids, min_iou=0.5):
    # one to one matching of predicted and true objects by iou (hungarian), a match counts from min_iou
    from scipy.optimize import linear_sum_assignment
    p_labels = [i for i in np.unique(pred_ids) if i > 0]
    t_labels = [i for i in np.unique(truth_ids) if i > 0]
    if not p_labels and not t_labels:
        return {'f1': 1.0, 'tp': 0, 'fp': 0, 'fn': 0}
    if not p_labels or not t_labels:
        return {'f1': 0.0, 'tp': 0, 'fp': len(p_labels), 'fn': len(t_labels)}
    both = (pred_ids > 0) & (truth_ids > 0)
    pairs, counts = np.unique(np.stack([pred_ids[both], truth_ids[both]]), axis=1, return_counts=True)
    p_index = {l: i for i, l in enumerate(p_labels)}
    t_index = {l: i for i, l in enumerate(t_labels)}
    p_area = {l: np.count_nonzero(pred_ids == l) for l in p_labels}
    t_area = {l: np.count_nonzero(truth_ids == l) for l in t_labels}
    iou = np.zeros((len(p_labels), len(t_labels)))
    for (p, t), n in zip(pairs.T, counts):
        iou[p_index[p], t_index[t]] = n / (p_area[p] + t_area[t] - n)
    rows, cols = linear_sum_assignment(-iou)
    tp = int(np.sum(iou[rows, cols] >= min_iou))
    fp, fn = len(p_labels) - tp, len(t_labels) - tp
    return {'f1': 2 * tp / (2 * tp + fp + fn), 'tp': tp, 'fp': fp, 'fn': fn}

def bootstrap_ci(values, n=2000, seed=0, level=0.95):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if len(values) == 0:
        return float('nan'), float('nan'), float('nan')
    rng = np.random.default_rng(seed)
    means = rng.choice(values, (n, len(values))).mean(axis=1)
    a = (1 - level) / 2
    return float(values.mean()), float(np.quantile(means, a)), float(np.quantile(means, 1 - a))

def write_csv(fname, rows):
    import csv
    keys = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    with open(fname, 'w', newline='') as f:
        writer = csv.DictWriter(f, keys)
        writer.writeheader()
        writer.writerows(rows)

def plt():
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as pyplot
    return pyplot
