# title: scan to BIM job server
# author: taewook kang
# version: 1.0.0
# email: laputa99999@gmail.com
# date: 2027.1
# desc: http api over pipeline/app.py. a job is one point cloud, one SBDL (uploaded, a sample under input/ or
#       written by sbdl_gen from a request) and the pipeline to run. jobs wait in a queue and run one per worker
#       as their own app.py process, so a crashing stage cannot take the server down.
#       every job keeps its files in <jobs_path>/<id>/: input/, output/, the SBDL, run.log and job.json.
#       job.json has the state, the stage exit codes and times from pipeline_log.json. server_log.jsonl
#       has one line per job event.
# usage: python server/server.py [--config server/server_config.json] [--host 0.0.0.0] [--port 8700]
#        curl -F file=@room.pcd -F sample=conference_room1 -F pipeline=pipeline.indoor_rule localhost:8700/jobs

import os, sys, re, json, time, uuid, glob, shutil, signal, secrets, argparse, threading, subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Depends, Request
from fastapi.responses import FileResponse, PlainTextResponse

MODULE_PATH = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(MODULE_PATH)
sys.path.insert(0, os.path.join(ROOT, 'sbdl_gen'))
VERSION = '1.0.0'
FINISHED = ('done', 'failed', 'cancelled')

def resolve(path):
    # relative paths in the config are taken from the repository root, as in pipeline/config.json
    path = os.path.expanduser(path)
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(ROOT, path))

def load_conf(fname, overrides=None):
    with open(resolve(fname)) as f:
        conf = json.load(f)
    conf.update({k: v for k, v in (overrides or {}).items() if v is not None})
    return conf

def safe_name(fname):
    name = re.sub(r'[^A-Za-z0-9._-]', '_', os.path.basename(fname or '')).lstrip('.')
    return name or 'input'

def pipeline_keys(sbdl):
    return [k for k, v in sbdl.items() if k.startswith('pipeline.') and isinstance(v, list)]

def stage_types(sbdl, key):
    return [st.get('type') for st in sbdl[key] if isinstance(st, dict)]

