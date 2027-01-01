# title: outdoor building extraction benchmark
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: runs pcd_to_dtm and dtm_to_geo on synthetic scenes (and on external scenes with reference
#       footprints, e.g. ISPRS Vaihingen) for each method in the config, and scores footprints, heights
#       and volumes against the truth. writes runs.csv, summary.json and figures to output_dir.
# usage: python benchmark/bench_outdoor.py [--config benchmark/bench_outdoor.json] [--seeds N] [--workers N]

import os, sys, json, argparse, shutil, time, zlib
import numpy as np
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_lib
from bench_lib import resolve
import outdoor_scene

CONFIG = None

def read_buildings(csv_file):
    import csv
    rows = []
    if not os.path.isfile(csv_file):
        return rows
    with open(csv_file) as f:
        for r in csv.DictReader(f):
            footprint = json.loads(r['footprint'].replace('(', '[').replace(')', ']'))
            rows.append({'footprint': np.asarray(footprint, float), 'height': float(r['elevation']), 'ground': float(r['ground'])})
    return rows

def polygon_cells(xy, origin, shape, grid):
    # cells whose center lies inside the polygon, the rule the synthetic truth is made with
    from matplotlib.path import Path
    col = (xy[:, 0] - origin[0]) / grid - 0.5
    row = (origin[1] - xy[:, 1]) / grid - 0.5	# origin is the north west corner
    r0, r1 = max(0, int(np.floor(row.min()))), min(shape[0], int(np.ceil(row.max())) + 1)
    c0, c1 = max(0, int(np.floor(col.min()))), min(shape[1], int(np.ceil(col.max())) + 1)
    inside = np.zeros(shape, bool)
    if r0 >= r1 or c0 >= c1:
        return inside
    rr, cc = np.mgrid[r0:r1, c0:c1]
    hit = Path(np.c_[col, row]).contains_points(np.c_[cc.ravel(), rr.ravel()]).reshape(rr.shape)
    inside[r0:r1, c0:c1] = hit
    return inside

def rasterize(buildings, origin, shape, grid):
    ids = np.zeros(shape, np.int32)
    top = np.full(shape, np.nan)
    base = np.full(shape, np.nan)
    for i, b in enumerate(buildings):
        inside = polygon_cells(b['footprint'], origin, shape, grid)
        ids[inside] = i + 1
        base[inside] = b['ground']
        top[inside] = b['ground'] + b['height']
    return ids, base, top

def score(buildings, truth, origin, grid, valid=None):
    shape = truth['ids'].shape
    ids, base, top = rasterize(buildings, origin, shape, grid)
    if valid is None:
        valid = np.ones(shape, bool)
    pred, true = (ids > 0) & valid, truth['mask'] & valid
    s = bench_lib.mask_scores(pred, true)
    s['boundary_f1'] = bench_lib.boundary_f1(pred, true, 1.0 / grid)
    s['instance_f1'] = bench_lib.instance_f1(np.where(valid, ids, 0), np.where(valid, truth['ids'], 0))['f1']
    s['buildings'] = len(buildings)
    both = pred & true
    if 'roof' in truth and both.any():
        s['roof_mae'] = float(np.nanmean(np.abs(top[both] - truth['roof'][both])))
        s['height_mae'] = float(np.nanmean(np.abs((top - base)[both] - (truth['roof'] - truth['base'])[both])))
        t_lo, t_hi = np.where(true, truth['base'], np.nan), np.where(true, truth['roof'], np.nan)
        p_lo, p_hi = np.where(pred, base, np.nan), np.where(pred, top, np.nan)
        inter = np.clip(np.fmin(p_hi, t_hi) - np.fmax(p_lo, t_lo), 0, None)
        inter = np.where(both, inter, 0.0)
        union = np.nan_to_num(p_hi - p_lo) + np.nan_to_num(t_hi - t_lo) - inter
        s['volume_iou'] = float(inter.sum() / union.sum()) if union.sum() > 0 else 0.0
    else:
        s['roof_mae'] = s['height_mae'] = float('nan')
        s['volume_iou'] = 0.0 if 'roof' in truth else float('nan')
    return s

def run_methods(workdir, las, truth, origin, grid, tag, valid=None):
    conf = CONFIG
    rows = []
    dtm_prefix = {}
    for key, params in conf['pcd_to_dtm'].items():
        if not any(m['dtm'] == key for m in conf['methods']):
            continue
        out = os.path.join(workdir, 'dtm_' + key)
        os.makedirs(out, exist_ok=True)
        bench_lib.run_stage('pcd_to_dtm', las, os.path.join(out, 'pcd_to_dtm'), params)
        dtm_prefix[key] = (os.path.join(out, 'pcd_to_dtm'), bench_lib.read_log(os.path.join(out, 'pcd_to_dtm')).get('seconds', 0.0))
    for m in conf['methods']:
        out = os.path.join(workdir, m['name'])
        os.makedirs(out, exist_ok=True)
        params = dict(conf['dtm_to_geo_common'], **m['params'])
        prefix, dtm_seconds = dtm_prefix[m['dtm']]
        seconds = bench_lib.run_stage('dtm_to_geo', prefix, os.path.join(out, 'dtm_to_geo'), params)
        log = bench_lib.read_log(os.path.join(out, 'dtm_to_geo'))
        buildings = read_buildings(os.path.join(out, 'dtm_to_geo_' + params['output_dataset']))
        s = score(buildings, truth, origin, grid, valid)
        rows.append(dict(tag, method=m['name'], seconds_dtm=dtm_seconds, seconds_geo=log.get('seconds', seconds), **s))
    return rows

def synthetic_job(job):
    family, seed, setting = job
    conf = CONFIG['scene']
    extent, grid = conf['extent'], conf['grid']
    scene = outdoor_scene.make_scene(family, seed, extent, grid)
    rng = np.random.default_rng(seed)
    points, cls = outdoor_scene.sample_points(scene, conf['density'], conf['noise'], rng)
    rng = np.random.default_rng([seed, zlib.crc32(setting['name'].encode())])
    points, cls = outdoor_scene.corrupt(points, cls, setting, extent, rng)
    workdir = os.path.join(CONFIG['work_dir'], f"{family['name']}_{seed}_{setting['name']}")
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir)
    las = outdoor_scene.write_las(os.path.join(workdir, 'scan.las'), points, cls, conf['origin'], conf.get('epsg'))
    origin = (conf['origin'][0], conf['origin'][1] + extent)	# north west corner
    tag = {'domain': 'synthetic', 'family': family['name'], 'scene': f"{family['name']}_{seed}", 'setting': setting['name'],
           'points': len(points)}
    try:
        return run_methods(workdir, las, scene['truth'], origin, grid, tag)
    finally:
        if not CONFIG.get('keep_work'):
            shutil.rmtree(workdir, ignore_errors=True)

