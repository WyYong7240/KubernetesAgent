"""Linux operator-side dedicated test PKI. Never run inside the validator Pod.

Private keys stay in an operator-owned directory outside the checkout. Publishing
uses the existing administrator context, not the validator ServiceAccount.
"""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parents[2]
SERVER_NAMES = "DNS:pr8-dry-run-validator,DNS:pr8-dry-run-validator.k8sagentsystem.svc,DNS:localhost,IP:127.0.0.1,IP:192.168.3.221"


def command(argv, *, data=None):
    result = subprocess.run(argv, input=data, capture_output=True, timeout=30, check=False)
    if result.returncode:
        raise RuntimeError("PKI command failed; private command output suppressed")
    return result.stdout


def valid_for(path, days):
    if not path.is_file():
        return False
    return subprocess.run(["openssl", "x509", "-in", str(path), "-checkend", str(days * 86400), "-noout"],
                          capture_output=True, timeout=10).returncode == 0


def issue(directory, role):
    """Stage a complete key/certificate pair; SANs and usages are fixed, not supplied by callers."""
    with tempfile.TemporaryDirectory(prefix="issue-", dir=directory) as temp:
        stage = Path(temp)
        key, csr, cert, ext = (stage / name for name in ("key", "csr", "cert", "ext"))
        common = "PR8 Validator Server" if role == "server" else "PR8 Validator Control Plane"
        usage = "serverAuth" if role == "server" else "clientAuth"
        ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                       + "extendedKeyUsage=" + usage + "\n"
                       + ("subjectAltName=" + SERVER_NAMES + "\n" if role == "server" else ""), encoding="ascii")
        command(["openssl", "req", "-new", "-newkey", "rsa:3072", "-nodes", "-sha256",
                 "-keyout", str(key), "-out", str(csr), "-subj", "/CN=" + common])
        command(["openssl", "x509", "-req", "-in", str(csr), "-CA", str(directory / "ca.crt"),
                 "-CAkey", str(directory / "ca.key"), "-set_serial", "0x" + secrets.token_hex(16),
                 "-days", "14", "-sha256", "-extfile", str(ext), "-out", str(cert)])
        command(["openssl", "verify", "-purpose", "sslserver" if role == "server" else "sslclient",
                 "-CAfile", str(directory / "ca.crt"), str(cert)])
        # Concurrent invocation is excluded by the directory lock in main(). The Secret
        # update publishes the pair together; filesystem staging is never mounted in Pods.
        key.replace(directory / (role + ".key"))
        cert.replace(directory / (role + ".crt"))


def publish(directory, context):
    # The Secret contains the server key and PUBLIC client trust only; no CA/client key.
    base = ["kubectl", "--context", context, "--request-timeout=15s",
            "--cache-dir=/tmp/pr8-validator-kubectl", "-n", "k8sagentsystem"]
    payload = command(base + ["create", "secret", "generic", "pr8-validator-tls",
        "--from-file=tls.crt=" + str(directory / "server.crt"),
        "--from-file=tls.key=" + str(directory / "server.key"),
        "--from-file=client-ca.crt=" + str(directory / "ca.crt"), "--dry-run=client", "-o", "json"])
    command(base + ["apply", "--server-side", "--field-manager=pr8-validator-pki", "-f", "-"], data=payload)
    print("PR8_VALIDATOR_TLS_SECRET_UPDATED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["init", "renew-server", "renew-client", "check"])
    parser.add_argument("--directory", default="/root/pr8-validator-pki")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--context", default="kubernetes-admin@kubernetes")
    args = parser.parse_args()
    if os.name != "posix":
        raise RuntimeError("Run on Linux so private directory permissions can be enforced")
    if not shutil.which("openssl"):
        raise RuntimeError("openssl is required")
    os.umask(0o077)
    directory = Path(args.directory).absolute()
    if directory.is_symlink() or directory.resolve().is_relative_to(HERE):
        raise RuntimeError("PKI directory must be outside the checkout and must not be a symlink")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError("PKI directory must be owned by this operator and have mode 0700")
    # flock is automatically released on process death; no stale lock blocks renewal.
    import fcntl
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.mode == "init":
            if any((directory / name).exists() for name in ("ca.key", "ca.crt", "server.key", "client.key")):
                raise RuntimeError("Existing PKI will not be overwritten; use a renewal command")
            command(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-sha256", "-days", "365",
                     "-keyout", str(directory / "ca.key"), "-out", str(directory / "ca.crt"),
                     "-subj", "/CN=PR8 Dedicated Validator Test CA", "-addext", "basicConstraints=critical,CA:TRUE",
                     "-addext", "keyUsage=critical,keyCertSign,cRLSign"])
            issue(directory, "server")
            issue(directory, "client")
        elif args.mode.startswith("renew-"):
            if not valid_for(directory / "ca.crt", 30):
                raise RuntimeError("CA has less than 30 days remaining; plan explicit CA trust rotation")
            role = args.mode.removeprefix("renew-")
            if not valid_for(directory / (role + ".crt"), 7):
                issue(directory, role)
                print("PR8_VALIDATOR_" + role.upper() + "_RENEWED")
            else:
                print("PR8_VALIDATOR_" + role.upper() + "_NOT_DUE")
        if args.publish:
            if args.mode not in {"init", "renew-server"}:
                raise RuntimeError("Only init/renew-server may publish a server Secret")
            publish(directory, args.context)
        if args.mode == "check":
            for role in ("server", "client"):
                if not valid_for(directory / (role + ".crt"), 7):
                    raise RuntimeError(role + " certificate needs renewal (less than 7 days remaining)")
                command(["openssl", "verify", "-CAfile", str(directory / "ca.crt"), str(directory / (role + ".crt"))])
            print("PR8_VALIDATOR_CERTIFICATES_VALID_FOR_AT_LEAST_7_DAYS")
        print("Private CA/client keys remain in " + str(directory) + "; do not upload them to chat or images.")


if __name__ == "__main__":
    main()
