# title: sbdl generator
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: writes an SBDL file from a request in plain language with an LLM behind an OpenAI compatible
#       chat API (ollama, vllm, openai ...). the stages and their parameters are read from the stage
#       programs and doc/sbdl.md, the SBDL files under input/ are the examples. the answer is checked
#       against the stage programs and sent back with the errors until it passes or max_retries is reached.
#       <output>_log.json lists every attempt with its errors and time.
# usage: python sbdl_gen/sbdl_gen.py --request "..." --output input/x/x_scan_to_bim.json
#        python sbdl_gen/sbdl_gen.py --validate input/x/x_scan_to_bim.json

import os, re, sys, json, glob, time, argparse, urllib.request

MODULE_PATH = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(MODULE_PATH)
PASSED_KEYS = ('type', 'cmd', 'note', 'active')   # keys of a stage that the runner does not pass on
DOCKER_KEYS = ('remote_io_root',)

def resolve(path, base=MODULE_PATH):
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(base, path))

def python_params(source):
    # parameters of the argparse calls, with aliases, type, default, choices and required
    params = {}
    for m in re.finditer(r"add_argument\(\s*(['\"]--[\w]+['\"](?:\s*,\s*['\"]--[\w]+['\"])*)(.*?)\)\s*(?:#\s*(.*))?$", source, re.M):
        names = re.findall(r"--(\w+)", m.group(1))
        rest = m.group(2)
        dest = re.search(r"dest\s*=\s*['\"](\w+)['\"]", rest)
        kind = re.search(r"type\s*=\s*(\w+)", rest)
        default = re.search(r"default\s*=\s*('[^']*'|\"[^\"]*\"|[^,)]+)", rest)
        choices = re.search(r"choices\s*=\s*\[([^\]]*)\]", rest)
        action = re.search(r"action\s*=\s*['\"](\w+)['\"]", rest)
        p = {'type': kind.group(1) if kind else ('bool' if action else 'str'),
             'default': default.group(1).strip().strip('\'"') if default else None,
             'required': bool(re.search(r"required\s*=\s*True", rest)),
             'choices': re.findall(r"['\"]([^'\"]+)['\"]", choices.group(1)) if choices else None,
             'help': (m.group(3) or '').strip()}
        params[dest.group(1) if dest else names[0]] = p
        for alias in names[1:]:
            params[alias] = dict(p, alias_of=dest.group(1) if dest else names[0])
    return params

def cpp_params(source):
    params = {}
    for name in re.findall(r'parse_argument\s*\(\s*argc\s*,\s*argv\s*,\s*"--(\w+)"', source):
        help = re.search(r'"\s*--' + name + r'\s*:\s*([^"]*)"', source)
        params[name] = {'type': 'str', 'default': None, 'required': False, 'choices': None,
                        'help': help.group(1).strip() if help else ''}
    return params

def doc_sections(fname):
    # "### <stage>" sections of doc/sbdl.md: the first paragraph and the parameter table
    sections = {}
    if not os.path.isfile(fname):
        return sections
    text = open(fname, encoding='utf-8').read()
    for m in re.finditer(r'^### (\w+)[^\n]*\n(.*?)(?=^### |^## |\Z)', text, re.M | re.S):
        body = m.group(2).strip()
        paragraph = body.split('\n\n')[0].strip()
        table = '\n'.join(l for l in body.splitlines() if l.startswith('|'))
        sections[m.group(1)] = {'description': paragraph, 'table': table}
    return sections

def build_catalog(root=ROOT, doc='doc/sbdl.md'):
    catalog = {}
    docs = doc_sections(resolve(doc, root))
    for d in sorted(os.listdir(root)):
        py, cpp = os.path.join(root, d, d + '.py'), os.path.join(root, d, d + '.cpp')
        if os.path.isfile(py):
            params = python_params(open(py, encoding='utf-8', errors='ignore').read())
        elif os.path.isfile(cpp):
            params = cpp_params(open(cpp, encoding='utf-8', errors='ignore').read())
        else:
            continue
        if 'input' not in params or 'output' not in params:
            continue	# not a stage program
        params = {k: v for k, v in params.items() if k not in ('input', 'output')}
        catalog[d] = {'params': params, **docs.get(d, {'description': '', 'table': ''})}
    return catalog

