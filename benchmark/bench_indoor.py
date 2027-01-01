# title: indoor scan to BIM benchmark
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: runs the stages of an SBDL pipeline (pipeline.indoor_rule by default) on S3DIS rooms and on
#       synthetic room pairs, once per method in the config. a method only overrides stage parameters.
#       the pcd_to_seg_ml point labels are scored per point, the indoor segments by the true class of
#       their points. writes runs.csv, ml_points.csv, summary.json and figures to output_dir.
# usage: python benchmark/bench_indoor.py [--config benchmark/bench_indoor.json] [--rooms N] [--skip_ml]

import os, sys, json, glob, argparse, shutil, time
import numpy as np
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_lib
from bench_lib import resolve
import indoor_scene
sys.path.insert(0, os.path.join(bench_lib.ROOT, 'lib'))

CONFIG = None
STRUCTURE = ['wall', 'floor', 'ceiling', 'other']

def init_worker(conf):
    global CONFIG
    CONFIG = conf

def structure_of(conf):
    # class id to wall, floor, ceiling or other, with the label map the indoor stage uses
    with open(resolve(conf['label_map'])) as f:
        label_map = json.load(f)
    return np.asarray([STRUCTURE.index(label_map.get(n, 'other')) for n in conf['class_names']])

def write_pcd(fname, xyz):
    import open3d as o3d
    o3d.io.write_point_cloud(fname, o3d.geometry.PointCloud(o3d.utility.Vector3dVector(xyz.astype(np.float64))))

def write_las(fname, xyz, rgb):
    import laspy
    header = laspy.LasHeader(point_format=3, version='1.2')
    header.offsets = xyz.min(axis=0)
    header.scales = [0.001] * 3
    las = laspy.LasData(header)
    las.x, las.y, las.z = xyz[:, 0], xyz[:, 1], xyz[:, 2]
    rgb16 = rgb.astype(np.uint16) * 257
    las.red, las.green, las.blue = rgb16[:, 0], rgb16[:, 1], rgb16[:, 2]
    las.write(fname)

def sbdl_stages(conf):
    with open(resolve(conf['sbdl'])) as f:
        return json.load(f)[conf['pipeline']]

def run_chain(workdir, infile, method, cache, label_cloud=None):
    # stages run in SBDL order, each reads the output of the one before, like pipeline.run.
    # a stage whose parameters and inputs match an earlier method is not run again
    chain, input, key, seconds = [], infile, '', 0.0
    for step in sbdl_stages(CONFIG):
        name = step['type']
        params = {k: v for k, v in step.items() if k not in ('type', 'cmd', 'note', 'active', 'remote_io_root')}
        params.update(method.get('stages', {}).get(name, {}))
        params = {k: (label_cloud if v == '$label_cloud' else v) for k, v in params.items()}
        key += json.dumps([name, params], sort_keys=True)
        if key in cache:
            input, t = cache[key]
        else:
            out_dir = os.path.join(workdir, f'{method["name"]}_{name}')
            os.makedirs(out_dir, exist_ok=True)
            output = os.path.join(out_dir, name)
            t = bench_lib.run_stage(name, input, output, params)
            cache[key] = (output, t)
            input = output
        seconds += t
        chain.append((name, input))
    return dict(chain), seconds

def read_segments(chain):
    import open3d as o3d
    # the segment files of seg_to_geo hold the outline. the points of a segment are in the pcd_to_clean
    # file with the same index
    import scan_to_bim_lib
    log = bench_lib.read_log(chain['geo_to_bim_indoor'])
    segments = []
    for r in log.get('segment_list', []):
        fname = scan_to_bim_lib.get_pcd_index_filepath(chain['pcd_to_clean'], r['file'], '.pcd')
        pts = np.asarray(o3d.io.read_point_cloud(fname).points)
        segments.append((r['label'], pts))
    return segments, log

