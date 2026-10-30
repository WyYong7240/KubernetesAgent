"""Control-plane host authenticated LAN access; optional strict TLS rejection check."""
import argparse
import importlib.util
from pathlib import Path
import ssl

spec = importlib.util.spec_from_file_location("pr8_validator_https_probe", Path(__file__).with_name("https-smoke.py"))
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)


def run(host, port, cert_dir, *, check_no_client=False):
    context = ssl.create_default_context(cafile=str(cert_dir / "ca.crt"))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(cert_dir / "client.crt"), str(cert_dir / "client.key"))
    result = helpers.post(port, context, {}, 400, host=host)
    if result != {"error": "request_rejected"}:
        raise RuntimeError("Unexpected authenticated request-gate response")
    print("lan_authenticated_tls_and_request_gate: PASS", flush=True)
    print("VALIDATOR_LAN_AUTHENTICATED_ACCESS_PASSED", flush=True)
    if check_no_client:
        helpers.check_client_certificate_required(port, cert_dir, host=host)
        print("VALIDATOR_LAN_TLS_SMOKE_ALL_PASSED", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="192.168.3.221")
    parser.add_argument("--port", type=int, default=30444)
    parser.add_argument("--cert-dir", type=Path, default=Path.home() / ".k8sagent" / "pr8-validator")
    parser.add_argument("--check-no-client", action="store_true",
        help="Also require an explicit certificate-required TLS alert; EOF/reset remain inconclusive")
    args = parser.parse_args()
    run(args.host, args.port, args.cert_dir, check_no_client=args.check_no_client)


if __name__ == "__main__":
    main()