class job_store:
    def __init__(self, conf):
        self.conf = conf
        self.path = resolve(conf['jobs_path'])
        os.makedirs(self.path, exist_ok=True)
        with open(resolve(conf['pipeline_config'])) as f:
            self.data_ext = [e.lower() for e in json.load(f).get('data_ext', ['.las', '.laz', '.pcd'])]
        self.jobs, self.procs = {}, {}
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=int(conf.get('workers', 1)))
        self.sbdl_gen, self.catalog = None, None
        self.recover()

    def job_dir(self, job_id):
        return os.path.join(self.path, job_id)

    def save(self, job):
        fname = os.path.join(self.job_dir(job['id']), 'job.json')
        with open(fname + '.tmp', 'w') as f:
            json.dump(job, f, indent=1, ensure_ascii=False)
        os.replace(fname + '.tmp', fname)

    def event(self, job, name, **extra):
        record = dict(time=round(time.time(), 2), job=job['id'], event=name, status=job['status'], **extra)
        with self.lock, open(os.path.join(self.path, 'server_log.jsonl'), 'a') as f:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')

    def update(self, job, **values):
        with self.lock:
            job.update(values)
        self.save(job)

    def recover(self):
        # a job that was running when the server stopped has no process any more; queued ones run again
        for fname in sorted(glob.glob(os.path.join(self.path, '*', 'job.json'))):
            try:
                with open(fname) as f:
                    job = json.load(f)
            except (OSError, ValueError):
                continue
            self.jobs[job['id']] = job
            if job['status'] == 'running':
                self.update(job, status='failed', error='server stopped while the job was running', finished=time.time())
            elif job['status'] == 'queued':
                self.pool.submit(self.run, job['id'])

    def load_sbdl_gen(self):
        with self.lock:
            if self.sbdl_gen is None:
                import sbdl_gen
                gen_conf = sbdl_gen.load_conf(resolve(self.conf['sbdl_gen_config']), {})
                self.catalog = sbdl_gen.build_catalog(ROOT, gen_conf.get('doc', 'doc/sbdl.md'))
                self.examples = sbdl_gen.load_examples(gen_conf.get('examples', 'input/*/*_scan_to_bim.json'))
                self.gen_conf, self.sbdl_gen = gen_conf, sbdl_gen
        return self.sbdl_gen

    def generate_sbdl(self, request, name='generated', model=None):
        gen = self.load_sbdl_gen()
        conf = dict(self.gen_conf, **({'model': model} if model else {}))
        t0 = time.time()
        sbdl, valid, attempts = gen.generate(request, conf, self.catalog, self.examples, name)
        return {'sbdl': sbdl, 'valid': valid, 'attempts': attempts, 'model': conf['model'],
                'seconds': round(time.time() - t0, 2)}

    def validate_sbdl(self, sbdl):
        gen = self.load_sbdl_gen()
        return gen.validate(sbdl, self.catalog)

    def samples(self):
        result = {}
        for fname in sorted(glob.glob(resolve(self.conf['samples']))):
            try:
                with open(fname) as f:
                    sbdl = json.load(f)
            except (OSError, ValueError):
                continue
            name = os.path.basename(os.path.dirname(fname))
            result[name] = {'file': os.path.relpath(fname, ROOT),
                            'pipelines': {k: stage_types(sbdl, k) for k in pipeline_keys(sbdl)}}
        return result

    def create(self, upload, sbdl=None, sample=None, request=None, pipeline=None, model=None):
        given = [x for x in (sbdl, sample, request) if x]
        if len(given) != 1:
            raise HTTPException(400, 'give one of sbdl, sample or request')
        name = safe_name(upload.filename)
        stem, ext = os.path.splitext(name)
        if ext.lower() not in self.data_ext:
            raise HTTPException(400, f'input extension {ext} is not one of {self.data_ext}')
        if sample:
            samples = self.samples()
            if sample not in samples:
                raise HTTPException(404, f'no sample {sample}. samples: {sorted(samples)}')
            with open(os.path.join(ROOT, samples[sample]['file'])) as f:
                sbdl = json.load(f)
        if sbdl is not None:
            keys = pipeline_keys(sbdl)
            if not keys:
                raise HTTPException(400, 'the SBDL has no pipeline.<name> list')
            pipeline = self.pick_pipeline(keys, pipeline)

        job_id = uuid.uuid4().hex[:12]
        jdir = self.job_dir(job_id)
        os.makedirs(os.path.join(jdir, 'input'))
        os.makedirs(os.path.join(jdir, 'output'))
        input_file = os.path.join(jdir, 'input', name)
        size, limit = 0, float(self.conf.get('max_upload_mb', 4096)) * 1024 * 1024
        with open(input_file, 'wb') as f:
            while chunk := upload.file.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    f.close()
                    shutil.rmtree(jdir, ignore_errors=True)
                    raise HTTPException(413, f'upload larger than {self.conf.get("max_upload_mb")} MB')
                f.write(chunk)
        sbdl_file = os.path.join(jdir, stem + '_scan_to_bim.json')
        if sbdl is not None:
            with open(sbdl_file, 'w') as f:
                json.dump(sbdl, f, indent=4)
        job = {'id': job_id, 'status': 'queued', 'created': time.time(), 'started': None, 'finished': None,
               'input': name, 'input_bytes': size, 'sbdl': os.path.basename(sbdl_file),
               'source': 'sample ' + sample if sample else ('request' if request else 'upload'),
               'request': request, 'model': model, 'pipeline': pipeline, 'stages': [], 'error': None}
        with self.lock:
            self.jobs[job_id] = job
        self.save(job)
        self.event(job, 'queued', input_bytes=size)
        self.pool.submit(self.run, job_id)
        return job

    def pick_pipeline(self, keys, pipeline):
        # several pipelines are given comma separated and run in that order
        if pipeline:
            names = [n.strip() for n in pipeline.split(',') if n.strip()]
            missing = [n for n in names if n not in keys]
            if missing or not names:
                raise HTTPException(400, f'no {", ".join(missing) or pipeline} in the SBDL. pipelines: {keys}')
            return ','.join(names)
        if len(keys) > 1:
            raise HTTPException(400, f'the SBDL has {len(keys)} pipelines, choose one with pipeline: {keys}')
        return keys[0]

    def run(self, job_id):
        job = self.jobs[job_id]
        if job['status'] != 'queued':
            return
        jdir = self.job_dir(job_id)
        self.update(job, status='running', started=time.time())
        self.event(job, 'started', waited=round(job['started'] - job['created'], 2))
        log = open(os.path.join(jdir, 'run.log'), 'a')
        try:
            sbdl_file = os.path.join(jdir, job['sbdl'])
            if job['request']:
                log.write('* sbdl_gen: ' + job['request'] + '\n')
                log.flush()
                gen = self.generate_sbdl(job['request'], os.path.splitext(job['input'])[0], job.get('model'))
                with open(os.path.join(jdir, 'sbdl_gen_log.json'), 'w') as f:
                    json.dump({k: v for k, v in gen.items() if k != 'sbdl'}, f, indent=1, ensure_ascii=False)
                if gen['sbdl'] is None or not gen['valid']:
                    errors = gen['attempts'][-1]['errors'] if gen['attempts'] else ['no answer']
                    raise RuntimeError('sbdl_gen gave no valid SBDL: ' + '; '.join(errors))
                with open(sbdl_file, 'w') as f:
                    json.dump(gen['sbdl'], f, indent=4)
                self.update(job, pipeline=self.pick_pipeline(pipeline_keys(gen['sbdl']), job['pipeline']),
                            sbdl_gen_seconds=gen['seconds'])
            if self.jobs[job_id]['status'] == 'cancelled':
                return
            env = dict(os.environ, **{k: str(v) for k, v in self.conf.get('env', {}).items()})
            env['PYTHONUNBUFFERED'] = '1'
            deadline = time.time() + float(self.conf.get('job_timeout', 7200))
            stages, code, error = [], 0, None
            # one app.py run per pipeline in the order given, since a later pipeline may read what an earlier wrote
            for name in job['pipeline'].split(','):
                cmd = [self.conf.get('python') or sys.executable, os.path.join(ROOT, 'pipeline', 'app.py'),
                       '--config', resolve(self.conf['pipeline_config']),
                       '--pipeline', sbdl_file,
                       '--stage', '^' + re.escape(name) + '$',
                       '--input_path', os.path.join(jdir, 'input', job['input']),
                       '--output_path', os.path.join(jdir, 'output') + '/']
                proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env,
                                        start_new_session=True)	# a cancel kills the stages as well
                with self.lock:
                    self.procs[job_id] = proc
                try:
                    code = proc.wait(timeout=max(deadline - time.time(), 1))
                    error = None if code == 0 else f'app.py exit code {code} in {name}'
                except subprocess.TimeoutExpired:
                    self.kill(proc)
                    code, error = -1, f'timeout after {self.conf.get("job_timeout")} s in {name}'
                finally:
                    with self.lock:
                        self.procs.pop(job_id, None)
                if self.jobs[job_id]['status'] == 'cancelled':
                    return
                stages += [dict(s, pipeline=name) for s in self.read_stages(job)]
                self.update(job, stages=stages)
                if error is None and any(s['return_code'] != 0 for s in stages):
                    error = 'a stage failed in ' + name
                if error is not None:
                    break
            self.update(job, status='done' if error is None else 'failed', error=error, stages=stages,
                        return_code=code)
        except Exception as e:
            self.update(job, status='failed', error=str(e))
        finally:
            log.close()
            if job['status'] != 'cancelled' or job['finished'] is None:
                self.update(job, finished=time.time())
            self.update(job, seconds=round(job['finished'] - job['started'], 2))
            self.event(job, 'finished', seconds=job['seconds'], error=job['error'],
                       stages=[(s['stage'], s['return_code'], s['seconds']) for s in job['stages']])

    def read_stages(self, job):
        fname = os.path.join(self.job_dir(job['id']), 'output', os.path.splitext(job['input'])[0], 'pipeline_log.json')
        try:
            with open(fname) as f:
                log = json.load(f)
        except (OSError, ValueError):
            return []
        return [s for p in log.get('pipelines', []) for s in p.get('stages', [])]

    def kill(self, proc):
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def cancel(self, job_id):
        job = self.get(job_id)
        if job['status'] in FINISHED:
            return job
        self.update(job, status='cancelled', error='cancelled', finished=time.time())
        with self.lock:
            proc = self.procs.get(job_id)
        if proc is not None:
            self.kill(proc)
            with self.lock:
                self.procs.pop(job_id, None)
        self.event(job, 'cancelled')
        return job

    def delete(self, job_id):
        job = self.cancel(job_id)
        with self.lock:
            running = job_id in self.procs
        if running:
            raise HTTPException(409, 'the job is still stopping, try again')
        shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
        with self.lock:
            self.jobs.pop(job_id, None)
        return {'id': job_id, 'deleted': True}

    def get(self, job_id):
        job = self.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, 'no job ' + job_id)
        return job

    def output_path(self, job_id):
        return os.path.join(self.job_dir(job_id), 'output')

    def files(self, job_id):
        self.get(job_id)
        out = self.output_path(job_id)
        result = []
        for dirpath, _, fnames in os.walk(out):
            for fname in sorted(fnames):
                full = os.path.join(dirpath, fname)
                result.append({'path': os.path.relpath(full, out), 'bytes': os.path.getsize(full)})
        return sorted(result, key=lambda r: r['path'])

    def file_path(self, job_id, path):
        self.get(job_id)
        out = os.path.realpath(self.output_path(job_id))
        full = os.path.realpath(os.path.join(out, path))
        if not full.startswith(out + os.sep) or not os.path.isfile(full):
            raise HTTPException(404, 'no file ' + path)
        return full

    def archive(self, job_id):
        job = self.get(job_id)
        if job['status'] not in FINISHED:
            raise HTTPException(409, 'the job is ' + job['status'])
        base = os.path.join(self.job_dir(job_id), 'result')
        if not os.path.isfile(base + '.zip'):
            shutil.make_archive(base, 'zip', self.output_path(job_id))
        return base + '.zip'

    def summary(self):
        with self.lock:
            jobs = list(self.jobs.values())
        count = {s: sum(j['status'] == s for j in jobs) for s in ('queued', 'running') + FINISHED}
        done = [j['seconds'] for j in jobs if j['status'] == 'done' and j.get('seconds') is not None]
        return {'status': 'ok', 'version': VERSION, 'workers': int(self.conf.get('workers', 1)), 'jobs': count,
                'mean_job_seconds': round(sum(done) / len(done), 2) if done else None}

