import subprocess

import pytest

from server.pr8_sandbox import firewall


@pytest.mark.parametrize("client,network", [("192.168.3.101", "192.168.3.101/32"),
                                            ("192.168.3.0/24", "192.168.3.0/24")])
def test_guard_is_narrow_and_keeps_cluster_rules(monkeypatch, client, network):
    calls = []
    chain = []
    hooked = False
    hook_count = 0
    def fake(*args, check=True):
        nonlocal hooked, hook_count
        calls.append(args)
        rc, out = 0, ""
        if args == ("-S", firewall.CHAIN):
            rc = 0 if chain else 1
            out = "\n".join(chain)
        elif args == ("-N", firewall.CHAIN):
            chain.append("-N PR8-SANDBOX")
        elif args[:2] == ("-A", firewall.CHAIN):
            chain.append(" ".join(args))
        elif args[:2] == ("-C", "INPUT"):
            rc = 0 if hooked else 1
        elif args[:2] == ("-D", "INPUT"):
            hooked = False
        elif args[:3] == ("-I", "INPUT", "1"):
            hooked = True
            hook_count += 1
        elif args == ("-S", "INPUT"):
            out = "-P INPUT ACCEPT\n-A INPUT -d 192.168.3.221/32 -p tcp -m tcp --dport 9443 -j PR8-SANDBOX\n-A INPUT -j cali-INPUT\n"
        return subprocess.CompletedProcess(args, rc, stdout=out, stderr="")
    monkeypatch.setattr(firewall, "command", fake)
    firewall.ensure_guard("192.168.3.221", client, 9443)
    firewall.ensure_guard("192.168.3.221", client, 9443)
    assert hook_count == 2
    assert chain[-1] == "-A PR8-SANDBOX -j DROP"
    assert chain[2] == f"-A PR8-SANDBOX -s {network} -j RETURN"
    assert not any("-F" in call or "-P" in call or "ACCEPT" in call for call in calls)
    assert not any(call[0] in ("-D", "-I", "-A") and "cali-INPUT" in call for call in calls)


def test_guard_does_not_overwrite_unexpected_existing_chain(monkeypatch):
    monkeypatch.setattr(firewall, "command", lambda *args, **kwargs:
        subprocess.CompletedProcess(args, 0, stdout="-N PR8-SANDBOX\n-A PR8-SANDBOX -j ACCEPT\n", stderr=""))
    with pytest.raises(RuntimeError, match="differs"):
        firewall.ensure_guard("192.168.3.221", "192.168.3.101", 9443)
