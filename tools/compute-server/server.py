#!/usr/bin/env python3
"""K2 OpenKlipper compute server (optional).

Runs printer calculations on a box on the network instead of the printer.
Today: the pressure-advance fits (pa_tester remote_compute_url).

It loads the printer's own pa_tester.py, chosen by the hash the printer
sends, from CODE_DIR/pa_tester-<hash>.py, so the answer comes from exactly
the code the printer runs. Unknown hash = HTTP 409 and the printer computes
the sum itself. JSON only (no pickle), a shared key, LAN only.

  python3 server.py --port 7130 --code-dir /opt/printer-compute/code \
      --token-file /etc/printer-compute/token
"""
import argparse, hashlib, hmac, http.server, importlib.util, json, logging
import os, sys, threading, time, types

MAX_BODY = 32 * 1024 * 1024
_modules = {}
_lock = threading.Lock()


def _stub_klippy_modules():
    # pa_tester imports these Klipper modules; the fits use none of them
    # except mathutil (the old search, kept for comparison)
    for name in ('chelper', 'queuelogger'):
        if name not in sys.modules:
            m = types.ModuleType(name)
            m.clear_bg_logging = lambda: None
            sys.modules[name] = m


def load_pa_tester(code_dir, code_hash):
    if code_hash in _modules:
        return _modules[code_hash]
    if not all(c in '0123456789abcdef' for c in code_hash) or len(code_hash) != 16:
        return None
    path = os.path.join(code_dir, 'pa_tester-%s.py' % code_hash)
    if not os.path.exists(path):
        return None
    with open(path, 'rb') as f:
        if hashlib.sha256(f.read()).hexdigest()[:16] != code_hash:
            return None
    _stub_klippy_modules()
    sys.path.insert(0, code_dir)  # mathutil.py lives beside the copies
    spec = importlib.util.spec_from_file_location('pa_tester_' + code_hash, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _modules[code_hash] = mod
    return mod


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = 'printer-compute/1'

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, fmt, *args):
        logging.info('%s %s', self.client_address[0], fmt % args)

    def do_GET(self):
        if self.path == '/health':
            import numpy, scipy
            codes = sorted(f[10:26] for f in os.listdir(self.server.code_dir)
                           if f.startswith('pa_tester-'))
            return self._send(200, {'ok': True, 'numpy': numpy.__version__,
                                    'scipy': scipy.__version__,
                                    'pa_tester_versions': codes})
        self._send(404, {'error': 'not found'})

    def do_POST(self):
        tok = self.headers.get('X-Token', '')
        if not hmac.compare_digest(tok.encode(), self.server.token.encode()):
            return self._send(403, {'error': 'bad key'})
        n = int(self.headers.get('Content-Length') or 0)
        if n <= 0 or n > MAX_BODY:
            return self._send(413, {'error': 'body size'})
        try:
            req = json.loads(self.rfile.read(n))
        except ValueError:
            return self._send(400, {'error': 'not json'})
        if self.path != '/pa_fit':
            return self._send(404, {'error': 'not found'})
        mod = load_pa_tester(self.server.code_dir, str(req.get('code', '')))
        if mod is None:
            return self._send(409, {'error': 'unknown pa_tester version %s'
                                    % req.get('code')})
        import numpy, scipy, scipy.optimize
        t0 = time.time()
        try:
            with _lock:  # one fit at a time: answers stay quick and fair
                res = mod.serve_pa_fit(numpy, scipy, req)
        except Exception as e:
            logging.exception('pa_fit failed')
            return self._send(500, {'error': repr(e)[:300]})
        res['engine'] = 'scipy %s, %.2f s on the server' % (
            scipy.__version__, time.time() - t0)
        logging.info('pa_fit phase %s code %s: %.2f s', req.get('phase'),
                     req.get('code'), time.time() - t0)
        self._send(200, res)


def make_server(host, port, code_dir, token):
    srv = http.server.ThreadingHTTPServer((host, port), Handler)
    srv.code_dir, srv.token = code_dir, token
    return srv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='0.0.0.0')
    ap.add_argument('--port', type=int, default=7130)
    ap.add_argument('--code-dir', required=True)
    ap.add_argument('--token-file', required=True)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    token = open(a.token_file).read().strip()
    if len(token) < 16:
        sys.exit('token too short')
    make_server(a.host, a.port, a.code_dir, token).serve_forever()


if __name__ == '__main__':
    main()