def external_job(job):
    # a point cloud with reference footprints (shp, geojson or dxf readable by ogr), scored inside the area
    ext, setting = job
    import geopandas as gpd, laspy
    grid = ext.get('grid', CONFIG['scene']['grid'])
    las_in = laspy.read(resolve(ext['points']))
    points = np.c_[las_in.x, las_in.y, las_in.z]
    rng = np.random.default_rng([zlib.crc32(ext['name'].encode()), zlib.crc32(setting['name'].encode())])
    x0, y0, x1, y1 = ext.get('bounds') or [points[:, 0].min(), points[:, 1].min(), points[:, 0].max(), points[:, 1].max()]
    local = points - [x0, y0, 0]
    local, _ = outdoor_scene.corrupt(local, np.zeros(len(local), np.uint8), setting, x1 - x0, rng)
    workdir = os.path.join(CONFIG['work_dir'], f"{ext['name']}_{setting['name']}")
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir)
    las = outdoor_scene.write_las(os.path.join(workdir, 'scan.las'), local, np.zeros(len(local), np.uint8), (x0, y0), ext.get('epsg'))
    shape = (int(np.ceil((y1 - y0) / grid)), int(np.ceil((x1 - x0) / grid)))
    origin = (x0, y0 + shape[0] * grid)
    refs = gpd.read_file(resolve(ext['reference']))
    truth_ids = np.zeros(shape, np.int32)
    for i, geom in enumerate(refs.geometry):
        for poly in getattr(geom, 'geoms', [geom]):
            if poly.geom_type == 'LineString' and poly.is_ring:
                from shapely.geometry import Polygon
                poly = Polygon(poly)
            if poly.geom_type != 'Polygon':
                continue
            truth_ids[polygon_cells(np.asarray(poly.exterior.coords)[:, :2], origin, shape, grid)] = i + 1
    valid = np.ones(shape, bool)
    if ext.get('area'):
        area = gpd.read_file(resolve(ext['area'])).geometry.unary_union
        cy, cx = np.mgrid[0:shape[0], 0:shape[1]]
        from shapely import contains_xy
        valid = contains_xy(area, origin[0] + (cx + 0.5) * grid, origin[1] - (cy + 0.5) * grid)
    truth = {'ids': truth_ids, 'mask': truth_ids > 0}
    tag = {'domain': 'external', 'family': ext.get('family', ext['name']), 'scene': ext['name'], 'setting': setting['name'],
           'points': len(local)}
    try:
        return run_methods(workdir, las, truth, origin, grid, tag, valid)
    finally:
        if not CONFIG.get('keep_work'):
            shutil.rmtree(workdir, ignore_errors=True)

