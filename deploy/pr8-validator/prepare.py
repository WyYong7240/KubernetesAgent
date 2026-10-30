"""Render deployment with a pinned image, optional StorageClass; never applies resources."""
import argparse
from pathlib import Path
import re

import yaml


def render(image, storage_class=None, *, node_hostname=None, tolerate_control_plane=False, local_image=False):
    if not re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[0-9a-f]{64}", image):
        raise ValueError("A real registry/image@sha256 manifest digest is required")
    if node_hostname is not None and (not isinstance(node_hostname, str)
            or len(node_hostname) > 63 or not re.fullmatch(r"[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?", node_hostname)):
        raise ValueError("Use the actual kubernetes.io/hostname label value")
    if (local_image or tolerate_control_plane) and not node_hostname:
        raise ValueError("Local images/control-plane toleration require an explicit node hostname")
    docs = list(yaml.safe_load_all(Path(__file__).with_name("60-runtime.yaml").read_text(encoding="utf-8")))
    for doc in docs:
        if doc["kind"] == "Deployment":
            pod = doc["spec"]["template"]["spec"]
            pod["containers"][0]["image"] = image
            if node_hostname:
                # nodeName bypasses the scheduler and breaks WaitForFirstConsumer PVCs.
                pod["nodeSelector"] = {"kubernetes.io/hostname": node_hostname}
            if local_image:
                pod["containers"][0]["imagePullPolicy"] = "Never"
            if tolerate_control_plane:
                pod["tolerations"] = [{"key": key, "operator": "Exists", "effect": "NoSchedule"}
                    for key in ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")]
        if doc["kind"] == "PersistentVolumeClaim" and storage_class:
            if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]|[a-z0-9]", storage_class):
                raise ValueError("Invalid StorageClass name")
            doc["spec"]["storageClassName"] = storage_class
    return yaml.safe_dump_all(docs, sort_keys=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--storage-class")
    parser.add_argument("--node-hostname", help="Actual kubernetes.io/hostname label, not a guessed node name")
    parser.add_argument("--tolerate-control-plane", action="store_true")
    parser.add_argument("--local-image", action="store_true", help="Never pull; requires verified image on chosen node")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    text = render(args.image, args.storage_class, node_hostname=args.node_hostname,
                  tolerate_control_plane=args.tolerate_control_plane, local_image=args.local_image)
    with Path(args.output).open("x", encoding="utf-8") as stream:
        stream.write(text)
    print("PR8_VALIDATOR_MANIFEST_RENDERED")
