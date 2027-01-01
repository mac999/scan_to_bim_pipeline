# title: serving benchmark
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: 1. pcd_to_seg_ml with PointEdgeSegNet started for every room against pesn_server.py that keeps the
#          checkpoint loaded: stage time, inference time and label agreement on the S3DIS rooms.
#       2. the job server with 1, 2, 4 workers and a burst of indoor jobs: throughput, queue wait and run time,
#          against the same pipeline run by pipeline/app.py directly.
#       3. point label and indoor jobs through the job server, with pesn started per job or the pesn server.
#       writes runs.csv, jobs.csv, summary.json and figures to output_dir.
# usage: python benchmark/bench_serving.py [--config benchmark/bench_serving.json] [--parts pesn jobs ml]
#        PESN_ROOT and PESN_PYTHON come from the environment or the config

import os, sys, json, time, shutil, argparse, subprocess
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_lib
from bench_lib import resolve
import bench_indoor

def wait_health(url, proc, timeout=300):
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f'{url} exited with {proc.returncode}')
        try:
            return httpx.get(url + '/health', timeout=5).json()
        except httpx.HTTPError:
            time.sleep(1)
    raise RuntimeError(f'{url} did not answer in {timeout} s')

def stop(proc):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()

def pesn_env(conf):
    env = dict(os.environ, **{k: resolve(v) if k == 'PESN_ROOT' else v for k, v in conf['pesn']['env'].items() if v})
    env.pop('PESN_SERVER', None)
    return env

def start_pesn_server(conf, out_dir):
    if conf['pesn'].get('server_url'):
        return conf['pesn']['server_url'], None
    env = pesn_env(conf)
    python = env.get('PESN_PYTHON') or sys.executable
    url = f"http://127.0.0.1:{conf['pesn']['port']}"
    log = open(os.path.join(out_dir, 'pesn_server.out'), 'w')
    proc = subprocess.Popen([python, os.path.join(bench_lib.ROOT, 'pcd_to_seg_ml', 'pesn_server.py'),
                             '--model', conf['pesn']['model'], '--port', str(conf['pesn']['port']),
                             '--log', os.path.join(out_dir, 'pesn_server_log.jsonl')],
                            stdout=log, stderr=subprocess.STDOUT, env=env)
    t0 = time.time()
    info = wait_health(url, proc)
    info['start_seconds'] = round(time.time() - t0, 2)
    print('pesn server', url, info['device'], f"up in {info['start_seconds']} s", flush=True)
    return url, proc

def run_pesn(conf, out_dir, url):
    import laspy
    structure = bench_indoor.structure_of(conf)
    cache = resolve(conf['s3dis']['cache'])
    rooms = [r for r in conf['s3dis']['rooms'] if os.path.isfile(os.path.join(cache, r + '.npz'))]
    modes = {'process': pesn_env(conf), 'server': dict(pesn_env(conf), PESN_SERVER=url)}
    rows = []
    for i, room in enumerate(rooms):
        data = np.load(os.path.join(cache, room + '.npz'))
        room_dir = os.path.join(out_dir, 'pesn', room)
        os.makedirs(room_dir, exist_ok=True)
        infile = os.path.join(room_dir, 'room.las')
        bench_indoor.write_las(infile, data['xyz'].astype(np.float64), data['rgb'])
        labels = {}
        if i == 0:	# the first request of a fresh server also compiles the cuda kernels
            bench_lib.run_stage('pcd_to_seg_ml', infile, os.path.join(room_dir, 'warmup'), {'model': conf['pesn']['model']}, env=modes['server'])
        for mode, env in modes.items():
            output = os.path.join(room_dir, mode)
            seconds = bench_lib.run_stage('pcd_to_seg_ml', infile, output, {'model': conf['pesn']['model']}, env=env)
            labels[mode] = np.asarray(laspy.read(output + '.las').classification, np.int64)
            log = bench_lib.read_log(output)
            s = bench_indoor.ml_point_scores(labels[mode], data['label'].astype(np.int64), len(conf['class_names']), structure)
            rows.append(dict(room=room, mode=mode, points=len(labels[mode]), stage_seconds=round(seconds, 2),
                             inference_seconds=log['files'][0]['seconds'], oa=s['oa'], miou=s['miou']))
        agree = float(np.mean(labels['process'] == labels['server']))
        for r in rows[-2:]:
            r['agreement'] = agree
        print(f"{room}: process {rows[-2]['stage_seconds']} s, server {rows[-1]['stage_seconds']} s, agreement {agree:.4f}", flush=True)
    return rows

