import os, sys, json, glob
import pytest
from conftest import ROOT, run_module, write_json

sys.path.insert(0, os.path.join(ROOT, 'sbdl_gen'))
import sbdl_gen

INDOOR = {'pipeline.indoor': [
    {'type': 'pcd_to_seg', 'threshold': 0.05},
    {'type': 'pcd_to_clean'},
    {'type': 'seg_to_geo', 'alpha': 0.2},
    {'type': 'geo_to_bim_indoor', 'wall_min_angle': 30, 'wall_max_angle': 150, 'wall_height': 3.0,
     'floor_max_height': 0.5, 'horizontal_rule': 'relative'}]}

@pytest.fixture(scope='module')
def catalog():
    return sbdl_gen.build_catalog()

def test_catalog_comes_from_the_stage_programs(catalog):
    assert {'pcd_to_seg', 'seg_to_geo', 'dtm_to_geo', 'geo_to_bim_indoor', 'pcd_to_seg_ml'} <= set(catalog)
    assert 'cluster_tolerance' in catalog['pcd_to_seg']['params']   # C++ stage
    assert catalog['dtm_to_geo']['params']['extract_method']['choices'] == ['pixel_threshold', 'pixel_range', 'ndsm']
    assert catalog['dtm_to_geo']['params']['height_ground_offest']['alias_of'] == 'height_ground_offset'
    assert catalog['geo_to_bim_indoor']['description']   # from doc/sbdl.md
    assert 'input' not in catalog['pcd_to_seg']['params']

def test_sample_sbdl_files_are_valid(catalog):
    files = glob.glob(os.path.join(ROOT, 'input', '*', '*_scan_to_bim.json'))
    assert files
    for fname in files:
        with open(fname) as f:
            assert sbdl_gen.validate(json.load(f), catalog) == [], fname

def test_validate_reports_each_problem(catalog):
    bad = {'indoor': [], 'pipeline.x': [
        {'type': 'pcd_to_segment'},
        {'type': 'dtm_to_geo', 'extract_method': 'contour', 'remove_area': 'large', 'colour': 1},
        {'type': 'geo_to_bim_indoor', 'wall_height': 3.0}]}
    errors = '\n'.join(sbdl_gen.validate(bad, catalog))
    assert 'indoor: top level keys must start with pipeline.' in errors
    assert 'unknown stage pcd_to_segment' in errors
    assert 'extract_method=contour: must be one of' in errors
    assert 'remove_area=large: must be a float' in errors
    assert 'unknown parameter colour' in errors
    assert 'required parameter wall_min_angle is missing' in errors

def test_docker_keys_are_allowed_with_cmd(catalog):
    sbdl = {'pipeline.ml': [{'type': 'pcd_to_seg_ml', 'cmd': 'bash docker.sh img python x.py', 'remote_io_root': '$bin_path:/pcd_pl/',
                             'model': 'model_pesn_room.json'}]}
    assert sbdl_gen.validate(sbdl, catalog) == []

def test_generate_sends_the_errors_back_until_the_answer_is_valid(catalog):
    answers = ['<think>plan</think>```json\n{"pipeline.indoor": [{"type": "pcd_to_seg", "ransac": 1}]}\n```',
               json.dumps(INDOOR)]
    seen = []
    def send(conf, messages):
        seen.append(messages[-1]['content'])
        return answers[len(seen) - 1], {'completion_tokens': 10}
    sbdl, valid, attempts = sbdl_gen.generate('indoor walls to ifc', {'max_retries': 2}, catalog, [], 'indoor', send=send)
    assert valid and sbdl == INDOOR
    assert len(attempts) == 2
    assert 'unknown parameter ransac' in seen[1]

def test_generate_gives_up_after_max_retries(catalog):
    send = lambda conf, messages: ('no json here', {})
    sbdl, valid, attempts = sbdl_gen.generate('x', {'max_retries': 1}, catalog, [], send=send)
    assert not valid and sbdl is None
    assert len(attempts) == 2
    assert attempts[-1]['errors'][0].startswith('not valid JSON')

def test_validate_command_exit_code(tmp_path):
    good = write_json(tmp_path / 'good.json', INDOOR)
    bad = write_json(tmp_path / 'bad.json', {'pipeline.x': [{'type': 'nothing'}]})
    assert run_module('sbdl_gen/sbdl_gen.py', '--validate', good).returncode == 0
    ret = run_module('sbdl_gen/sbdl_gen.py', '--validate', bad)
    assert ret.returncode == 1 and 'unknown stage nothing' in ret.stdout

def test_unreachable_server_is_logged(tmp_path):
    conf = write_json(tmp_path / 'conf.json', {'api_base': 'http://127.0.0.1:9/v1', 'model': 'none', 'timeout': 2, 'max_retries': 0})
    ret = run_module('sbdl_gen/sbdl_gen.py', '--config', conf, '--request', 'walls', '--output', tmp_path / 'out.json')
    assert ret.returncode == 1
    with open(tmp_path / 'out_log.json') as f:
        log = json.load(f)
    assert not log['valid'] and log['attempts'][0]['errors'][0].startswith('request failed')
