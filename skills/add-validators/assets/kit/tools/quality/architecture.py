"""FAST-ARCH rules: the Tezca layered architecture checked on the AST of every module under app/.

Layers are recognised by file name, so nested features (app/project/api_key/) work the same way:
  *_router.py  *_service.py  *_repository.py  *_dao.py  *_datasource.py  *_jobs.py
  model/*_model_db.py  model/*_model_domain.py      and app/core/** (core), app/app_router.py.

The rule catalogue (ids, rationale, fixes) is references/quality.md in the plugin and RULES below.
"""

from __future__ import annotations

import ast
import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from common import Config, Finding

RULES: dict[str, str] = {
    "FAST-ARCH-001": "router imports a dao, repository, datasource or model_db module; routers only call services",
    "FAST-ARCH-002": "service uses a dao or datasource outside its build_* factory; services talk to repositories",
    "FAST-ARCH-003": "router/service runs database session calls (execute/scalars/commit/flush/rollback)",
    "FAST-ARCH-004": "dao touches a session; DAOs only build statements",
    "FAST-ARCH-005": "repository commits; repositories only flush (the request session commits)",
    "FAST-ARCH-006": "lower layer imports an upper layer (inverse dependency)",
    "FAST-ARCH-007": "app/core imports a feature module (only core/model_registry.py may import *_model_db)",
    "FAST-ARCH-008": "service raises or imports HTTPException; services raise domain exceptions",
    "FAST-ARCH-009": "dao/repository/datasource/model imports fastapi or starlette",
    "FAST-ARCH-010": "external SDK imported outside a datasource or app/core",
    "FAST-ARCH-011": "router registered outside app/app_router.py (main.py includes only app.app_router)",
    "FAST-ARCH-012": "import cycle between app modules",
    "FAST-ARCH-013": "module in a feature folder does not follow the <feature>_<layer>.py naming",
    "FAST-ARCH-014": "jobs module uses dao/repository/datasource directly; jobs call build_<feature>_service",
}

LAYER_SUFFIXES = {
    "_router": "router",
    "_service": "service",
    "_repository": "repository",
    "_dao": "dao",
    "_datasource": "datasource",
    "_jobs": "jobs",
    "_model_db": "model_db",
    "_model_domain": "model_domain",
}

# layer -> layers it must never import (FAST-ARCH-006); router/service/jobs have their own rules.
FORBIDDEN_UP = {
    "repository": {"service", "router", "jobs"},
    "dao": {"repository", "service", "router", "datasource", "jobs"},
    "datasource": {"dao", "repository", "service", "router", "jobs"},
    "model_db": {"dao", "repository", "service", "router", "datasource", "jobs", "model_domain"},
    "model_domain": {"dao", "repository", "service", "router", "datasource", "jobs"},
    "service": {"router"},
}

SESSION_CALLS = {"execute", "scalars", "scalar", "commit", "flush", "rollback", "stream", "stream_scalars"}
DATA_LAYERS = {"dao", "repository", "datasource", "model_db", "model_domain"}


@dataclass
class Module:
    name: str  # dotted, e.g. app.product.product_service
    path: Path
    rel: str  # posix path relative to the project root
    layer: str  # router/service/... or core/app_router/main/other
    tree: ast.Module


def classify(rel: str, source_dir: str) -> str:
    parts = Path(rel).parts
    if rel == "main.py":
        return "main"
    if rel == f"{source_dir}/app_router.py":
        return "app_router"
    if len(parts) > 1 and parts[0] == source_dir and parts[1] == "core":
        return "core"
    stem = Path(rel).stem
    for suffix, layer in LAYER_SUFFIXES.items():
        if stem.endswith(suffix):
            return layer
    return "other"


def module_name(rel: str) -> str:
    dotted = rel[:-3].replace("/", ".")
    return dotted[: -len(".__init__")] if dotted.endswith(".__init__") else dotted


def load_modules(root: Path, source_dir: str) -> list[Module]:
    modules = []
    paths = sorted((root / source_dir).rglob("*.py"))
    if (root / "main.py").exists():
        paths.append(root / "main.py")
    for path in paths:
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError:
            continue  # ruff reports syntax errors
        modules.append(Module(module_name(rel), path, rel, classify(rel, source_dir), tree))
    return modules


