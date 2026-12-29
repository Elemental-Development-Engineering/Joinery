"""Record declared license metadata for the locked Linux runtime and UI."""

import importlib.metadata as md
import json
import re
from pathlib import Path

inventory = {}
for line in Path("requirements-web.lock").read_text().splitlines():
    if not re.match(r"^[\w-]+==", line):
        continue
    name, version = line.split()[0].split("==")
    if name in ("pywin32", "httpx2-jsfetch", "colorama"):
        continue
    dist = md.distribution(name)
    if dist.version != version:
        raise ValueError(name)
    meta = dist.metadata
    labels = [x for x in meta.get_all("Classifier", []) if x.startswith("License ::")]
    license_id = meta.get("License-Expression") or meta.get("License") or labels
    if not license_id:
        raise ValueError(f"Missing license for {name}")
    inventory[line.split()[0]] = license_id
for name, info in json.loads(Path("packages/ui/package-lock.json").read_text())["packages"].items():
    inventory[(name or "ui") + "@" + info["version"]] = info["license"]
print(json.dumps(inventory, indent=2, sort_keys=True))