def score_segments(segments, xyz, truth, instances=None, distance=0.1):
    # truth: structure index per point. each segment point takes the class of its nearest true point
    from scipy.spatial import cKDTree
    tree = cKDTree(xyz)
    s = {'segments': len(segments), 'ifc_elements': sum(l in ('wall', 'floor', 'ceiling') for l, p in segments)}
    correct = total = false_slabs = 0
    confusion = np.zeros((4, 4), np.int64)	# true x predicted, over segment points
    seg_of_point = np.full(len(xyz), -1)
    pred_of_point = np.full(len(xyz), -1)
    for i, (label, pts) in enumerate(segments):
        if len(pts) == 0:
            continue
        d, idx = tree.query(pts, distance_upper_bound=distance)
        idx = idx[np.isfinite(d)]
        if len(idx) == 0:
            continue
        t = truth[idx]
        p = STRUCTURE.index(label) if label in STRUCTURE else 3
        np.add.at(confusion, (t, np.full(len(t), p)), 1)
        majority = np.bincount(t, minlength=4).argmax()
        if label in ('floor', 'ceiling') and majority != p:
            false_slabs += 1
        seg_of_point[idx] = i
        pred_of_point[idx] = p
    s['segment_accuracy'] = float(np.trace(confusion) / confusion.sum()) if confusion.sum() else 0.0
    s['false_slabs'] = false_slabs
    for k, name in enumerate(STRUCTURE[:3]):
        true_k = truth == k
        s[f'{name}_recall'] = float(np.mean(pred_of_point[true_k] == k)) if true_k.any() else float('nan')
        pred_k = confusion[:, k].sum()
        s[f'{name}_precision'] = float(confusion[k, k] / pred_k) if pred_k else float('nan')
    if instances is not None:
        structural = truth < 3
        inst = np.where(structural, instances + 1, 0)
        seg = np.where(structural & (seg_of_point >= 0), seg_of_point + 1, 0)
        s['instance_f1'] = bench_lib.instance_f1(seg, inst)['f1']
    return s

def ml_point_scores(pred, label, n_classes, structure):
    s = {'oa': float(np.mean(pred == label))}
    ious = []
    for c in range(n_classes):
        inter = np.sum((pred == c) & (label == c))
        union = np.sum((pred == c) | (label == c))
        if np.sum(label == c) > 0:
            ious.append(inter / union)
        s[f'iou_{c}'] = float(inter / union) if union else float('nan')
    s['miou'] = float(np.mean(ious))
    s['structure_accuracy'] = float(np.mean(structure[pred] == structure[label]))
    return s

def room_job(room):
    conf = CONFIG
    structure = structure_of(conf)
    data = np.load(os.path.join(resolve(conf['s3dis']['cache']), room + '.npz'))
    xyz, label = data['xyz'].astype(np.float64), data['label'].astype(np.int64)
    workdir = os.path.join(conf['work_dir'], room)
    os.makedirs(workdir, exist_ok=True)
    infile = os.path.join(workdir, 'room.pcd')
    write_pcd(infile, xyz)
    label_cloud = os.path.join(conf['ml_dir'], room, 'pcd_to_seg_ml.las')
    rows, cache = [], {}
    for m in conf['methods']:
        if m.get('ml') and not os.path.isfile(label_cloud):
            continue
        try:
            chain, seconds = run_chain(workdir, infile, m, cache, label_cloud)
            segments, log = read_segments(chain)
            s = score_segments(segments, xyz, structure[label])
        except Exception as e:
            print(room, m['name'], 'failed', str(e)[-500:])
            continue
        rows.append(dict(domain='s3dis', scene=room, room_type=room.split('_')[0], method=m['name'],
                         points=len(xyz), seconds=seconds, **s))
    if not conf.get('keep_work'):
        shutil.rmtree(workdir, ignore_errors=True)
    return rows