def create_app(conf):
    store = job_store(conf)
    app = FastAPI(title='scan to BIM pipeline', version=VERSION)
    app.state.store = store
    key_env = conf.get('api_key_env', '')

    def check_key(request: Request):
        # no key in the environment keeps the server open, which is meant for a local machine only
        key = os.environ.get(key_env) if key_env else None
        if not key:
            return
        given = request.headers.get('x-api-key') or request.headers.get('authorization', '').removeprefix('Bearer ').strip()
        if not secrets.compare_digest(given.encode(), key.encode()):
            raise HTTPException(401, 'api key missing or wrong')

    auth = [Depends(check_key)]

    @app.get('/health')
    def health():
        return store.summary()

    @app.get('/pipelines', dependencies=auth)
    def pipelines():
        return store.samples()

    @app.post('/sbdl', dependencies=auth)
    def sbdl(request: str = Form(...), name: str = Form('generated'), model: Optional[str] = Form(None)):
        return store.generate_sbdl(request, name, model)

    @app.post('/sbdl/validate', dependencies=auth)
    def sbdl_validate(sbdl: UploadFile = File(...)):
        try:
            errors = store.validate_sbdl(json.load(sbdl.file))
        except ValueError as e:
            errors = ['not valid JSON: ' + str(e)]
        return {'valid': not errors, 'errors': errors}

    @app.post('/jobs', dependencies=auth, status_code=201)
    def create_job(file: UploadFile = File(...), sbdl: Optional[UploadFile] = File(None),
                   sample: Optional[str] = Form(None), request: Optional[str] = Form(None),
                   pipeline: Optional[str] = Form(None), model: Optional[str] = Form(None)):
        sbdl_data = None
        if sbdl is not None and sbdl.filename:
            try:
                sbdl_data = json.load(sbdl.file)
            except ValueError as e:
                raise HTTPException(400, 'the SBDL is not valid JSON: ' + str(e))
        return store.create(file, sbdl_data, sample or None, request or None, pipeline or None, model or None)

    @app.get('/jobs', dependencies=auth)
    def list_jobs(status: Optional[str] = None):
        with store.lock:
            jobs = list(store.jobs.values())
        return sorted([j for j in jobs if not status or j['status'] == status], key=lambda j: j['created'])

    @app.get('/jobs/{job_id}', dependencies=auth)
    def get_job(job_id: str):
        return store.get(job_id)

    @app.get('/jobs/{job_id}/log', dependencies=auth, response_class=PlainTextResponse)
    def job_log(job_id: str, tail: int = 200):
        store.get(job_id)
        try:
            with open(os.path.join(store.job_dir(job_id), 'run.log'), errors='replace') as f:
                return ''.join(f.readlines()[-tail:])
        except OSError:
            return ''

    @app.get('/jobs/{job_id}/files', dependencies=auth)
    def job_files(job_id: str):
        return store.files(job_id)

    @app.get('/jobs/{job_id}/files/{path:path}', dependencies=auth)
    def job_file(job_id: str, path: str):
        return FileResponse(store.file_path(job_id, path), filename=os.path.basename(path))

    @app.get('/jobs/{job_id}/archive', dependencies=auth)
    def job_archive(job_id: str):
        return FileResponse(store.archive(job_id), filename=f'{job_id}.zip')

    @app.post('/jobs/{job_id}/cancel', dependencies=auth)
    def cancel_job(job_id: str):
        return store.cancel(job_id)

    @app.delete('/jobs/{job_id}', dependencies=auth)
    def delete_job(job_id: str):
        return store.delete(job_id)

    return app

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=str, default=os.path.join(MODULE_PATH, 'server_config.json'))
    parser.add_argument('--host', type=str, default=None)
    parser.add_argument('--port', type=int, default=None)
    parser.add_argument('--workers', type=int, default=None)	# jobs at the same time
    args = parser.parse_args()

    conf = load_conf(args.config, {'host': args.host, 'port': args.port, 'workers': args.workers})
    import uvicorn
    uvicorn.run(create_app(conf), host=conf.get('host', '127.0.0.1'), port=int(conf.get('port', 8700)))

if __name__ == '__main__':
    main()