def _resolve_relative(mod: Module, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    base = mod.name.split(".")
    if not mod.rel.endswith("__init__.py"):
        base = base[:-1]
    base = base[: len(base) - (node.level - 1)]
    return ".".join([*base, node.module] if node.module else base)


@dataclass
class Imp:
    target: str  # imported module (best effort: "pkg.mod" or "pkg.mod.Name")
    names: list[str]  # local names bound
    line: int
    toplevel: bool  # module-level and not under TYPE_CHECKING


def imports_of(mod: Module) -> list[Imp]:
    result: list[Imp] = []

    def visit(nodes: list[ast.stmt], toplevel: bool) -> None:
        for node in nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.split(".")[0]
                    result.append(Imp(alias.name, [local], node.lineno, toplevel))
            elif isinstance(node, ast.ImportFrom):
                base = _resolve_relative(mod, node)
                for alias in node.names:
                    result.append(Imp(f"{base}.{alias.name}", [alias.asname or alias.name], node.lineno, toplevel))
            elif isinstance(node, ast.If):
                guard = ast.unparse(node.test)
                visit(node.body, toplevel and "TYPE_CHECKING" not in guard)
                visit(node.orelse, toplevel)
            elif isinstance(node, (ast.Try,)):
                visit(node.body, toplevel)
                for handler in node.handlers:
                    visit(handler.body, toplevel)
                visit(node.orelse, toplevel)
                visit(node.finalbody, toplevel)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(node.body, False)

    visit(mod.tree.body, True)
    return result


def _target_module(target: str, by_name: dict[str, Module]) -> Module | None:
    """'app.product.product_dao.ProductDao' -> the product_dao Module (or the package itself)."""
    parts = target.split(".")
    for cut in range(len(parts), 0, -1):
        found = by_name.get(".".join(parts[:cut]))
        if found:
            return found
    return None


def _calls_session(tree: ast.AST) -> list[tuple[int, str]]:
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SESSION_CALLS:
            owner = ast.unparse(node.func.value).lower()
            if "session" in owner or owner in {"db", "conn", "connection"}:
                hits.append((node.lineno, f"{ast.unparse(node.func)}()"))
    return hits


def _names_used_outside_factories(tree: ast.Module, names: set[str]) -> list[tuple[int, str]]:
    """Uses of `names` anywhere except inside module-level functions called build_*/get_*."""
    hits: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(("build_", "get_")):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name) and sub.id in names:
                hits.append((sub.lineno, sub.id))
            elif isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id in names:
                hits.append((sub.lineno, sub.value.id))
    return hits


