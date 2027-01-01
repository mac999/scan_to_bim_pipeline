# title: sbdl generator benchmark
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: sends each request of the prompt file to each model of the config through sbdl_gen and scores
#       the answer: valid on the first try and after repair, the stage list against the expected one and the
#       expected parameter values. writes runs.csv, summary.json and a figure to output_dir.
# usage: python benchmark/bench_sbdl_gen.py [--config benchmark/bench_sbdl_gen.json] [--models m1 m2] [--rescore]
#        --rescore scores the answers saved by an earlier run again, without asking the models

import os, sys, json, argparse, time
from collections import Counter
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_lib
from bench_lib import resolve
sys.path.insert(0, os.path.join(bench_lib.ROOT, 'sbdl_gen'))
import sbdl_gen

def same(a, b):
    try:
        return abs(float(a) - float(b)) < 1e-6
    except (TypeError, ValueError):
        return str(a).strip().lower() == str(b).strip().lower()

def score(sbdl, expected):
    stages = []
    if isinstance(sbdl, dict):
        for key, value in sbdl.items():
            if key.startswith('pipeline.') and isinstance(value, list):
                stages = [st for st in value if isinstance(st, dict)]
                break
    names = [st.get('type') for st in stages]
    # stages_alt lists other stage orders that also fit the request, e.g. the chain of a sample SBDL
    candidates = [expected['stages']] + expected.get('stages_alt', [])
    def f1(ref):
        common = sum((Counter(names) & Counter(ref)).values())
        precision = common / len(names) if names else 0.0
        recall = common / len(ref)
        return 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    hits = 0
    for key, value in expected['params'].items():
        stage, param = key.split('.', 1)
        hits += any(st.get('type') == stage and param in st and same(st[param], value) for st in stages)
    return {'stage_exact': float(names in candidates),
            'stage_f1': max(f1(ref) for ref in candidates),
            'param_accuracy': hits / len(expected['params']) if expected['params'] else float('nan'),
            'stages': ' > '.join(str(n) for n in names)}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bench_sbdl_gen.json'))
    parser.add_argument('--models', nargs='*', default=None)
    parser.add_argument('--prompts', type=int, default=None)	# first N requests only
    parser.add_argument('--rescore', action='store_true')
    args = parser.parse_args()

    conf = bench_lib.load_config(args.config)
    out_dir = resolve(conf['output_dir'])
    os.makedirs(out_dir, exist_ok=True)
    gen_conf = sbdl_gen.load_conf(resolve(conf['sbdl_gen_config']), {})
    catalog = sbdl_gen.build_catalog(bench_lib.ROOT, gen_conf.get('doc', 'doc/sbdl.md'))
    examples = sbdl_gen.load_examples(gen_conf.get('examples', 'input/*/*_scan_to_bim.json'))
    with open(resolve(conf['prompts'])) as f:
        prompts = json.load(f)[:args.prompts]
    models = args.models or conf['models']

    rows = []
    for model in models:
        mconf = dict(gen_conf, model=model, **conf.get('overrides', {}))
        for p in prompts:
            answer_file = os.path.join(out_dir, f"{model.replace(':', '_').replace('/', '_')}_{p['id']}.json")
            t0 = time.time()
            if args.rescore:
                with open(answer_file) as f:
                    saved = json.load(f)
                sbdl, attempts = saved['sbdl'], saved['attempts']
                valid = bool(attempts) and not attempts[-1]['errors']
                seconds = saved.get('seconds', sum(a['seconds'] for a in attempts))
            else:
                sbdl, valid, attempts = sbdl_gen.generate(p['request'], mconf, catalog, examples, p['id'])
                seconds = round(time.time() - t0, 2)
                with open(answer_file, 'w') as f:
                    json.dump({'request': p['request'], 'sbdl': sbdl, 'attempts': attempts, 'seconds': seconds}, f, indent=1, ensure_ascii=False)
            s = score(sbdl, p)
            tokens = sum(a.get('usage', {}).get('completion_tokens', 0) or 0 for a in attempts)
            rows.append(dict(model=model, prompt=p['id'], valid=float(valid),
                             valid_first=float(bool(attempts) and not attempts[0]['errors']),
                             attempts=len(attempts), seconds=seconds, completion_tokens=tokens,
                             errors=' | '.join(attempts[-1]['errors'])[:400] if attempts else 'no answer', **s))
            print(f"{model} {p['id']}: valid {valid}, stages {s['stage_exact']:.0f}, params {s['param_accuracy']:.2f}, "
                  f"{rows[-1]['seconds']} s", flush=True)

    bench_lib.write_csv(os.path.join(out_dir, 'runs.csv'), rows)
    metrics = ['valid_first', 'valid', 'stage_exact', 'stage_f1', 'param_accuracy', 'attempts', 'seconds']
    summary = {'prompts': len(prompts), 'models': {}}
    for model in models:
        m_rows = [r for r in rows if r['model'] == model]
        summary['models'][model] = {k: float(np.nanmean([r[k] for r in m_rows])) for k in metrics}

    plt = bench_lib.plt()
    fig, axes = plt.subplots(1, 2, figsize=(15, 4.6))
    keys = ['valid_first', 'valid', 'stage_exact', 'param_accuracy']
    width = 0.8 / len(keys)
    for i, k in enumerate(keys):
        axes[0].bar(np.arange(len(models)) + i * width, [summary['models'][m][k] for m in models], width, label=k)
    axes[0].set_xticks(np.arange(len(models)) + 0.4 - width / 2)
    axes[0].set_xticklabels(models, rotation=20, fontsize=8)
    axes[0].set_ylim(0, 1.05)
    axes[0].legend(fontsize=8)
    axes[0].grid(axis='y', alpha=0.3)
    axes[0].set_title(f'sbdl_gen on {len(prompts)} requests')
    axes[1].bar(models, [summary['models'][m]['seconds'] for m in models], color='tab:gray')
    axes[1].set_title('seconds per request, repairs included')
    axes[1].tick_params(axis='x', rotation=20, labelsize=8)
    axes[1].grid(axis='y', alpha=0.3)
    fig.tight_layout()
    fname = os.path.join(out_dir, 'sbdl_gen.png')
    fig.savefig(fname, dpi=110)
    plt.close(fig)
    summary['figures'] = [fname]
    with open(os.path.join(out_dir, 'summary.json'), 'w') as f:
        json.dump(summary, f, indent=1)
    print('summary: ', os.path.join(out_dir, 'summary.json'))

if __name__ == '__main__':
    main()