def load_examples(pattern):
    examples = []
    for fname in sorted(glob.glob(resolve(pattern, ROOT))):
        with open(fname) as f:
            examples.append((os.path.relpath(fname, ROOT), json.load(f)))
    return examples

def catalog_text(catalog):
    lines = []
    for name, st in catalog.items():
        lines.append(f'### {name}\n{st["description"]}')
        if st['table']:
            lines.append(st['table'])
        lines.append('parameters accepted: ' + ', '.join(k for k, v in st['params'].items() if 'alias_of' not in v))
    return '\n'.join(lines)

def build_messages(request, catalog, examples, name):
    system = ("You write SBDL files for a scan to BIM pipeline. An SBDL file is a JSON object. "
              "Each key that starts with 'pipeline.' is a pipeline, its value is the list of stages run in order. "
              "A stage is an object with 'type' (the stage name) and its parameters. The first stage reads the input "
              "point cloud, each later stage reads the output of the stage before it. "
              "Use only the stages and parameters listed below. Leave out a parameter to keep its default. "
              "A value '$output_path/<stage>/<stage>.<ext>' refers to the output of a stage run earlier for the same input. "
              "Answer with the JSON object only.\n\n## Stages\n" + catalog_text(catalog))
    shots = '\n\n'.join(f'{fname}:\n{json.dumps(sbdl, indent=1)}' for fname, sbdl in examples)
    user = (f"## Example SBDL files\n{shots}\n\n## Request\n{request}\n\n"
            f"Write one SBDL file with a single pipeline named 'pipeline.{name}'.")
    return [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]