def check(cfg: Config) -> list[Finding]:
    root, source_dir = cfg.root, cfg.source_dir
    modules = load_modules(root, source_dir)
    by_name = {m.name: m for m in modules}
    sdks = set(cfg.get("architecture.external_sdks", []))
    allowed_extra = set(cfg.get("architecture.allowed_feature_modules", ["__init__"]))
    findings: list[Finding] = []

    def add(rule: str, mod: Module, line: int | None, detail: str) -> None:
        findings.append(Finding(rule, f"{RULES[rule]}: {detail}", mod.rel, line))

    graph: dict[str, set[str]] = {m.name: set() for m in modules}

    for mod in modules:
        imps = imports_of(mod)
        layer = mod.layer
        dao_like_names: set[str] = set()
        for imp in imps:
            target = _target_module(imp.target, by_name)
            top = imp.target.split(".")[0]
            if target and imp.toplevel and target.name != mod.name:
                graph[mod.name].add(target.name)
            tlayer = target.layer if target else None

            if layer == "router" and tlayer in {"dao", "repository", "datasource", "model_db"}:
                add("FAST-ARCH-001", mod, imp.line, f"imports {imp.target}")
            if layer == "service" and tlayer in {"dao", "datasource"}:
                dao_like_names.update(imp.names)
            if layer == "jobs" and tlayer in {"dao", "repository", "datasource"}:
                add("FAST-ARCH-014", mod, imp.line, f"imports {imp.target}")
            if tlayer and tlayer in FORBIDDEN_UP.get(layer, set()):
                add("FAST-ARCH-006", mod, imp.line, f"{layer} imports {tlayer} ({imp.target})")
            if layer == "core" and target and target.layer not in {"core"} and target.name.startswith(source_dir + "."):
                allowed = mod.rel.endswith("core/model_registry.py") and target.layer == "model_db"
                if not allowed:
                    add("FAST-ARCH-007", mod, imp.line, f"imports {imp.target}")
            if layer == "service" and imp.target.split(".")[-1] == "HTTPException":
                add("FAST-ARCH-008", mod, imp.line, f"imports {imp.target}")
            if layer in DATA_LAYERS and top in {"fastapi", "starlette"}:
                add("FAST-ARCH-009", mod, imp.line, f"imports {imp.target}")
            if (
                top in sdks
                and layer not in {"datasource", "core", "main", "other"}
                and not (layer == "jobs" and top == "arq")
            ):
                add("FAST-ARCH-010", mod, imp.line, f"{layer} imports {top}")
            if layer == "dao" and imp.target.split(".")[-1] in {"AsyncSession", "Session", "async_sessionmaker"}:
                add("FAST-ARCH-004", mod, imp.line, f"imports {imp.target}")

        if layer == "service" and dao_like_names:
            for line, name in _names_used_outside_factories(mod.tree, dao_like_names):
                add("FAST-ARCH-002", mod, line, f"uses {name}")
        if layer in {"router", "service"}:
            for line, call in _calls_session(mod.tree):
                add("FAST-ARCH-003", mod, line, call)
        if layer == "dao":
            for line, call in _calls_session(mod.tree):
                add("FAST-ARCH-004", mod, line, call)
        if layer == "repository":
            for node in ast.walk(mod.tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "commit":
                    add("FAST-ARCH-005", mod, node.lineno, ast.unparse(node.func) + "()")
        if layer == "service":
            for node in ast.walk(mod.tree):
                if isinstance(node, ast.Raise) and node.exc is not None and "HTTPException" in ast.unparse(node.exc):
                    add("FAST-ARCH-008", mod, node.lineno, "raise HTTPException")
        app_router_names = {n for i in imps if i.target.startswith(f"{source_dir}.app_router") for n in i.names}
        for node in ast.walk(mod.tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "include_router"
            ):
                if layer == "app_router":
                    continue
                if layer == "main" and node.args and ast.unparse(node.args[0]) in app_router_names:
                    continue
                add("FAST-ARCH-011", mod, node.lineno, ast.unparse(node)[:80])
        # FAST-ARCH-013: naming inside feature folders (not core, not the package root)
        parts = Path(mod.rel).parts
        if parts[0] == source_dir and len(parts) > 2 and parts[1] != "core":
            stem = Path(mod.rel).stem
            folder = parts[-2]
            feature = parts[-3] if folder == "model" else folder
            expected = {f"{feature}{s}" for s in LAYER_SUFFIXES} | allowed_extra
            if stem not in expected and stem != "__init__":
                add("FAST-ARCH-013", mod, None, f"'{stem}.py' in {Path(mod.rel).parent.as_posix()}")

    findings.extend(_cycles(graph, by_name))
    return findings


def _cycles(graph: dict[str, set[str]], by_name: dict[str, Module]) -> list[Finding]:
    """Tarjan SCC over module-level imports; every non-trivial component is one finding."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    out: list[Finding] = []
    counter = [0]

    def strong(v: str) -> None:
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in graph.get(v, ()):
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                comp.sort()
                first = by_name[comp[0]]
                out.append(Finding("FAST-ARCH-012", f"{RULES['FAST-ARCH-012']}: {' -> '.join(comp)}", first.rel, None))

    import sys

    sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))
    for node in graph:
        if node not in index:
            strong(node)
    return out


# ---------------------------------------------------------------- baseline


def fingerprint(finding: Finding) -> str:
    """Stable across line moves: rule + path + message (messages hold module names, not lines)."""
    raw = f"{finding.rule_id}|{finding.path}|{finding.message}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def load_baseline(cfg: Config) -> Counter[str]:
    """Accepted occurrences per fingerprint. Two identical violations in one file are two entries, so a third
    occurrence (new code repeating an accepted mistake) is still reported."""
    path = cfg.root / str(cfg.get("architecture.baseline", "quality-baseline.json"))
    if not path.exists():
        return Counter()
    data = json.loads(path.read_text())
    return Counter(item["fingerprint"] for item in data.get("architecture", []))


def new_violations(findings: list[Finding], baseline: Counter[str]) -> list[Finding]:
    """Findings beyond the accepted count of their fingerprint."""
    remaining = Counter(baseline)
    new = []
    for finding in findings:
        fp = fingerprint(finding)
        if remaining[fp] > 0:
            remaining[fp] -= 1
        else:
            new.append(finding)
    return new


def write_baseline(cfg: Config, findings: list[Finding]) -> Path:
    path = cfg.root / str(cfg.get("architecture.baseline", "quality-baseline.json"))
    items = sorted(
        ({"fingerprint": fingerprint(f), "rule_id": f.rule_id, "path": f.path, "message": f.message} for f in findings),
        key=lambda i: (i["path"] or "", i["rule_id"], i["message"]),
    )
    path.write_text(
        json.dumps(
            {
                "comment": "Known violations accepted when validators were adopted. Remove entries as they are fixed; "
                "never add new ones without human approval (protected file).",
                "architecture": items,
            },
            indent=2,
        )
        + "\n"
    )
    return path