def synthetic_job(seed):
    conf = CONFIG
    xyz, label, instances = indoor_scene.make_room_pair(seed, conf['synthetic'])
    structure = structure_of(conf)
    workdir = os.path.join(conf['work_dir'], f'synthetic_{seed}')
    os.makedirs(workdir, exist_ok=True)
    infile = os.path.join(workdir, 'room.pcd')
    write_pcd(infile, xyz)
    rows, cache = [], {}
    for m in conf['methods']:
        if m.get('ml'):
            continue	# the synthetic rooms have no colors for the network
        try:
            chain, seconds = run_chain(workdir, infile, m, cache)
            segments, log = read_segments(chain)
            s = score_segments(segments, xyz, structure[label], instances)
        except Exception as e:
            print(seed, m['name'], 'failed', str(e)[-500:])
            continue
        rows.append(dict(domain='synthetic', scene=f'pair_{seed}', room_type='pair', method=m['name'],
                         points=len(xyz), seconds=seconds, **s))
    if not conf.get('keep_work'):
        shutil.rmtree(workdir, ignore_errors=True)
    return rows

def run_job(job):
    try:
        return job[0](job[1])
    except Exception as e:
        print('job failed', job[1], e)
        return []

def run_ml(conf, rooms):
    # pcd_to_seg_ml once per room with the model of the config. PESN_ROOT and PESN_PYTHON come from the
    # environment or the config, like in the docker image
    ml = conf['ml']
    env = dict(os.environ, **{k: resolve(v) if k == 'PESN_ROOT' else v for k, v in ml.get('env', {}).items() if v})
    python = ml.get('python') or env.get('PESN_PYTHON') or sys.executable
    structure = structure_of(conf)
    rows = []
    for room in rooms:
        data = np.load(os.path.join(resolve(conf['s3dis']['cache']), room + '.npz'))
        out_dir = os.path.join(conf['ml_dir'], room)
        os.makedirs(out_dir, exist_ok=True)
        infile = os.path.join(out_dir, 'room.las')
        write_las(infile, data['xyz'].astype(np.float64), data['rgb'])
        try:
            bench_lib.run_stage('pcd_to_seg_ml', infile, os.path.join(out_dir, 'pcd_to_seg_ml'),
                                {'model': ml['model']}, program=[python, os.path.join(bench_lib.ROOT, 'pcd_to_seg_ml', 'pcd_to_seg_ml.py')], env=env)
        except Exception as e:
            print(room, 'pcd_to_seg_ml failed', str(e)[-800:])
            continue
        import laspy
        pred = np.asarray(laspy.read(os.path.join(out_dir, 'pcd_to_seg_ml.las')).classification, np.int64)
        log = bench_lib.read_log(os.path.join(out_dir, 'pcd_to_seg_ml'))
        s = ml_point_scores(pred, data['label'].astype(np.int64), len(conf['class_names']), structure)
        rows.append(dict(scene=room, room_type=room.split('_')[0], points=len(pred),
                         seconds=log['files'][0].get('seconds', float('nan')), **s))
        print(f"{room}: oa {s['oa']:.3f} miou {s['miou']:.3f}", flush=True)
    return rows

