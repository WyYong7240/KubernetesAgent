"""Linux-only, isolated Runner crash test. Leaves the live HTTPS service untouched."""
import argparse
import importlib.util
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
# Exercise installed service code when available, without modifying its configuration/database.
sys.path.insert(0, "/opt/pr8-sandbox")
from server.pr8_sandbox import runner as module

spec = importlib.util.spec_from_file_location("pr8_https_recovery_helpers", Path(__file__).with_name("https-smoke.py"))
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)


def delayed_command(argv):
    """Fault injection changes only fixed offline computation into a bounded sleep."""
    if argv[-2:] != ["-I", "/opt/pr8/offline.py"]:
        raise RuntimeError("Unexpected Runner command layout")
    return argv[:-1] + ["-c", "import time; time.sleep(60)"]


def child_worker(config, request):
    original = module.bounded_process
    def delayed(argv, **kwargs):
        if "run" in argv and "/opt/pr8/offline.py" in argv:
            argv = delayed_command(argv)
            kwargs["seconds"] = 75
        return original(argv, **kwargs)
    module.bounded_process = delayed
    worker = module.Runner(config)
    worker.execute(request)


def is_running(ctl, name):
    code, output = module.bounded_process(ctl + ["inspect", "--format", "{{.State.Running}}", name], seconds=3)
    return code == 0 and output.strip() == b"true"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/pr8-sandbox/runner.json")
    args = parser.parse_args()
    if sys.platform != "linux" or os.geteuid() != 0:
        raise RuntimeError("Run this isolated recovery probe on Linux with sudo")
    os.umask(0o077)
    config = json.loads(Path(args.config).read_text())
    state = Path(tempfile.mkdtemp(prefix="recovery-probe-", dir="/var/lib/pr8-sandbox"))
    config["database"] = str(state / "jobs.sqlite3")
    (state / "probe-config.json").write_text(json.dumps(config))
    print("RECOVERY_PROBE_STATE=" + str(state), flush=True)
    request = helpers.request_for("scale", config["cluster_id"])
    name = "pr8-job-" + request["validation_id"].replace("-", "")
    caretaker = module.Runner(config)
    caretaker.db.close()
    child = None
    recovered = None
    try:
        if not caretaker.cleanup(name):
            raise RuntimeError("Existing task detected; do not run this test alongside other sandbox requests")
        caretaker.runtime_image()
        child = multiprocessing.get_context("fork").Process(target=child_worker, args=(config, request))
        child.start()
        deadline = time.monotonic() + 15
        while not is_running(caretaker.ctl, name):
            if not child.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError("Probe container did not start")
            time.sleep(.2)
        print("restricted_container_started: PASS", flush=True)
        os.kill(child.pid, signal.SIGKILL)
        child.join(timeout=5)
        if child.is_alive() or child.exitcode != -signal.SIGKILL:
            raise RuntimeError("Probe worker did not terminate as expected")
        if not is_running(caretaker.ctl, name):
            raise RuntimeError("No orphan container remained; crash recovery was not exercised")
        print("worker_killed_with_orphan_container: PASS", flush=True)

        # Real Runner constructor reconciles its RUNNING row and removes the orphan.
        recovered = module.Runner(config)
        row = recovered.db.execute("SELECT state FROM jobs WHERE id=?", (request["validation_id"],)).fetchone()
        if row != ("INTERRUPTED",):
            raise RuntimeError("Recovery did not mark the interrupted job")
        print("startup_recovery_and_interrupted_ledger: PASS", flush=True)
        result = recovered.execute(request)
        if result["outcome"] != "unavailable" or result["error_code"] != "previous_attempt_interrupted":
            raise RuntimeError("Interrupted job was silently retried or passed")
        print("interrupted_job_not_reexecuted: PASS", flush=True)
        if not recovered.cleanup(name):
            raise RuntimeError("Final runtime cleanup not confirmed")
        print("final_cleanup: PASS", flush=True)
        print("RECOVERY_SMOKE_ALL_PASSED", flush=True)
    finally:
        if child is not None and child.is_alive():
            os.kill(child.pid, signal.SIGKILL)
            child.join(timeout=5)
        if recovered is not None:
            recovered.db.close()
        if not caretaker.cleanup(name):
            raise RuntimeError("Probe cleanup failed; retain state at " + str(state) + " and inspect " + name)
        # Retain the isolated tiny ledger for inspection, including failed probe evidence.


if __name__ == "__main__":
    main()
