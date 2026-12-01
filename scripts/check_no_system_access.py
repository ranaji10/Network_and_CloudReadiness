"""Fail if the package could reach into a client's systems.

The assessor reads documents, never systems (docs/product/VISION.md, ADR-20261103-outside-the-client-network).
Clients let it run outside their network precisely because nothing in it can scan, log in to or probe a
host. This check keeps that true as the code grows:

1. No scanning, remote-access or protocol-client library in `pyproject.toml` or `uv.lock`.
2. No import of such a library, nor of raw `socket` / `subprocess` / `ctypes`, anywhere under `src/readiness`;
   no shell-out or process spawn through `os` (`os.system`, `os.popen`, `os.exec*`, `os.spawn*`, `os.fork`),
   no `eval` / `exec`, no dynamic import of a name the check cannot read (`__import__(x)`,
   `importlib.import_module(x)`); and no general HTTP client (`urllib.request`, `http.client`, `requests`,
   `httpx`, `aiohttp`, `urllib3`, `websockets`) outside `src/readiness/adapters/`, the one place provider SDKs
   and document-store clients live. The source is parsed (GRD-11), so imports inside functions, multi-line
   imports and aliased modules are seen. This stops accidents and well-meant shortcuts; it is not a sandbox,
   and `getattr(os, "sys" + "tem")` would get past it, which is what code review is for.
3. Document sources stay document stores: the schemes `adapters/registry.py` dispatches on must be in the
   allow-list below (extend it, and the ADR, when a new read-only document store is added).
4. No network tooling installed into the container image.

Usage: uv run python scripts/check_no_system_access.py  (exit 1 on findings)"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Distribution names (as they appear in pyproject / uv.lock) that scan, probe or open sessions to hosts.
FORBIDDEN_PACKAGES: frozenset[str] = frozenset(
    {
        "scapy", "python-nmap", "nmap", "pysnmp", "pysnmp-lextudio", "ldap3", "python-ldap",
        "paramiko", "asyncssh", "fabric", "netmiko", "napalm", "ncclient", "pywinrm", "pypsrp",
        "impacket", "smbprotocol", "pysmb", "wmi", "dnspython", "masscan", "python-masscan",
        "pyshark", "pcapy", "pypcap", "telnetlib3", "ssh2-python", "pexpect",
    }
)  # fmt: skip

# Top-level module names that must not be imported under src/readiness.
FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {
        "socket", "socketserver", "subprocess", "pty", "ctypes", "telnetlib", "ftplib", "smtplib", "poplib",
        "imaplib", "nntplib", "xmlrpc",
        "scapy", "nmap", "pysnmp", "ldap3", "ldap", "paramiko", "asyncssh", "fabric", "netmiko", "napalm",
        "ncclient", "winrm", "pypsrp", "impacket", "smbprotocol", "smbclient", "smb", "wmi", "dns",
        "masscan", "pyshark", "pcapy", "pcap", "telnetlib3", "ssh2", "pexpect",
    }
)  # fmt: skip

# Document-store schemes the registry may dispatch on. Anything else (http, ssh, smb, ...) is a change
# of posture and needs a superseding ADR.
ALLOWED_SOURCE_SCHEMES: frozenset[str] = frozenset({"file", "gs", "s3", "gdrive"})

# apt/apk packages that would turn the runtime image into a scanner or a jump host.
FORBIDDEN_IMAGE_TOOLS: frozenset[str] = frozenset(
    {"nmap", "masscan", "netcat", "netcat-openbsd", "netcat-traditional", "nc", "telnet", "openssh-client",
     "openssh-server", "ssh", "snmp", "ldap-utils", "smbclient", "tcpdump", "hping3", "iputils-ping", "traceroute"}
)  # fmt: skip

# General-purpose HTTP clients: allowed only under src/readiness/adapters/ (dotted names are matched as prefixes).
HTTP_CLIENT_MODULES: frozenset[str] = frozenset(
    {"urllib.request", "http.client", "urllib3", "requests", "httpx", "aiohttp", "websocket", "websockets", "pycurl"}
)
ADAPTERS_PREFIX = "src/readiness/adapters/"
# `os` attributes that start a process or a shell.
FORBIDDEN_OS_CALLS: frozenset[str] = frozenset(
    {"system", "popen", "fork", "forkpty", "startfile", "posix_spawn", "posix_spawnp"}
    | {f"exec{s}" for s in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}
    | {f"spawn{s}" for s in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}
)
FORBIDDEN_BUILTINS: frozenset[str] = frozenset({"eval", "exec", "__import__"})
SCHEME_RX = re.compile(r"""scheme\s*==\s*["']([a-z0-9+.\-]+)["']""")
APT_RX = re.compile(r"\b(?:apt-get|apt|apk)\s+(?:install|add)\b([^&\n]*)")


def _dependency_names_from_pyproject(text: str) -> set[str]:
    data = tomllib.loads(text)
    specs: list[str] = list(data.get("project", {}).get("dependencies", []))
    for extra in data.get("project", {}).get("optional-dependencies", {}).values():
        specs.extend(extra)
    for group in data.get("dependency-groups", {}).values():
        specs.extend(s for s in group if isinstance(s, str))
    names: set[str] = set()
    for spec in specs:
        m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._\-]*)", spec)
        if m:
            names.add(m.group(1).lower().replace("_", "-"))
    return names