def summarize(rows, ml_rows, conf):
    from scipy.stats import wilcoxon
    methods = [m['name'] for m in conf['methods']]
    metrics = ['segment_accuracy', 'false_slabs', 'wall_recall', 'floor_recall', 'ceiling_recall',
               'wall_precision', 'floor_precision', 'ceiling_precision', 'ifc_elements', 'segments', 'instance_f1', 'seconds']
    out = {'methods': {m['name']: m['label'] for m in conf['methods']}, 'domains': {}}
    for domain in sorted({r['domain'] for r in rows}):
        d_rows = [r for r in rows if r['domain'] == domain]
        d = {'overall': {}, 'paired_vs_first': {}}
        for metric in metrics:
            d['overall'][metric] = {m: bench_lib.bootstrap_ci([r.get(metric, np.nan) for r in d_rows if r['method'] == m]) for m in methods}
        base = {r['scene']: r['segment_accuracy'] for r in d_rows if r['method'] == methods[0]}
        for m in methods[1:]:
            diff = np.array([r['segment_accuracy'] - base[r['scene']] for r in d_rows if r['method'] == m and r['scene'] in base])
            p = float(wilcoxon(diff).pvalue) if len(diff) > 5 and np.any(diff != 0) else float('nan')
            d['paired_vs_first'][m] = {'n': len(diff), 'mean_diff': bench_lib.bootstrap_ci(diff), 'p': p}
        out['domains'][domain] = d
    if ml_rows:
        out['ml'] = {k: bench_lib.bootstrap_ci([r[k] for r in ml_rows]) for k in ['oa', 'miou', 'structure_accuracy', 'seconds']}
        out['ml']['class_iou'] = {n: float(np.nanmean([r[f'iou_{c}'] for r in ml_rows])) for c, n in enumerate(conf['class_names'])}
        out['ml']['points'] = int(sum(r['points'] for r in ml_rows))
    return out