class job_server:
    def __init__(self, conf, out_dir, workers, env, tag):
        self.url = f"http://127.0.0.1:{conf['jobs']['port']}"
        self.jobs_path = os.path.join(out_dir, 'jobs_' + tag)
        shutil.rmtree(self.jobs_path, ignore_errors=True)
        server_conf = bench_lib.load_config(os.path.join(bench_lib.ROOT, 'server', 'server_config.json'))
        server_conf.update(jobs_path=self.jobs_path, workers=workers, port=conf['jobs']['port'], env=env, python=sys.executable)
        fname = os.path.join(out_dir, f'server_config_{tag}.json')
        with open(fname, 'w') as f:
            json.dump(server_conf, f, indent=1)
        self.log = open(os.path.join(out_dir, f'server_{tag}.out'), 'w')
        self.proc = subprocess.Popen([sys.executable, os.path.join(bench_lib.ROOT, 'server', 'server.py'), '--config', fname],
                                     stdout=self.log, stderr=subprocess.STDOUT, env=dict(os.environ, SCAN2BIM_API_KEY=''))
        wait_health(self.url, self.proc)

    def burst(self, input_file, sample, pipeline, count):
        import httpx
        t0 = time.time()
        ids = []
        for _ in range(count):
            with open(input_file, 'rb') as f:
                r = httpx.post(self.url + '/jobs', files={'file': (os.path.basename(input_file), f)},
                               data={'sample': sample, 'pipeline': pipeline}, timeout=600)
            r.raise_for_status()
            ids.append(r.json()['id'])
        submitted = time.time() - t0
        while True:
            jobs = [httpx.get(f'{self.url}/jobs/{i}', timeout=30).json() for i in ids]
            if all(j['status'] in ('done', 'failed', 'cancelled') for j in jobs):
                break
            time.sleep(1)
        makespan = max(j['finished'] for j in jobs) - min(j['created'] for j in jobs)
        return jobs, makespan, submitted

    def close(self):
        stop(self.proc)
        self.log.close()

def cli_seconds(conf, out_dir, pipeline):
    jc = conf['jobs']
    sbdl = os.path.join(bench_lib.ROOT, 'input', jc['sample'], jc['sample'] + '_scan_to_bim.json')
    out = os.path.join(out_dir, 'cli') + '/'
    t0 = time.time()
    ret = subprocess.run([sys.executable, os.path.join(bench_lib.ROOT, 'pipeline', 'app.py'), '--pipeline', sbdl,
                          '--stage', '^' + pipeline + '$', '--input_path', resolve(jc['input']), '--output_path', out],
                         capture_output=True, text=True)
    if ret.returncode != 0:
        raise RuntimeError('app.py failed: ' + ret.stdout[-2000:])
    return time.time() - t0

def job_rows(jobs, **extra):
    rows = []
    for j in jobs:
        row = dict(extra, job=j['id'], status=j['status'], wait_seconds=round(j['started'] - j['created'], 2),
                   run_seconds=j.get('seconds'), latency_seconds=round(j['finished'] - j['created'], 2))
        for s in j['stages']:
            row[s['stage'] + '_seconds'] = row.get(s['stage'] + '_seconds', 0) + s['seconds']
        rows.append(row)
    return rows