def run_job(job):
    try:
        return job[0](job[1])
    except Exception as e:
        print('job failed', job[1][1:] if len(job[1]) > 1 else job[1], e)
        return []

def init_worker(conf):
    global CONFIG
    CONFIG = conf

def summarize(rows, conf):
    from scipy.stats import wilcoxon
    methods = [m['name'] for m in conf['methods']]
    metrics = ['iou', 'boundary_f1', 'instance_f1', 'volume_iou', 'height_mae', 'roof_mae', 'seconds_geo']
    summary = {'methods': {m['name']: m['label'] for m in conf['methods']}, 'domains': {}}
    for domain in sorted({r['domain'] for r in rows}):
        d_rows = [r for r in rows if r['domain'] == domain]
        out = {'overall': {}, 'family': {}, 'setting': {}, 'paired_vs_legacy': {}}
        # scenes are the unit: settings are averaged per scene first
        def scene_means(rs, metric):
            by = {}
            for r in rs:
                by.setdefault((r['method'], r['scene']), []).append(r[metric])
            return {k: float(np.nanmean(v)) for k, v in by.items()}
        for metric in metrics:
            sm = scene_means(d_rows, metric)
            out['overall'][metric] = {m: bench_lib.bootstrap_ci([v for (mm, s), v in sm.items() if mm == m]) for m in methods}
            for fam in sorted({r['family'] for r in d_rows}):
                f_rows = [r for r in d_rows if r['family'] == fam]
                fsm = scene_means(f_rows, metric)
                out['family'].setdefault(fam, {})[metric] = {m: float(np.nanmean([v for (mm, s), v in fsm.items() if mm == m])) for m in methods}
            for st in [s['name'] for s in conf['settings']]:
                vals = {m: [r[metric] for r in d_rows if r['setting'] == st and r['method'] == m] for m in methods}
                out['setting'].setdefault(st, {})[metric] = {m: float(np.nanmean(v)) if v else float('nan') for m, v in vals.items()}
        sm = scene_means(d_rows, 'iou')
        scenes = sorted({s for (m, s) in sm})
        pvals = {}
        for m in methods[1:]:
            diff = np.array([sm[(m, s)] - sm[(methods[0], s)] for s in scenes if (m, s) in sm and (methods[0], s) in sm])
            p = float(wilcoxon(diff).pvalue) if len(diff) > 5 and np.any(diff != 0) else float('nan')
            pvals[m] = p
            out['paired_vs_legacy'][m] = {'n': len(diff), 'mean_diff': bench_lib.bootstrap_ci(diff), 'p': p}
        # holm correction over the comparisons with the original method
        finite = sorted((p, m) for m, p in pvals.items() if np.isfinite(p))
        running = 0.0
        for i, (p, m) in enumerate(finite):
            running = max(running, min(1.0, p * (len(finite) - i)))
            out['paired_vs_legacy'][m]['p_holm'] = running
        summary['domains'][domain] = out
    return summary

