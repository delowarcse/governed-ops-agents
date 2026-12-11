"""Structural checks on the n8n exports. They are not a substitute for importing them into a
running n8n, but they catch broken wiring, stale exports and JavaScript syntax errors."""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / "n8n" / "workflows"
TRIGGERS = {
    "n8n-nodes-base.webhook",
    "n8n-nodes-base.scheduleTrigger",
    "n8n-nodes-base.errorTrigger",
}


def _builder():
    spec = importlib.util.spec_from_file_location(
        "build_workflows", ROOT / "n8n" / "build_workflows.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load():
    return {
        p.name: json.loads(p.read_text(encoding="utf-8")) for p in sorted(WORKFLOWS.glob("*.json"))
    }


def test_exports_are_current():
    rendered = _builder().render()
    on_disk = {p.name: p.read_text(encoding="utf-8") for p in WORKFLOWS.glob("*.json")}
    assert rendered == on_disk, "run `python n8n/build_workflows.py`"


@pytest.mark.parametrize("name", sorted(p.name for p in WORKFLOWS.glob("*.json")))
def test_wiring(name):
    wf = _load()[name]
    names = [n["name"] for n in wf["nodes"]]
    assert len(names) == len(set(names))
    reached = set()
    for src, outputs in wf["connections"].items():
        assert src in names
        for branch in outputs["main"]:
            for edge in branch:
                assert edge["node"] in names
                reached.add(edge["node"])
    for node in wf["nodes"]:
        if node["type"] not in TRIGGERS:
            assert node["name"] in reached, f"{node['name']} is never reached"


def test_webhook_paths_are_unique():
    paths = [
        n["parameters"]["path"]
        for wf in _load().values()
        for n in wf["nodes"]
        if n["type"] == "n8n-nodes-base.webhook"
    ]
    assert len(paths) == len(set(paths))


def test_every_agent_tool_is_mapped_in_the_executor():
    from opsagents.tools import TOOLS

    executor = _load()["ops-tool-executor.json"]
    js = next(n for n in executor["nodes"] if n["name"] == "Map tool to API request")
    for tool in TOOLS:
        assert f"  {tool}: [" in js["parameters"]["jsCode"], tool


def test_inbound_requests_are_verified():
    for name, wf in _load().items():
        for node in wf["nodes"]:
            if node["type"] != "n8n-nodes-base.webhook":
                continue
            params = node["parameters"]
            nxt = wf["connections"][node["name"]]["main"][0][0]["node"]
            verified = nxt.startswith("Verify") or params.get("authentication") == "headerAuth"
            assert verified, f"{name}: {node['name']} accepts unverified requests"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_code_nodes_are_valid_javascript(tmp_path):
    for name, wf in _load().items():
        for node in wf["nodes"]:
            if node["type"] != "n8n-nodes-base.code":
                continue
            src = tmp_path / "check.js"
            src.write_text(f"async function n8n() {{\n{node['parameters']['jsCode']}\n}}\n")
            result = subprocess.run(["node", "--check", str(src)], capture_output=True, text=True)
            assert result.returncode == 0, f"{name}/{node['name']}: {result.stderr}"
