import os, sys, json, time, zipfile, io
import pytest
from conftest import ROOT, has_module, write_json

pytestmark = pytest.mark.skipif(not (has_module('fastapi') and has_module('httpx') and has_module('python_multipart')),
                                reason='fastapi, httpx or python-multipart not installed')
sys.path.insert(0, os.path.join(ROOT, 'server'))

STAGE_CODE = '''import sys, time, argparse
parser = argparse.ArgumentParser()
parser.add_argument('--input')
parser.add_argument('--output')
args, extra = parser.parse_known_args()
time.sleep(SLEEP)
with open(args.output + '.txt', 'w') as f:
    f.write(repr(sys.argv[1:]))
sys.exit(EXIT_CODE)
'''

def make_stage(bin_dir, name, exit_code=0, sleep=0):
    os.makedirs(bin_dir / name)
    (bin_dir / name / (name + '.py')).write_text(STAGE_CODE.replace('EXIT_CODE', str(exit_code)).replace('SLEEP', str(sleep)))

SBDL = {'pipeline.first': [{'type': 'stage_a', 'alpha': 0.1}, {'type': 'stage_b'}],
        'pipeline.second': [{'type': 'stage_fail'}]}

@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server
    bin_dir = tmp_path / 'bin_root'
    make_stage(bin_dir, 'stage_a')
    make_stage(bin_dir, 'stage_b')
    make_stage(bin_dir, 'stage_fail', exit_code=2)
    make_stage(bin_dir, 'stage_slow', sleep=30)
    pipeline_config = write_json(tmp_path / 'config.json', {
        'root_path': str(tmp_path) + '/', 'bin_path': str(bin_dir) + '/', 'lib_path': ROOT + '/lib/',
        'data_path': str(tmp_path) + '/', 'data_ext': ['.pcd', '.las']})
    os.makedirs(tmp_path / 'samples' / 'room')
    write_json(tmp_path / 'samples' / 'room' / 'room_scan_to_bim.json', SBDL)
    conf = {'jobs_path': str(tmp_path / 'jobs'), 'workers': 1, 'job_timeout': 60, 'max_upload_mb': 1,
            'pipeline_config': pipeline_config, 'samples': str(tmp_path / 'samples' / '*' / '*_scan_to_bim.json'),
            'sbdl_gen_config': 'sbdl_gen/sbdl_gen_config.json', 'api_key_env': 'TEST_SCAN2BIM_KEY', 'env': {}}
    monkeypatch.delenv('TEST_SCAN2BIM_KEY', raising=False)
    app = server.create_app(conf)
    with TestClient(app) as c:
        c.store = app.state.store
        c.conf = conf
        yield c
    app.state.store.pool.shutdown(wait=True, cancel_futures=True)

def submit(client, name='room.pcd', data=b'points', **form):
    files = {'file': (name, data)}
    if 'sbdl' in form:
        files['sbdl'] = ('x.json', json.dumps(form.pop('sbdl')))
    return client.post('/jobs', files=files, data=form)