def plot(rows, summary, conf, out_dir):
    plt = bench_lib.plt()
    methods = [m['name'] for m in conf['methods']]
    labels = [summary['methods'][m] for m in methods]
    colors = plt.cm.tab10(np.arange(len(methods)))
    figs = []
    for domain, d in summary['domains'].items():
        fams = list(d['family'].keys())
        fig, axes = plt.subplots(1, 3, figsize=(16, 4.6))
        for ax, metric, title in zip(axes, ['iou', 'volume_iou', 'height_mae'], ['footprint IoU', '3D volume IoU', 'height MAE on detected cells [m]']):
            width = 0.8 / len(methods)
            for i, m in enumerate(methods):
                vals = [d['family'][f][metric][m] for f in fams]
                ax.bar(np.arange(len(fams)) + i * width, vals, width, color=colors[i], label=labels[i])
            ax.set_xticks(np.arange(len(fams)) + 0.4 - width / 2)
            ax.set_xticklabels(fams)
            ax.set_title(title)
            ax.grid(axis='y', alpha=0.3)
        axes[0].legend(fontsize=8, loc='lower left')
        fig.suptitle(f'{domain} scenes: mean over settings, per family')
        fig.tight_layout()
        fname = os.path.join(out_dir, f'{domain}_family.png')
        fig.savefig(fname, dpi=110)
        plt.close(fig)
        figs.append(fname)

        settings = [s['name'] for s in conf['settings']]
        fig, axes = plt.subplots(1, 2, figsize=(14, 4.6))
        for ax, metric, title in zip(axes, ['iou', 'boundary_f1'], ['footprint IoU', 'boundary F1 (1 m)']):
            for i, m in enumerate(methods):
                ax.plot(settings, [d['setting'][s][metric][m] for s in settings], 'o-', color=colors[i], label=labels[i])
            ax.set_title(title + ' by setting')
            ax.grid(alpha=0.3)
            ax.tick_params(axis='x', rotation=20)
        axes[0].legend(fontsize=8)
        fig.tight_layout()
        fname = os.path.join(out_dir, f'{domain}_robustness.png')
        fig.savefig(fname, dpi=110)
        plt.close(fig)
        figs.append(fname)

        fig, axes = plt.subplots(1, 2, figsize=(14, 4.2))
        overall = d['overall']
        for ax, metric, title in zip(axes, ['iou', 'seconds_geo'], ['footprint IoU, 95% bootstrap CI', 'dtm_to_geo seconds per scene']):
            means = [overall[metric][m][0] for m in methods]
            err = np.array([[overall[metric][m][0] - overall[metric][m][1], overall[metric][m][2] - overall[metric][m][0]] for m in methods]).T
            ax.barh(labels, means, xerr=err, color=colors, capsize=3)
            ax.invert_yaxis()
            ax.set_title(title)
            ax.grid(axis='x', alpha=0.3)
        fig.tight_layout()
        fname = os.path.join(out_dir, f'{domain}_overall.png')
        fig.savefig(fname, dpi=110)
        plt.close(fig)
        figs.append(fname)
    return figs

