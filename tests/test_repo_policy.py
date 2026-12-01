"""The outside-the-network posture (ADR-20261103) is enforced by scripts/check_no_system_access.py."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("check_no_system_access", Path("scripts/check_no_system_access.py"))
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


def test_repo_passes_the_check():
    assert mod.main() == 0


def test_forbidden_dependency_is_flagged():
    pyproject = '[project]\nname = "x"\ndependencies = ["pydantic>=2", "paramiko>=3"]\n'
    lock = '[[package]]\nname = "scapy"\nversion = "2.6"\n'
    findings = mod.check_dependencies(pyproject, lock)
    assert any("paramiko" in f for f in findings)
    assert any("scapy" in f for f in findings)
    assert mod.check_dependencies('[project]\nname = "x"\ndependencies = ["httpx>=0.27"]\n', None) == []


def test_forbidden_import_is_flagged():
    text = "import socket\nfrom paramiko import SSHClient\nimport os, subprocess\nfrom readiness import models\n"
    findings = mod.check_source_file("src/readiness/x.py", text)
    assert [f.split("'")[1] for f in findings] == ["socket", "paramiko", "subprocess"]


def test_imports_are_found_wherever_and_however_they_are_written():
    """GRD-11: the first check matched import lines with a regular expression and missed all of these."""
    text = (
        "def f():\n"
        "    import socket as s\n"  # inside a function, aliased
        "    return s\n"
        "from os import (\n"
        "    path,\n"
        "    system,\n"  # multi-line import of a shell-out
        ")\n"
        "import importlib\n"
        "m = importlib.import_module('sub' + 'process')\n"  # computed name
        "n = importlib.import_module('paramiko.client')\n"
        "ok = importlib.import_module('readiness.models')\n"
        "system('id')\n"
    )
    findings = mod.check_source_file("src/readiness/x.py", text)
    assert [int(f.split(":")[1]) for f in findings] == [2, 9, 10, 12]
    assert "socket" in findings[0] and "computed name" in findings[1] and "paramiko" in findings[2]
    assert "os.system" in findings[3]


def test_shell_outs_and_code_loading_are_flagged():
    text = (
        "import os\n"
        "import os as o\n"
        "import asyncio\n"
        "os.system('ls')\n"
        "o.popen('ls')\n"
        "os.execvp('sh', ['sh'])\n"
        "os.path.join('a', 'b')\n"  # fine
        "os.environ.get('X')\n"  # fine
        "eval('1')\n"
        "__import__('socket')\n"
        "asyncio.create_subprocess_exec('ls')\n"
    )
    findings = mod.check_source_file("src/readiness/x.py", text)
    assert [int(f.split(":")[1]) for f in findings] == [4, 5, 6, 9, 10, 11]
    assert mod.check_source_file("src/readiness/x.py", "def broken(:\n")[0].endswith(")")  # unparsable = finding


def test_http_clients_only_in_adapters():
    text = "import httpx\nfrom urllib import request\nimport urllib.parse\nimport http.client\nimport requests\n"
    outside = mod.check_source_file("src/readiness/pipeline.py", text)
    assert [f.split("'")[1] for f in outside] == ["httpx", "urllib.request", "http.client", "requests"]
    assert mod.check_source_file("src/readiness/adapters/sources/sharepoint.py", text) == []
    # a protocol client stays forbidden even in an adapter
    assert mod.check_source_file("src/readiness/adapters/sources/x.py", "import paramiko\n") != []


def test_non_document_scheme_is_flagged():
    text = 'if scheme == "file":\n    pass\nif scheme == "ssh":\n    pass\n'
    assert len(mod.check_registry_schemes("registry.py", text)) == 1
    assert mod.check_registry_schemes("registry.py", 'if scheme == "gdrive":\n') == []


def test_network_tool_in_image_is_flagged():
    text = "RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates nmap \\\n && rm -rf /x\n"
    assert any("nmap" in f for f in mod.check_image("Dockerfile", text))
    assert mod.check_image("Dockerfile", "RUN apt-get install -y ca-certificates\n") == []
