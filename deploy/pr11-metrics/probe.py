"""Synthetic acceptance traffic to the existing isolated nginx Service.

These are measured client-side probes, not application instrumentation.
"""
import http.server
import threading
import time
import urllib.request

TARGET = 'http://pr10-test-web.k8sagentsystem.svc.cluster.local/'
BOUNDS = (.005, .01, .025, .05, .1, .25, .5, 1, 2, 5)
lock = threading.Lock()
counts = {'success': 0, 'error': 0}
buckets = [0 for _ in BOUNDS]
total = 0.0
last = 0.0


def sample():
    global total, last
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while True:
        start = time.monotonic()
        outcome = 'error'
        try:
            with opener.open(TARGET, timeout=3) as response:
                response.read(1024)
                if 200 <= response.status < 300:
                    outcome = 'success'
        except Exception:
            pass
        elapsed = time.monotonic() - start
        with lock:
            counts[outcome] += 1
            total += elapsed
            last = time.time()
            for i, bound in enumerate(BOUNDS):
                if elapsed <= bound:
                    buckets[i] += 1
        time.sleep(.5)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != '/metrics':
            self.send_error(404)
            return
        with lock:
            lines = ['# TYPE pr11_probe_requests_total counter']
            lines += [f'pr11_probe_requests_total{{result="{key}"}} {value}' for key, value in counts.items()]
            lines += ['# TYPE pr11_probe_duration_seconds histogram']
            lines += [f'pr11_probe_duration_seconds_bucket{{le="{bound}"}} {value}'
                      for bound, value in zip(BOUNDS, buckets)]
            lines += [f'pr11_probe_duration_seconds_bucket{{le="+Inf"}} {sum(counts.values())}',
                      f'pr11_probe_duration_seconds_count {sum(counts.values())}',
                      f'pr11_probe_duration_seconds_sum {total}',
                      '# TYPE pr11_probe_last_completed_timestamp_seconds gauge',
                      f'pr11_probe_last_completed_timestamp_seconds {last}']
        data = ('\n'.join(lines) + '\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain; version=0.0.4')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == '__main__':
    threading.Thread(target=sample, daemon=True).start()
    http.server.ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
