"""Operator-mounted acceptance entrypoint; never part of the executor image.

Calls the real API and discards exactly one successful inverse PATCH response
when explicitly opted in. Does not change guards, bodies, health or clocks.
"""
import json
import os
import sys
import time
sys.path.insert(0, '/opt/pr10')
from server.pr10_executor import service


def main():
    mode = os.environ['PR11_ACCEPTANCE_FAULT']
    if mode not in {'audit', 'inverse_response_lost', 'inverse_response_held', 'inverse_crash'}:
        raise RuntimeError('Explicit isolated acceptance mode required')
    original = service.KubeClient.request
    discarded = False

    def request(self, method, path, **kwargs):
        nonlocal discarded
        if method != 'PATCH':
            return original(self, method, path, **kwargs)
        dry = 'dryRun' in (kwargs.get('query') or {})
        replicas = kwargs.get('body', {}).get('spec', {}).get('replicas')
        report = {'dry_run': dry, 'replicas': replicas, 'returned': False}
        try:
            result = original(self, method, path, **kwargs)
            report['returned'] = True
            if not dry and replicas == 4 and mode == 'inverse_crash':
                report['process_exit_after_real_patch']=86
                print('PR11_PATCH_AUDIT '+json.dumps(report),flush=True)
                os._exit(86)
            if not dry and replicas == 4 and mode == 'inverse_response_held':
                print('PR11_INVERSE_RESPONSE_HELD_AFTER_REAL_PATCH',flush=True)
                time.sleep(15)
            if not dry and replicas == 4 and mode == 'inverse_response_lost' and not discarded:
                discarded = True
                report['response_discarded'] = True
                raise TimeoutError('acceptance_inverse_response_discarded_after_real_patch')
            return result
        finally:
            print('PR11_PATCH_AUDIT '+json.dumps(report), flush=True)

    service.KubeClient.request = request
    service.main()


if __name__ == '__main__':
    main()
