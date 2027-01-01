# title: pesn server
# author: taewook kang
# version: 1.0.0
# email: laputa99999@gmail.com
# date: 2027.1
# desc: keeps a PointEdgeSegNet checkpoint on the gpu and labels point clouds sent over http, so pcd_to_seg_ml
#       does not start python, import torch and load the checkpoint again for every file.
#       run it with the python of the PESN environment. pcd_to_seg_ml sends its clouds here when PESN_SERVER
#       or "server" in the model file holds the server url.
#       GET /health     model, device, load time and request count as json
#       POST /predict   body: npz with points (n, 3) and rgb (n, 3, 0-255). answer: npz with labels (n)
#       every request is appended to --log as one json line
# usage: python pesn_server.py --model model_pesn_room.json [--host 127.0.0.1] [--port 8701] [--log pesn_server_log.jsonl]

import os, sys, io, json, time, argparse, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np

MODULE_PATH = os.path.dirname(os.path.abspath(__file__))

def resolve(path):
    return path if os.path.isabs(path) else os.path.join(MODULE_PATH, path)

class pesn_predictor:
    # the same steps as PointEdgeSegNet inference.py --domain, with the model loaded once
    def __init__(self, model):
        root = resolve(os.environ.get('PESN_ROOT') or model.get('pesn_root', ''))
        if not os.path.isfile(os.path.join(root, 'inference.py')):
            raise ValueError(f'PointEdgeSegNet not found at "{root}". set PESN_ROOT or pesn_root in the model file')
        sys.path.insert(0, root)
        os.chdir(root)	# domain and model config files are read relative to the checkout
        import torch
        import evaluate_full as ef
        from convert_dataset import build_arrays
        from domain_config import load_domain, apply_domain_eval
        from models.builder import spec_from_args, load_ensemble_members
        from data_processing import load_model_config, resolve_feature_config, feature_dims_from_spec

        t0 = time.time()
        eparser = ef.build_parser()
        eargs = eparser.parse_args([])
        apply_domain_eval(eargs, load_domain(model['domain']), [], eparser)
        protocol = model.get('protocol', 'single')
        eargs.stride = eargs.window / 2 if protocol in ('overlap', 'overlap_mirror') else eargs.window
        if model.get('batch_size'):
            eargs.batch_size = int(model['batch_size'])
        eargs.model_weights = model['ckpt'] if os.path.isabs(model['ckpt']) else os.path.join(root, model['ckpt'])
        if not os.path.isfile(eargs.model_weights):
            raise ValueError('checkpoint not found: ' + eargs.model_weights)

        config = load_model_config(eargs.config)
        self.spec = resolve_feature_config(config)
        self.num_classes = int(config['num_classes'])
        self.class_names = list(config['class_names'])
        self.device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
        self.net, _ = load_ensemble_members(spec_from_args(eargs), eargs.model_weights, None, None,
                                            self.spec['num_features'], self.num_classes,
                                            feature_dims_from_spec(self.spec), self.device)
        self.net.eval()
        self.eargs, self.ef, self.build_arrays = eargs, ef, build_arrays
        self.views = ef.tta_views(n_scale=1, flip=protocol in ('mirror', 'overlap_mirror'))
        self.info = {'model': model.get('name', ''), 'domain': model['domain'], 'ckpt': eargs.model_weights,
                     'protocol': protocol, 'device': str(self.device), 'class_names': self.class_names,
                     'load_seconds': round(time.time() - t0, 2)}

    def __call__(self, xyz, rgb):
        if rgb is None and self.spec['use_rgb']:
            rgb = np.zeros_like(xyz)
        feats, pos, _ = self.build_arrays(xyz, rgb, np.zeros(len(xyz), np.int64), self.spec)
        e = self.eargs
        mean, blocks = self.ef.predict_cloud(self.net, pos, feats, self.spec, self.num_classes, self.device,
                                             e.block_size, e.window, e.stride, e.batch_size, views=self.views,
                                             column_grid=e.column_grid)
        return mean.argmax(axis=1), blocks