def plot(rows, ml_rows, summary, conf, out_dir):
    plt = bench_lib.plt()
    methods = [m['name'] for m in conf['methods']]
    labels = [summary['methods'][m] for m in methods]
    colors = plt.cm.tab10(np.arange(len(methods)))
    figs = []
    for domain, d in summary['domains'].items():
        present = [i for i, m in enumerate(methods) if np.isfinite(d['overall']['segment_accuracy'][m][0])]
        fig, axes = plt.subplots(1, 3, figsize=(17, 4.6))
        ax = axes[0]
        for j, i in enumerate(present):
            v = d['overall']['segment_accuracy'][methods[i]]
            ax.barh(j, v[0], xerr=[[v[0] - v[1]], [v[2] - v[0]]], color=colors[i], capsize=3)
        ax.set_yticks(range(len(present)))
        ax.set_yticklabels([labels[i] for i in present], fontsize=8)
        ax.invert_yaxis()
        ax.set_title('segment label accuracy (point weighted), 95% CI')
        ax.set_xlim(0, 1)
        ax.grid(axis='x', alpha=0.3)
        ax = axes[1]
        names = ['wall', 'floor', 'ceiling']
        width = 0.8 / len(present)
        for j, i in enumerate(present):
            ax.bar(np.arange(3) + j * width, [d['overall'][f'{n}_precision'][methods[i]][0] for n in names], width, color=colors[i])
        ax.set_xticks(np.arange(3) + 0.4 - width / 2)
        ax.set_xticklabels([n + ' precision' for n in names])
        ax.set_ylim(0, 1)
        ax.grid(axis='y', alpha=0.3)
        ax.set_title('precision of the exported element classes')
        ax = axes[2]
        key = 'instance_f1' if domain == 'synthetic' else 'false_slabs'
        title = 'surface instance F1 (IoU 0.5)' if domain == 'synthetic' else 'level segments wrongly exported as slab, per room'
        for j, i in enumerate(present):
            v = d['overall'][key][methods[i]]
            ax.barh(j, v[0], xerr=[[v[0] - v[1]], [v[2] - v[0]]], color=colors[i], capsize=3)
        ax.set_yticks(range(len(present)))
        ax.set_yticklabels([labels[i] for i in present], fontsize=8)
        ax.invert_yaxis()
        ax.set_title(title)
        ax.grid(axis='x', alpha=0.3)
        fig.suptitle(f'indoor, {domain} scenes ({len({r["scene"] for r in rows if r["domain"] == domain})})')
        fig.tight_layout()
        fname = os.path.join(out_dir, f'indoor_{domain}.png')
        fig.savefig(fname, dpi=110)
        plt.close(fig)
        figs.append(fname)
    if ml_rows:
        fig, axes = plt.subplots(1, 2, figsize=(15, 4.4))
        ious = [summary['ml']['class_iou'][n] for n in conf['class_names']]
        axes[0].bar(conf['class_names'], ious, color='tab:blue')
        axes[0].set_title(f"{conf['ml']['model']}: per class IoU on {len(ml_rows)} S3DIS Area 5 rooms "
                          f"(mIoU {summary['ml']['miou'][0]:.3f}, OA {summary['ml']['oa'][0]:.3f})", fontsize=9)
        axes[0].tick_params(axis='x', rotation=40)
        axes[0].set_ylim(0, 1)
        axes[0].grid(axis='y', alpha=0.3)
        pts = np.array([r['points'] for r in ml_rows]) / 1e3
        sec = np.array([r['seconds'] for r in ml_rows])
        axes[1].scatter(pts, sec)
        axes[1].set_xlabel('points [thousand]')
        axes[1].set_ylabel('seconds per room')
        axes[1].set_title('pcd_to_seg_ml inference time')
        axes[1].grid(alpha=0.3)
        fig.tight_layout()
        fname = os.path.join(out_dir, 'ml_points.png')
        fig.savefig(fname, dpi=110)
        plt.close(fig)
        figs.append(fname)
    return figs

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bench_indoor.json'))
    parser.add_argument('--rooms', type=int, default=None)	# first N rooms only, for a quick run
    parser.add_argument('--synthetic', type=int, default=None)
    parser.add_argument('--workers', type=int, default=None)
    parser.add_argument('--skip_ml', action='store_true')
    parser.add_argument('--keep_work', action='store_true')
    args = parser.parse_args()

    conf = bench_lib.load_config(args.config)
    out_dir = resolve(conf['output_dir'])
    os.makedirs(out_dir, exist_ok=True)
    conf['work_dir'] = os.path.join(out_dir, 'work')
    conf['ml_dir'] = os.path.join(out_dir, 'ml')
    conf['keep_work'] = args.keep_work
    rooms = [r for r in conf['s3dis']['rooms'] if os.path.isfile(os.path.join(resolve(conf['s3dis']['cache']), r + '.npz'))]
    if len(rooms) < len(conf['s3dis']['rooms']):
        print(f"{len(conf['s3dis']['rooms']) - len(rooms)} rooms not in {conf['s3dis']['cache']}. see prepare_s3dis.py")
    rooms = rooms[:args.rooms] if args.rooms else rooms
    n_synthetic = args.synthetic if args.synthetic is not None else conf['synthetic']['rooms']
    init_worker(conf)

    t0 = time.time()
    ml_rows = []
    if not args.skip_ml and rooms:
        ml_rows = run_ml(conf, rooms)
    jobs = [(room_job, r) for r in rooms] + [(synthetic_job, conf['synthetic']['seed_offset'] + k) for k in range(n_synthetic)]
    rows = []
    with Pool(args.workers or conf.get('workers', 4), initializer=init_worker, initargs=(conf,)) as pool:
        for i, result in enumerate(pool.imap_unordered(run_job, jobs)):
            rows += result
            print(f'{i + 1}/{len(jobs)} jobs, {time.time() - t0:.0f} s', flush=True)

    bench_lib.write_csv(os.path.join(out_dir, 'runs.csv'), rows)
    if ml_rows:
        bench_lib.write_csv(os.path.join(out_dir, 'ml_points.csv'), ml_rows)
    summary = summarize(rows, ml_rows, conf)
    summary['seconds'] = round(time.time() - t0, 1)
    summary['figures'] = plot(rows, ml_rows, summary, conf, out_dir)
    with open(os.path.join(out_dir, 'summary.json'), 'w') as f:
        json.dump(summary, f, indent=1)
    if not args.keep_work:
        shutil.rmtree(conf['work_dir'], ignore_errors=True)
    print('summary: ', os.path.join(out_dir, 'summary.json'))

if __name__ == '__main__':
    main()