def plot_example(conf, out_dir):
    # one hilly scene, clean: truth against the original and the last method
    plt = bench_lib.plt()
    fam = next((f for f in conf['families'] if f['name'] == conf.get('example_family', 'hilly')), conf['families'][0])
    seed = conf['scene']['seed_offset']
    sc = conf['scene']
    scene = outdoor_scene.make_scene(fam, seed, sc['extent'], sc['grid'])
    points, cls = outdoor_scene.sample_points(scene, sc['density'], sc['noise'], np.random.default_rng(seed))
    workdir = os.path.join(conf['work_dir'], 'example')
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir)
    las = outdoor_scene.write_las(os.path.join(workdir, 'scan.las'), points, cls, sc['origin'], sc.get('epsg'))
    origin = (sc['origin'][0], sc['origin'][1] + sc['extent'])
    init_worker(conf)
    shown = [conf['methods'][0], conf['methods'][-1]]
    conf_small = dict(conf, methods=shown)
    init_worker(conf_small)
    run_methods(workdir, las, scene['truth'], origin, sc['grid'], {})
    fig, axes = plt.subplots(1, 3, figsize=(15, 5))
    axes[0].imshow(scene['truth']['roof'], cmap='terrain')
    axes[0].contour(scene['truth']['mask'], [0.5], colors='k', linewidths=0.8)
    axes[0].set_title(f"{fam['name']} scene: elevation and true footprints")
    for ax, m in zip(axes[1:], shown):
        buildings = read_buildings(os.path.join(workdir, m['name'], 'dtm_to_geo_' + conf['dtm_to_geo_common']['output_dataset']))
        ids, base, top = rasterize(buildings, origin, scene['truth']['ids'].shape, sc['grid'])
        view = np.zeros(ids.shape + (3,))
        view[scene['truth']['mask'] & (ids > 0)] = [0.2, 0.6, 0.2]
        view[~scene['truth']['mask'] & (ids > 0)] = [0.85, 0.2, 0.2]
        view[scene['truth']['mask'] & (ids == 0)] = [0.2, 0.3, 0.85]
        s = score(buildings, scene['truth'], origin, sc['grid'])
        ax.imshow(view)
        ax.set_title(f"{m['label']}\nIoU {s['iou']:.3f}  green hit, red false, blue missed", fontsize=9)
    for ax in axes:
        ax.set_xticks([])
        ax.set_yticks([])
    fig.tight_layout()
    fname = os.path.join(out_dir, 'example_scene.png')
    fig.savefig(fname, dpi=110)
    plt.close(fig)
    init_worker(conf)
    shutil.rmtree(workdir, ignore_errors=True)
    return fname

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bench_outdoor.json'))
    parser.add_argument('--seeds', type=int, default=None)	# overrides scene.seeds, for a quick run
    parser.add_argument('--workers', type=int, default=None)
    parser.add_argument('--keep_work', action='store_true')
    args = parser.parse_args()

    conf = bench_lib.load_config(args.config)
    if args.seeds:
        conf['scene']['seeds'] = args.seeds
    out_dir = resolve(conf['output_dir'])
    os.makedirs(out_dir, exist_ok=True)
    conf['work_dir'] = os.path.join(out_dir, 'work')
    conf['keep_work'] = args.keep_work
    init_worker(conf)

    jobs = []
    for fam in conf['families']:
        for k in range(conf['scene']['seeds']):
            for st in conf['settings']:
                jobs.append((synthetic_job, (fam, conf['scene']['seed_offset'] + k, st)))
    for ext in conf.get('external_scenes', []):
        if not os.path.isfile(resolve(ext['points'])) or not os.path.isfile(resolve(ext['reference'])):
            print(f"external scene {ext['name']}: data not found, skipped")
            continue
        for st in conf['settings']:
            jobs.append((external_job, (ext, st)))

    t0 = time.time()
    rows = []
    with Pool(args.workers or conf.get('workers', 4), initializer=init_worker, initargs=(conf,)) as pool:
        for i, result in enumerate(pool.imap_unordered(run_job, jobs)):
            rows += result
            print(f'{i + 1}/{len(jobs)} jobs, {time.time() - t0:.0f} s', flush=True)

    bench_lib.write_csv(os.path.join(out_dir, 'runs.csv'), rows)
    summary = summarize(rows, conf)
    summary['jobs'] = len(jobs)
    summary['runs'] = len(rows)
    summary['seconds'] = round(time.time() - t0, 1)
    summary['figures'] = plot(rows, summary, conf, out_dir) + [plot_example(conf, out_dir)]
    with open(os.path.join(out_dir, 'summary.json'), 'w') as f:
        json.dump(summary, f, indent=1)
    shutil.rmtree(conf['work_dir'], ignore_errors=True)
    print('summary: ', os.path.join(out_dir, 'summary.json'))

if __name__ == '__main__':
    main()