def run_jobs(conf, out_dir, url):
    jc = conf['jobs']
    rows, summary = [], {}
    cli = cli_seconds(conf, out_dir, jc['pipeline'])
    summary['cli_seconds'] = round(cli, 2)
    print(f"app.py directly: {cli:.1f} s", flush=True)
    for workers in jc['workers']:
        server = job_server(conf, out_dir, workers, {}, f'workers_{workers}')
        try:
            jobs, makespan, submitted = server.burst(resolve(jc['input']), jc['sample'], jc['pipeline'], jc['count'])
        finally:
            server.close()
        rows += job_rows(jobs, part='jobs', workers=workers)
        run = [j['seconds'] for j in jobs]
        summary[f'workers_{workers}'] = {'jobs': len(jobs), 'done': sum(j['status'] == 'done' for j in jobs),
                                         'makespan': round(makespan, 2), 'jobs_per_minute': round(60 * len(jobs) / makespan, 2),
                                         'mean_run_seconds': round(float(np.mean(run)), 2),
                                         'mean_wait_seconds': round(float(np.mean([r['wait_seconds'] for r in rows[-len(jobs):]])), 2),
                                         'submit_seconds': round(submitted, 2)}
        print(f'workers {workers}:', summary[f'workers_{workers}'], flush=True)

    ml_summary = {}
    if jc.get('ml_pipeline') and url:
        for mode, env in (('process', {k: v for k, v in pesn_env(conf).items() if k.startswith('PESN_')}),
                          ('server', {'PESN_SERVER': url})):
            server = job_server(conf, out_dir, 1, env, 'ml_' + mode)
            try:
                jobs, makespan, _ = server.burst(resolve(jc['input']), jc['sample'], jc['ml_pipeline'], jc['ml_count'])
            finally:
                server.close()
            rows += job_rows(jobs, part='ml', mode=mode, workers=1)
            ml_summary[mode] = {'done': sum(j['status'] == 'done' for j in jobs), 'makespan': round(makespan, 2),
                                'mean_run_seconds': round(float(np.mean([j['seconds'] for j in jobs])), 2),
                                'mean_pcd_to_seg_ml_seconds': round(float(np.mean([sum(s['seconds'] for s in j['stages'] if s['stage'] == 'pcd_to_seg_ml') for j in jobs])), 2)}
            print(f'ml jobs, pesn {mode}:', ml_summary[mode], flush=True)
    summary['ml'] = ml_summary
    return rows, summary

