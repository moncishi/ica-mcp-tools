"""Temporary helper: compute keep/remove sets for winvenv cleanup."""
import sys
from importlib import metadata

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

# 同名发行版可能出现多条记录（editable 安装等），合并其 requires，避免空记录覆盖
requires_map = {}
for d in metadata.distributions():
    if not d.metadata["Name"]:
        continue
    key = canonicalize_name(d.metadata["Name"])
    requires_map.setdefault(key, [])
    requires_map[key].extend(d.requires or [])

roots = ["mcp-tool-collection[dev]", "ruff", "pip", "setuptools", "wheel", "build"]
keep_extras = {}
stack = []
for r in roots:
    req = Requirement(r)
    stack.append((canonicalize_name(req.name), frozenset(req.extras)))

while stack:
    name, extras = stack.pop()
    if name not in requires_map:
        print("MISSING:", name, sorted(extras))
        continue
    prev = keep_extras.get(name) or frozenset()
    if name in keep_extras and extras <= keep_extras[name]:
        continue
    keep_extras[name] = prev | extras
    for r in requires_map[name]:
        req = Requirement(r)
        if req.marker:
            envs = [dict(default_environment(), extra=e) for e in [""] + sorted(extras)]
            if not any(req.marker.evaluate(env) for env in envs):
                continue
        stack.append((canonicalize_name(req.name), frozenset(req.extras)))

remove = sorted(p for p in requires_map if p not in keep_extras)
print("KEEP (%d):" % len(keep_extras))
for k in sorted(keep_extras):
    extra = keep_extras[k]
    print("   ", k, ("[" + ",".join(sorted(extra)) + "]") if extra else "")
print("REMOVE (%d):" % len(remove))
print(", ".join(remove))

with open("_tmp_remove.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(remove) + "\n")