def _package_names_from_lock(text: str) -> set[str]:
    data = tomllib.loads(text)
    return {str(p.get("name", "")).lower().replace("_", "-") for p in data.get("package", [])}


def _imports_in(tree: ast.AST) -> list[tuple[int, str]]:
    """(line, dotted module name) for every import in the tree, wherever it sits. `from a.b import c` yields
    both `a.b` and `a.b.c`, so `from urllib import request` is seen as `urllib.request`."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.lineno, node.module))
            found.extend((node.lineno, f"{node.module}.{alias.name}") for alias in node.names)
    return found


def _os_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    """(names bound to the `os` module, names bound to a forbidden `os` function) in this file."""
    modules, functions = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == "os")
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            functions.update(alias.asname or alias.name for alias in node.names if alias.name in FORBIDDEN_OS_CALLS)
    return modules, functions


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def check_dependencies(pyproject_text: str, lock_text: str | None) -> list[str]:
    findings: list[str] = []
    for name in sorted(_dependency_names_from_pyproject(pyproject_text) & FORBIDDEN_PACKAGES):
        findings.append(f"pyproject.toml: forbidden dependency '{name}' (scans, probes or logs in to hosts)")
    if lock_text is not None:
        for name in sorted(_package_names_from_lock(lock_text) & FORBIDDEN_PACKAGES):
            findings.append(f"uv.lock: forbidden package '{name}' pulled in (directly or transitively)")
    return findings


def _is_or_under(module: str, names: frozenset[str]) -> str | None:
    return next((n for n in names if module == n or module.startswith(n + ".")), None)


def check_source_file(rel: str, text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [f"{rel}:{exc.lineno}: cannot be parsed, so it cannot be checked ({exc.msg})"]
    findings: list[str] = []
    in_adapters = rel.startswith(ADAPTERS_PREFIX)
    for lineno, module in _imports_in(tree):
        if module.split(".")[0] in FORBIDDEN_MODULES:
            findings.append(
                f"{rel}:{lineno}: forbidden import '{module.split('.')[0]}' "
                "(no sockets, shell-outs or host sessions in the package)"
            )
        elif not in_adapters and (client := _is_or_under(module, HTTP_CLIENT_MODULES)):
            findings.append(
                f"{rel}:{lineno}: HTTP client '{client}' outside {ADAPTERS_PREFIX} "
                "(network calls belong in an adapter behind a port)"
            )
    os_modules, os_functions = _os_aliases(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        head, _, attr = name.rpartition(".")
        if (head in os_modules and attr in FORBIDDEN_OS_CALLS) or (not head and name in os_functions):
            findings.append(f"{rel}:{node.lineno}: forbidden call 'os.{attr or name}' (starts a process or a shell)")
        elif name in FORBIDDEN_BUILTINS:
            findings.append(f"{rel}:{node.lineno}: forbidden call '{name}' (runs or loads code the check cannot read)")
        elif name in {"importlib.import_module", "import_module"}:
            target = node.args[0] if node.args else None
            if not (isinstance(target, ast.Constant) and isinstance(target.value, str)):
                findings.append(
                    f"{rel}:{node.lineno}: dynamic import of a computed name (the check cannot see what is loaded)"
                )
            elif target.value.split(".")[0] in FORBIDDEN_MODULES:
                findings.append(
                    f"{rel}:{node.lineno}: forbidden import '{target.value.split('.')[0]}' via import_module"
                )
        elif name.startswith("asyncio.create_subprocess") or name in {"asyncio.subprocess", "os.posix_spawn"}:
            findings.append(f"{rel}:{node.lineno}: forbidden call '{name}' (starts a process)")

    def _line(finding: str) -> int:
        return int(finding[len(rel) + 1 :].split(":", 1)[0])

    return sorted(set(findings), key=lambda f: (_line(f), f))


def check_registry_schemes(rel: str, text: str) -> list[str]:
    return [
        f"{rel}: source scheme '{scheme}' is not a document store; allowed: {sorted(ALLOWED_SOURCE_SCHEMES)}"
        for scheme in SCHEME_RX.findall(text)
        if scheme not in ALLOWED_SOURCE_SCHEMES
    ]


def check_image(rel: str, text: str) -> list[str]:
    findings: list[str] = []
    for m in APT_RX.finditer(text):
        for token in re.findall(r"[A-Za-z0-9.+\-]+", m.group(1)):
            if token in FORBIDDEN_IMAGE_TOOLS:
                findings.append(f"{rel}: network tool '{token}' installed into the runtime image")
    return findings


def main() -> int:
    findings: list[str] = []
    lock = ROOT / "uv.lock"
    findings += check_dependencies((ROOT / "pyproject.toml").read_text(), lock.read_text() if lock.exists() else None)
    for path in sorted((ROOT / "src" / "readiness").rglob("*.py")):
        findings += check_source_file(path.relative_to(ROOT).as_posix(), path.read_text(errors="ignore"))
    registry = ROOT / "src" / "readiness" / "adapters" / "registry.py"
    findings += check_registry_schemes(registry.relative_to(ROOT).as_posix(), registry.read_text())
    for image in sorted(ROOT.glob("Dockerfile*")):
        findings += check_image(image.name, image.read_text(errors="ignore"))
    if findings:
        print("System-access check FAILED. The assessor reads documents, never systems (see ADR-20261103):")
        print("\n".join(findings))
        return 1
    print("system-access check: ok (no scanning, remote-access or host-session capability)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