def make_server(predict, info, host='127.0.0.1', port=8701, log_file=None, max_mb=2048):
    # predict(xyz, rgb) -> (labels, blocks). one request at a time reaches the gpu
    lock = threading.Lock()
    state = {'requests': 0, 'points': 0, 'seconds': 0.0, 'started': time.time()}

    def write_log(record):
        if log_file:
            with open(log_file, 'a') as f:
                f.write(json.dumps(record) + '\n')

    class handler(BaseHTTPRequestHandler):
        def send(self, code, body, content_type='application/json', headers=None):
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, code, data):
            self.send(code, json.dumps(data).encode())

        def do_GET(self):
            if self.path != '/health':
                return self.send_json(404, {'error': 'not found'})
            self.send_json(200, dict(info, status='ok', uptime=round(time.time() - state['started'], 1),
                                     requests=state['requests'], points=state['points'],
                                     busy_seconds=round(state['seconds'], 2)))

        def do_POST(self):
            if self.path != '/predict':
                return self.send_json(404, {'error': 'not found'})
            size = int(self.headers.get('Content-Length', 0))
            if size <= 0 or size > max_mb * 1024 * 1024:
                return self.send_json(413, {'error': f'body of {size} bytes, limit {max_mb} MB'})
            t0 = time.time()
            try:
                data = np.load(io.BytesIO(self.rfile.read(size)), allow_pickle=False)
                xyz = np.asarray(data['points'], dtype=np.float64)
                rgb = np.asarray(data['rgb'], dtype=np.float64) if 'rgb' in data.files else None
                if xyz.ndim != 2 or xyz.shape[1] != 3 or (rgb is not None and rgb.shape != xyz.shape):
                    raise ValueError(f'points {xyz.shape} and rgb {None if rgb is None else rgb.shape} do not fit')
            except Exception as e:
                return self.send_json(400, {'error': str(e)})
            waited = time.time() - t0
            try:
                with lock:
                    waited = time.time() - t0
                    labels, blocks = predict(xyz, rgb)
            except Exception as e:
                write_log({'time': time.time(), 'points': len(xyz), 'error': str(e)})
                return self.send_json(500, {'error': str(e)})
            seconds = time.time() - t0
            state['requests'] += 1
            state['points'] += len(xyz)
            state['seconds'] += seconds - waited
            write_log({'time': round(time.time(), 2), 'client': self.client_address[0], 'points': len(xyz),
                       'blocks': int(blocks), 'wait_seconds': round(waited, 3), 'seconds': round(seconds, 3)})
            buf = io.BytesIO()
            np.savez(buf, labels=np.asarray(labels, dtype=np.int64))
            self.send(200, buf.getvalue(), 'application/octet-stream', {'X-Seconds': f'{seconds:.3f}'})

        def log_message(self, fmt, *args):
            print('%s %s' % (self.address_string(), fmt % args), flush=True)

    return ThreadingHTTPServer((host, port), handler)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', type=str, default='model_pesn_room.json')	# relative to this module
    parser.add_argument('--host', type=str, default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8701)
    parser.add_argument('--log', type=str, default='')
    parser.add_argument('--max_mb', type=int, default=2048)
    args = parser.parse_args()

    with open(resolve(args.model)) as f:
        model = json.load(f)
    if model.get('framework') != 'pesn':
        raise ValueError('the model file is not a pesn model: ' + args.model)
    log_file = os.path.abspath(args.log) if args.log else ''	# before the predictor changes the directory
    predict = pesn_predictor(model)
    print('loaded', json.dumps(predict.info), flush=True)
    server = make_server(predict, predict.info, args.host, args.port, log_file, args.max_mb)
    print(f'pesn server on http://{args.host}:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == '__main__':
    main()
