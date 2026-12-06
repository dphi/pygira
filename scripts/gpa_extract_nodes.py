"""Build ``src/pygira/gpa/nodes.json`` from GPA's node libraries.

Developer tool, not part of the package. It needs the unpacked node ZIPs and their
decompiled C# (ILSpy ``-p``), laid out as:

    <root>/nodes/file_NODES_<n>/Manifest.json          unzipped node package
    <root>/nodesrc/file_NODES_<n>/<assembly>/**/*.cs   decompiled node assembly
    <root>/nodesrc/_helpers/**/*.cs                    decompiled LogicModule.Nodes.Helpers

Usage: python scripts/gpa_extract_nodes.py <root> <gpa-version>
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from pygira.gpa.catalog import CATALOG_PATH, NodeCatalog, NodeSpec, PortSpec

_CLASS = re.compile(r"public\s+(?:abstract\s+)?class\s+(\w+)\s*:\s*([\w.]+)")
_PROP = re.compile(
    r"\[(Input|Output|Parameter)(?:\(([^)]*)\))?\]\s*public\s+([\w<>\[\],.? ]+?)\s+(\w+)\s*\{"
)
_CREATE = re.compile(
    r"(?:self\.|this\.)?(\w+)\s*=\s*[^;=]*?\w*[sS]ervice\.(Create\w+)\(\s*\"(\w+)\"\s*,"
    r"\s*\"(\w+)\"\s*(?:,\s*([^;]*?))?\)\s*(?:;|:)"
)
_LIST_CREATOR = re.compile(r"GetValueObjectCreator\(\s*\"(\w+)\"\s*,\s*\"(\w+)\"")
_BASE_PREFIX = re.compile(r"base\(context,\s*\"(\w+)\"")
_LIMIT = re.compile(r"\b(\w+)\.(MinValue|MaxValue)\s*=\s*(-?[\d.]+(?:E[+-]?\d+)?)", re.IGNORECASE)
_NULL = {"null", ""}


def _flag(args: str, key: str, default: bool) -> bool:
    m = re.search(rf"\b{key}\s*=\s*(true|false)", args or "", re.IGNORECASE)
    return default if not m else m.group(1).lower() == "true"


def _default(raw: str | None) -> str | None:
    if raw is None:
        return None
    first = raw.split(",")[0].strip().strip('"')
    return None if first in _NULL else first


def _index(root: Path) -> dict[str, tuple[str, str]]:
    """Map class name -> (base class, source text) over all decompiled files."""
    out: dict[str, tuple[str, str]] = {}
    for f in root.rglob("*.cs"):
        text = f.read_text(encoding="utf-8-sig", errors="replace")
        for m in _CLASS.finditer(text):
            out.setdefault(m.group(1), (m.group(2).split(".")[-1], text))
    return out


def _ports(cls: str, index: dict[str, tuple[str, str]], helper_text: str = "") -> list[PortSpec]:
    chain: list[str] = []
    cur = cls
    while cur in index and cur not in chain:
        chain.append(cur)
        cur = index[cur][0]
    ports: dict[str, PortSpec] = {}
    for name in reversed(chain):  # base first, so subclasses override
        text = index[name][1]
        creates = {m.group(1): m for m in _CREATE.finditer(helper_text)}
        creates |= {m.group(1): m for m in _CREATE.finditer(text)}
        limits: dict[str, dict[str, float]] = {}
        for m in _LIMIT.finditer(text):
            limits.setdefault(m.group(1), {})[m.group(2).lower()] = float(m.group(3))
        prefix = _BASE_PREFIX.search(text)
        for m in _PROP.finditer(text):
            attr, args, ptype, prop = m.group(1), m.group(2) or "", m.group(3), m.group(4)
            is_list = ptype.startswith("IList<")
            c = creates.get(prop)
            lc = _LIST_CREATOR.search(text) if is_list else None
            if attr == "Output":
                kind = "output"
            elif attr == "Parameter" or not _flag(args, "IsInput", True):
                kind = "parameter"
            else:
                kind = "input"
            port_name = c.group(4) if c else (lc.group(2) if lc else prop)
            if is_list and not lc and prefix:
                port_name = prefix.group(1)
            ports[prop] = PortSpec(
                name=port_name,
                property=prop,
                kind=kind,
                port_type=(c.group(3) if c else (lc.group(1) if lc else "")),
                required=_flag(args, "IsRequired", False),
                default_shown=_flag(args, "IsDefaultShown", True),
                default=_default(c.group(5)) if c else None,
                min_value=limits.get(prop, {}).get("minvalue"),
                max_value=limits.get(prop, {}).get("maxvalue"),
                list_prefix=port_name if is_list else None,
                resolved=bool(c or lc),
            )
    return list(ports.values())


def main(root: Path, gpa_version: str) -> None:
    """Write the catalog."""
    nodes: list[NodeSpec] = []
    for pkg in sorted((root / "nodes").glob("file_NODES_*")):
        manifest = json.loads((pkg / "Manifest.json").read_text(encoding="utf-8-sig"))
        src = root / "nodesrc" / pkg.name
        helpers = _index(root / "nodesrc" / "_helpers")
        helper_text = "\n".join(
            f.read_text(encoding="utf-8-sig", errors="replace")
            for f in (root / "nodesrc" / "_helpers").rglob("*.cs")
        )
        index = helpers | _index(src)
        for n in manifest["Nodes"]:
            cls = n["Type"].split(".")[-1]
            text = index.get(cls, ("", ""))[1]
            nodes.append(
                NodeSpec(
                    type=n["Type"],
                    name=n["Name"].get("en", cls),
                    package_id=manifest["PackageId"],
                    package_name=manifest["PackageName"].get("en", ""),
                    version=manifest["Version"],
                    category=n.get("Category", ""),
                    is_converter=bool(n.get("IsConverter", False)),
                    base_class=index.get(cls, ("", ""))[0],
                    has_validate="ValidationResult Validate" in text,
                    ports=tuple(_ports(cls, index, helper_text)),
                )
            )
    catalog = NodeCatalog(gpa_version=gpa_version, nodes=tuple(nodes))
    CATALOG_PATH.write_text(
        catalog.model_dump_json(indent=1, exclude_defaults=False) + "\n", encoding="utf-8"
    )
    unresolved = [(n.type, p.property) for n in nodes for p in n.ports if not p.resolved]
    print(f"{len(nodes)} nodes, {sum(len(n.ports) for n in nodes)} ports, unresolved: {unresolved}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
