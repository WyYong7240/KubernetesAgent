"""Install only a narrow IPv4 Runner guard; never flush Kubernetes/Calico rules."""
import argparse
import ipaddress
import json
from pathlib import Path
import subprocess

CHAIN = "PR8-SANDBOX"


def command(*args, check=True):
    result = subprocess.run(["/usr/sbin/iptables", "-w", "5", *args],
                            capture_output=True, text=True, timeout=10)
    if check and result.returncode:
        raise RuntimeError("PR8 firewall command failed; refusing LAN service startup")
    return result


def ensure_guard(server_ip, client_ip, port):
    server_ip = str(ipaddress.IPv4Address(server_ip))
    client_network = str(ipaddress.IPv4Network(client_ip if "/" in client_ip else client_ip + "/32", strict=True))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid port")
    expected = [f"-N {CHAIN}", f"-A {CHAIN} -i lo -j RETURN",
                f"-A {CHAIN} -s {client_network} -j RETURN", f"-A {CHAIN} -j DROP"]
    existing = command("-S", CHAIN, check=False)
    if existing.returncode:
        command("-N", CHAIN)
        command("-A", CHAIN, "-i", "lo", "-j", "RETURN")
        command("-A", CHAIN, "-s", client_network, "-j", "RETURN")
        command("-A", CHAIN, "-j", "DROP")
    if command("-S", CHAIN).stdout.strip().splitlines() != expected:
        raise RuntimeError("Existing PR8 chain differs; refusing to overwrite it")

    hook = ["-d", server_ip + "/32", "-p", "tcp", "--dport", str(port), "-j", CHAIN]
    # Move only our exact hook to the front; existing cluster rules retain their order.
    while command("-C", "INPUT", *hook, check=False).returncode == 0:
        command("-D", "INPUT", *hook)
    command("-I", "INPUT", "1", *hook)
    rules = [line for line in command("-S", "INPUT").stdout.splitlines() if line.startswith("-A ")]
    expected_hook = f"-A INPUT -d {server_ip}/32 -p tcp -m tcp --dport {port} -j {CHAIN}"
    if not rules or rules[0] != expected_hook:
        raise RuntimeError("PR8 ingress hook not first; refusing LAN startup")
    print(f"PR8_FIREWALL_READY destination={server_ip}:{port} source={client_network} plus local loopback")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--server-ip", required=True)
    parser.add_argument("--client-ip", "--client-cidr", dest="client_ip", required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    if config["listen"] == "127.0.0.1":
        print("PR8 loopback mode; LAN guard not required")
        return
    if config["listen"] != args.server_ip:
        raise ValueError("Only the explicit server IPv4 address is allowed")
    ensure_guard(args.server_ip, args.client_ip, config["port"])


if __name__ == "__main__":
    main()