def extract_json(text):
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.S)	# reasoning models put their thoughts first
    fenced = re.search(r'```(?:json)?\s*(.*?)```', text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end < start:
        raise ValueError('no JSON object in the answer')
    return json.loads(text[start:end + 1])

def check_value(value, p):
    if p['choices'] and str(value) not in p['choices']:
        return f'must be one of {p["choices"]}'
    try:
        if p['type'] == 'float':
            float(value)
        elif p['type'] == 'int':
            if float(value) != int(float(value)):
                return 'must be an integer'
        elif p['type'] == 'str2bool' and str(value).strip().lower() not in ('true', 'false', '1', '0', 'yes', 'no', 'on', 'off'):
            return 'must be true or false'
    except (TypeError, ValueError):
        return f'must be a {p["type"]}'
    return None

def validate(sbdl, catalog):
    errors = []
    if not isinstance(sbdl, dict):
        return ['the file must be a JSON object']
    pipelines = {k: v for k, v in sbdl.items() if k.startswith('pipeline.')}
    if not pipelines:
        errors.append("no key starts with 'pipeline.'")
    for key in sbdl:
        if not key.startswith('pipeline.'):
            errors.append(f'{key}: top level keys must start with pipeline.')
    for pname, stages in pipelines.items():
        if not isinstance(stages, list) or not stages:
            errors.append(f'{pname}: must be a non empty list of stages')
            continue
        for i, st in enumerate(stages):
            where = f'{pname}[{i}]'
            if not isinstance(st, dict) or 'type' not in st:
                errors.append(f'{where}: a stage needs a type')
                continue
            name = st['type']
            if name not in catalog:
                errors.append(f'{where}: unknown stage {name}. known stages: {", ".join(catalog)}')
                continue
            params = catalog[name]['params']
            custom = 'cmd' in st
            for k, v in st.items():
                if k in PASSED_KEYS or (custom and k in DOCKER_KEYS):
                    continue
                if k not in params:
                    errors.append(f'{where} {name}: unknown parameter {k}')
                    continue
                problem = check_value(v, params[k])
                if problem:
                    errors.append(f'{where} {name}.{k}={v}: {problem}')
            for k, p in params.items():
                if p['required'] and 'alias_of' not in p and k not in st and not any(
                        a.get('alias_of') == k and n in st for n, a in params.items()):
                    errors.append(f'{where} {name}: required parameter {k} is missing')
    return errors

def chat(conf, messages):
    body = {'model': conf['model'], 'messages': messages, 'temperature': conf.get('temperature', 0.0),
            'max_tokens': conf.get('max_tokens', 4096)}
    if conf.get('json_mode'):
        body['response_format'] = {'type': 'json_object'}
    headers = {'Content-Type': 'application/json'}
    key = os.environ.get(conf.get('api_key_env', ''), '') if conf.get('api_key_env') else ''
    if key:
        headers['Authorization'] = 'Bearer ' + key
    req = urllib.request.Request(conf['api_base'].rstrip('/') + '/chat/completions', json.dumps(body).encode(), headers)
    with urllib.request.urlopen(req, timeout=conf.get('timeout', 300)) as r:
        reply = json.load(r)
    return reply['choices'][0]['message']['content'], reply.get('usage', {})

def generate(request, conf, catalog, examples, name='generated', send=chat):
    messages = build_messages(request, catalog, examples, name)
    attempts, sbdl = [], None
    for attempt in range(conf.get('max_retries', 2) + 1):
        t0 = time.time()
        try:
            text, usage = send(conf, messages)
        except Exception as e:
            attempts.append({'attempt': attempt, 'seconds': round(time.time() - t0, 2), 'errors': [f'request failed: {e}']})
            break
        seconds = time.time() - t0
        try:
            candidate = extract_json(text)
            errors = validate(candidate, catalog)
        except ValueError as e:
            candidate, errors = None, [f'not valid JSON: {e}']
        attempts.append({'attempt': attempt, 'seconds': round(seconds, 2), 'usage': usage, 'errors': errors})
        if candidate is not None:
            sbdl = candidate
        if not errors:
            break
        messages += [{'role': 'assistant', 'content': text},
                     {'role': 'user', 'content': 'The SBDL has these errors:\n- ' + '\n- '.join(errors) +
                      '\nAnswer with the corrected JSON object only.'}]
    valid = bool(attempts) and not attempts[-1]['errors']
    return sbdl, valid, attempts

def load_conf(fname, overrides):
    with open(resolve(fname)) as f:
        conf = json.load(f)
    conf.update({k: v for k, v in overrides.items() if v is not None})
    return conf

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--request', type=str, default='')
    parser.add_argument('--request_file', type=str, default='')
    parser.add_argument('--output', type=str, default='')
    parser.add_argument('--name', type=str, default='generated')   # pipeline.<name>
    parser.add_argument('--validate', type=str, default='')   # check an SBDL file and exit
    parser.add_argument('--config', type=str, default='sbdl_gen_config.json')
    parser.add_argument('--model', type=str, default=None)
    parser.add_argument('--api_base', type=str, default=None)
    args = parser.parse_args()

    conf = load_conf(args.config, {'model': args.model, 'api_base': args.api_base})
    catalog = build_catalog(ROOT, conf.get('doc', 'doc/sbdl.md'))
    if args.validate:
        with open(args.validate) as f:
            errors = validate(json.load(f), catalog)
        print('\n'.join(errors) if errors else 'valid')
        sys.exit(1 if errors else 0)

    request = args.request or (open(args.request_file, encoding='utf-8').read() if args.request_file else '')
    if not request or not args.output:
        parser.error('--request (or --request_file) and --output are required')
    examples = load_examples(conf.get('examples', 'input/*/*_scan_to_bim.json'))
    start = time.time()
    sbdl, valid, attempts = generate(request, conf, catalog, examples, args.name)
    if sbdl is not None:
        with open(args.output, 'w') as f:
            json.dump(sbdl, f, indent=4)
    log = {'stage': 'sbdl_gen', 'request': request, 'model': conf['model'], 'api_base': conf['api_base'],
           'valid': valid, 'attempts': attempts, 'seconds': round(time.time() - start, 2),
           'stages': [st.get('type') for p in (sbdl or {}).values() if isinstance(p, list) for st in p if isinstance(st, dict)]}
    with open(os.path.splitext(args.output)[0] + '_log.json', 'w') as f:
        json.dump(log, f, indent=1, ensure_ascii=False)
    print(('valid: ' if valid else 'not valid: ') + args.output)
    if not valid:
        print('\n'.join(attempts[-1]['errors']) if attempts else 'no answer')
        sys.exit(1)

if __name__ == '__main__':
    main()