def wait(client, job_id, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        job = client.get(f'/jobs/{job_id}').json()
        if job['status'] in ('done', 'failed', 'cancelled'):
            return job
        time.sleep(0.1)
    raise AssertionError('job did not finish: ' + json.dumps(job))

def test_job_runs_the_chosen_pipeline(client):
    r = submit(client, sbdl=SBDL, pipeline='pipeline.first')
    assert r.status_code == 201, r.text
    job = wait(client, r.json()['id'])
    assert job['status'] == 'done', job
    assert [(s['stage'], s['return_code']) for s in job['stages']] == [('stage_a', 0), ('stage_b', 0)]
    assert job['seconds'] >= 0

    paths = [f['path'] for f in client.get(f"/jobs/{job['id']}/files").json()]
    assert 'room/stage_a/stage_a.txt' in paths and 'room/pipeline_log.json' in paths
    assert not any('stage_fail' in p for p in paths)
    args = client.get(f"/jobs/{job['id']}/files/room/stage_a/stage_a.txt").text
    assert "'--alpha', '0.1'" in args
    archive = zipfile.ZipFile(io.BytesIO(client.get(f"/jobs/{job['id']}/archive").content))
    assert 'room/stage_b/stage_b.txt' in archive.namelist()

    with open(os.path.join(client.conf['jobs_path'], 'server_log.jsonl')) as f:
        events = [json.loads(line)['event'] for line in f if job['id'] in line]
    assert events == ['queued', 'started', 'finished']
    assert client.get('/health').json()['jobs']['done'] == 1

def test_failed_stage_fails_the_job(client):
    job = wait(client, submit(client, sbdl=SBDL, pipeline='pipeline.second').json()['id'])
    assert job['status'] == 'failed'
    assert job['stages'][0]['return_code'] == 2
    assert 'exit code 1' in job['error']

def test_several_pipelines_run_in_the_given_order(client):
    job = wait(client, submit(client, sbdl=SBDL, pipeline='pipeline.first, pipeline.second').json()['id'])
    assert [(s['pipeline'], s['stage']) for s in job['stages']] == [
        ('pipeline.first', 'stage_a'), ('pipeline.first', 'stage_b'), ('pipeline.second', 'stage_fail')]
    assert job['status'] == 'failed' and 'pipeline.second' in job['error']
    # a failed pipeline stops the ones after it
    job = wait(client, submit(client, sbdl=SBDL, pipeline='pipeline.second,pipeline.first').json()['id'])
    assert [s['stage'] for s in job['stages']] == ['stage_fail']

def test_sbdl_with_several_pipelines_needs_a_choice(client):
    r = submit(client, sbdl=SBDL)
    assert r.status_code == 400 and 'pipeline.first' in r.json()['detail']
    r = submit(client, sbdl=SBDL, pipeline='pipeline.third')
    assert r.status_code == 400

def test_sample_by_name(client):
    assert client.get('/pipelines').json()['room']['pipelines']['pipeline.first'] == ['stage_a', 'stage_b']
    job = wait(client, submit(client, sample='room', pipeline='pipeline.first').json()['id'])
    assert job['status'] == 'done' and job['source'] == 'sample room'
    assert submit(client, sample='none', pipeline='pipeline.first').status_code == 404

def test_bad_inputs_are_refused(client):
    assert submit(client, name='room.txt', sbdl=SBDL, pipeline='pipeline.first').status_code == 400
    assert submit(client, sbdl=SBDL, sample='room', pipeline='pipeline.first').status_code == 400
    assert submit(client, data=b'x' * (2 * 1024 * 1024), sbdl=SBDL, pipeline='pipeline.first').status_code == 413
    job = wait(client, submit(client, name='../../evil name.pcd', sbdl=SBDL, pipeline='pipeline.first').json()['id'])
    assert job['input'] == 'evil_name.pcd'
    assert client.get(f"/jobs/{job['id']}/files/../job.json").status_code == 404
    assert client.get(f"/jobs/{job['id']}/files/..%2Fjob.json").status_code == 404
    assert client.get('/jobs/nothing').status_code == 404

def test_job_from_a_request(client, monkeypatch):
    calls = []
    def fake_generate(request, name='generated', model=None):
        calls.append((request, name))
        return {'sbdl': {'pipeline.' + name: [{'type': 'stage_a'}]}, 'valid': True, 'attempts': [{'errors': []}],
                'model': 'fake', 'seconds': 0.0}
    monkeypatch.setattr(client.store, 'generate_sbdl', fake_generate)
    job = wait(client, submit(client, request='make walls').json()['id'])
    assert job['status'] == 'done', job
    assert job['pipeline'] == 'pipeline.room' and calls == [('make walls', 'room')]
    assert [s['stage'] for s in job['stages']] == ['stage_a']

    monkeypatch.setattr(client.store, 'generate_sbdl', lambda *a, **k: {
        'sbdl': None, 'valid': False, 'attempts': [{'errors': ['unknown stage x']}], 'model': 'fake', 'seconds': 0.0})
    job = wait(client, submit(client, request='nonsense').json()['id'])
    assert job['status'] == 'failed' and 'unknown stage x' in job['error']

def test_api_key(client, monkeypatch):
    monkeypatch.setenv('TEST_SCAN2BIM_KEY', 'secret-value')
    assert client.get('/jobs').status_code == 401
    assert client.get('/jobs', headers={'X-API-Key': 'wrong'}).status_code == 401
    assert client.get('/jobs', headers={'Authorization': 'Bearer secret-value'}).status_code == 200
    assert client.get('/health').status_code == 200

def test_cancel_stops_the_running_stage(client):
    sbdl = {'pipeline.slow': [{'type': 'stage_slow'}, {'type': 'stage_a'}]}
    job_id = submit(client, sbdl=sbdl).json()['id']
    t0 = time.time()
    while client.get(f'/jobs/{job_id}').json()['status'] != 'running':
        time.sleep(0.05)
    time.sleep(0.5)
    job = client.post(f'/jobs/{job_id}/cancel').json()
    assert job['status'] == 'cancelled'
    job = wait(client, job_id)
    assert job['status'] == 'cancelled' and time.time() - t0 < 20
    assert not client.store.procs
    assert client.delete(f'/jobs/{job_id}').json()['deleted']
    assert client.get(f'/jobs/{job_id}').status_code == 404

def test_restart_fails_running_and_reruns_queued_jobs(client):
    import server
    jobs_path = client.conf['jobs_path']
    job = wait(client, submit(client, sbdl=SBDL, pipeline='pipeline.first').json()['id'])
    queued = dict(job, id='queuedjob', status='queued', stages=[], started=None, finished=None)
    running = dict(job, id='runningjob', status='running')
    for j in (queued, running):
        os.makedirs(os.path.join(jobs_path, j['id'], 'input'))
        os.makedirs(os.path.join(jobs_path, j['id'], 'output'))
        for sub in ('input/room.pcd', job['sbdl']):
            with open(os.path.join(jobs_path, job['id'], sub), 'rb') as src, open(os.path.join(jobs_path, j['id'], sub), 'wb') as dst:
                dst.write(src.read())
        write_json(os.path.join(jobs_path, j['id'], 'job.json'), j)
    store = server.job_store(client.conf)
    assert store.jobs['runningjob']['status'] == 'failed'
    t0 = time.time()
    while store.jobs['queuedjob']['status'] in ('queued', 'running') and time.time() - t0 < 30:
        time.sleep(0.1)
    store.pool.shutdown(wait=True)
    assert store.jobs['queuedjob']['status'] == 'done'