def plot(pesn_rows, job_rows_, summary, out_dir):
    plt = bench_lib.plt()
    figures = []
    if pesn_rows:
        fig, axes = plt.subplots(1, 2, figsize=(15, 4.8))
        rooms = sorted({r['room'] for r in pesn_rows}, key=lambda n: next(r['points'] for r in pesn_rows if r['room'] == n))
        x = np.arange(len(rooms))
        for i, (mode, color) in enumerate((('process', 'tab:gray'), ('server', 'tab:blue'))):
            sec = [next(r['stage_seconds'] for r in pesn_rows if r['room'] == n and r['mode'] == mode) for n in rooms]
            axes[0].bar(x + (i - 0.5) * 0.4, sec, 0.4, color=color, label=f"pesn {mode} (mean {np.mean(sec):.1f} s)")
        axes[0].set_xticks(x)
        axes[0].set_xticklabels(rooms, rotation=45, ha='right', fontsize=8)
        axes[0].set_ylabel('pcd_to_seg_ml seconds')
        axes[0].set_title('pcd_to_seg_ml per room, rooms sorted by point count')
        axes[0].legend(fontsize=8)
        axes[0].grid(axis='y', alpha=0.3)
        for mode, color in (('process', 'tab:gray'), ('server', 'tab:blue')):
            rs = [r for r in pesn_rows if r['mode'] == mode]
            axes[1].scatter([r['points'] / 1000 for r in rs], [r['inference_seconds'] for r in rs], color=color, label=f'inference, {mode}')
            axes[1].scatter([r['points'] / 1000 for r in rs], [r['stage_seconds'] for r in rs], color=color, marker='x', label=f'whole stage, {mode}')
        axes[1].set_xlabel('points, thousands')
        axes[1].set_ylabel('seconds')
        p = summary['pesn']
        axes[1].set_title(f"labels equal in {100 * p['agreement']:.2f} % of the points, OA {p['oa_process']:.3f} / {p['oa_server']:.3f}")
        axes[1].legend(fontsize=8)
        axes[1].grid(alpha=0.3)
        fig.tight_layout()
        figures.append(os.path.join(out_dir, 'serving_pesn.png'))
        fig.savefig(figures[-1], dpi=110)
        plt.close(fig)

    if job_rows_:
        js = summary['jobs']
        workers = [int(k.split('_')[1]) for k in js if k.startswith('workers_')]
        fig, axes = plt.subplots(1, 3, figsize=(17, 4.6))
        axes[0].bar([str(w) for w in workers], [js[f'workers_{w}']['jobs_per_minute'] for w in workers], color='tab:blue')
        axes[0].axhline(60 / js['cli_seconds'], color='k', ls='--', lw=1, label=f"app.py one after another ({js['cli_seconds']:.1f} s each)")
        axes[0].set_xlabel('workers')
        axes[0].set_ylabel('jobs per minute')
        axes[0].set_title(f"burst of {js[f'workers_{workers[0]}']['jobs']} indoor_rule jobs")
        axes[0].legend(fontsize=8)
        axes[0].grid(axis='y', alpha=0.3)
        wait = [js[f'workers_{w}']['mean_wait_seconds'] for w in workers]
        run = [js[f'workers_{w}']['mean_run_seconds'] for w in workers]
        axes[1].bar([str(w) for w in workers], wait, color='tab:orange', label='queue wait')
        axes[1].bar([str(w) for w in workers], run, bottom=wait, color='tab:blue', label='run')
        axes[1].set_xlabel('workers')
        axes[1].set_ylabel('seconds per job, mean')
        axes[1].set_title('latency from upload to result')
        axes[1].legend(fontsize=8)
        axes[1].grid(axis='y', alpha=0.3)
        ml = js.get('ml', {})
        if ml:
            ml_rows = [r for r in job_rows_ if r.get('part') == 'ml']
            stages = [k for k in ('pcd_to_seg_ml', 'pcd_to_seg', 'pcd_to_clean', 'seg_to_geo', 'geo_to_bim_indoor')]
            bottom = np.zeros(len(ml))
            for st in stages:
                vals = np.array([np.mean([r.get(st + '_seconds', 0) for r in ml_rows if r['mode'] == m]) for m in ml])
                axes[2].bar([f'pesn {m}' for m in ml], vals, bottom=bottom, label=st)
                bottom += vals
            axes[2].set_ylabel('seconds per job, mean')
            axes[2].set_title('pesn_local + indoor_ml jobs, 1 worker')
            axes[2].legend(fontsize=8)
            axes[2].grid(axis='y', alpha=0.3)
        else:
            axes[2].axis('off')
        fig.tight_layout()
        figures.append(os.path.join(out_dir, 'serving_jobs.png'))
        fig.savefig(figures[-1], dpi=110)
        plt.close(fig)
    return figures

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bench_serving.json'))
    parser.add_argument('--parts', nargs='*', default=['pesn', 'jobs', 'ml'])
    args = parser.parse_args()

    conf = bench_lib.load_config(args.config)
    out_dir = resolve(conf['output_dir'])
    os.makedirs(out_dir, exist_ok=True)
    if 'ml' not in args.parts:
        conf['jobs']['ml_pipeline'] = ''
    url, proc = (None, None)
    summary = {}
    pesn_rows, jrows = [], []
    try:
        if 'pesn' in args.parts or 'ml' in args.parts:
            url, proc = start_pesn_server(conf, out_dir)
        if 'pesn' in args.parts:
            pesn_rows = run_pesn(conf, out_dir, url)
            bench_lib.write_csv(os.path.join(out_dir, 'runs.csv'), pesn_rows)
            p = {m: [r for r in pesn_rows if r['mode'] == m] for m in ('process', 'server')}
            summary['pesn'] = {'rooms': len(p['server']),
                               'agreement': float(np.mean([r['agreement'] for r in p['server']])),
                               **{f'{k}_{m}': float(np.mean([r[k] for r in p[m]])) for m in p
                                  for k in ('stage_seconds', 'inference_seconds', 'oa', 'miou')}}
            summary['pesn']['speedup'] = summary['pesn']['stage_seconds_process'] / summary['pesn']['stage_seconds_server']
            print('pesn:', summary['pesn'], flush=True)
        if 'jobs' in args.parts:
            jrows, summary['jobs'] = run_jobs(conf, out_dir, url)
            bench_lib.write_csv(os.path.join(out_dir, 'jobs.csv'), jrows)
    finally:
        stop(proc)
    summary['figures'] = plot(pesn_rows, jrows, summary, out_dir)
    with open(os.path.join(out_dir, 'summary.json'), 'w') as f:
        json.dump(summary, f, indent=1)
    print('summary: ', os.path.join(out_dir, 'summary.json'))

if __name__ == '__main__':
    main()
