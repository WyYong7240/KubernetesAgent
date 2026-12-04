"""Render an isolated runtime manifest. Does not deploy or grant permissions."""
import argparse
import ipaddress
from pathlib import Path
import re

def render(image,api_cidr,database_cidr):
    if not re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[0-9a-f]{64}",image):
        raise ValueError("Digest-pinned image required")
    api,db=ipaddress.ip_network(api_cidr),ipaddress.ip_network(database_cidr)
    if api.prefixlen != api.max_prefixlen or db.prefixlen != db.max_prefixlen:
        raise ValueError("Exact API server and database host CIDRs required")
    return (Path(__file__).with_name("60-runtime.yaml").read_text()
        .replace("PR10_IMAGE_BY_DIGEST",image).replace("PR10_API_SERVER_CIDR",str(api)).replace("PR10_DATABASE_CIDR",str(db)))

if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image",required=True);p.add_argument("--api-cidr",required=True)
    p.add_argument("--database-cidr",required=True);p.add_argument("--output",required=True)
    a=p.parse_args();Path(a.output).write_text(render(a.image,a.api_cidr,a.database_cidr),encoding="utf-8")
