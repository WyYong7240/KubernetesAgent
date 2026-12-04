"""Operator-only acceptance process: discard a real successful PATCH response.

Run inside the isolated executor Pod with PR10_FAULT_INJECTION=response_lost.
Uses the normal mTLS handler, grants, guards and sealed authorization. Never
installed as the executor entrypoint. Counter output contains no request data.
"""
import os
import sys
from server.pr10_executor import service


def main():
    if os.getenv("PR10_FAULT_INJECTION") != "response_lost":
        raise RuntimeError("Explicit isolated fault-injection opt-in required")
    original = service.KubeClient.request
    calls = 0

    def request(self, method, path, **kwargs):
        nonlocal calls
        result = original(self, method, path, **kwargs)
        if method == "PATCH":
            calls += 1
            print("ACCEPTANCE_SUCCESSFUL_PATCH_RESPONSES_DISCARDED", calls, flush=True)
            raise TimeoutError("acceptance_response_discarded_after_real_patch")
        return result

    service.KubeClient.request = request
    sys.argv = ["acceptance-response-loss", "--config", "/etc/pr10/config.json", "--port", "9446"]
    service.main()


if __name__ == "__main__":
    main()
