"""Die Einzeldatei-Ausgabe muss vollstaendig und startfaehig sein."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILDER = ROOT / "tools" / "build_single_file.py"


@pytest.fixture(scope="module")
def bundle(tmp_path_factory) -> Path:
    output = tmp_path_factory.mktemp("dist") / "Plentytour.py"
    subprocess.run(
        [sys.executable, str(BUILDER), "-o", str(output)], check=True, capture_output=True
    )
    return output


def payload_of(bundle: Path) -> dict:
    for line in bundle.read_text(encoding="utf-8").splitlines():
        if line.startswith("_PAYLOAD = "):
            encoded = line.split('"', 1)[1].rsplit('"', 1)[0]
            return json.loads(zlib.decompress(base64.b64decode(encoded)).decode("utf-8"))
    raise AssertionError("Keine Nutzlast in der Einzeldatei gefunden")


def test_bundle_contains_every_module_and_asset(bundle):
    data = payload_of(bundle)
    expected = {
        ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        for path in (ROOT / "plentytour").rglob("*.py")
    }
    assert expected <= set(data["modules"])
    assert "plentytour" in data["packages"]
    assert "templates/index.html" in data["assets"]
    assert "static/app.js" in data["assets"]
    assert "static/vendor/leaflet.js" in data["assets"]


def test_bundle_runs_standalone(bundle, tmp_path):
    """Ohne installiertes Paket: Demodaten anlegen und Plan rechnen."""
    workdir = tmp_path / "yolo"
    workdir.mkdir()
    target = workdir / "Plentytour.py"
    target.write_bytes(bundle.read_bytes())
    env = {"PATH": "/usr/bin:/bin", "PT_ONLINE": "0", "HOME": str(tmp_path)}

    demo = subprocess.run(
        [sys.executable, str(target), "demo", "--customers", "25"],
        cwd=tmp_path, capture_output=True, text=True, env=env, timeout=180,
    )
    assert demo.returncode == 0, demo.stderr
    assert "Demodaten angelegt" in demo.stdout
    assert (workdir / "plentytour.db").exists()  # Datenbank liegt neben der Datei

    plan = subprocess.run(
        [sys.executable, str(target), "plan", "--days", "5"],
        cwd=tmp_path, capture_output=True, text=True, env=env, timeout=180,
    )
    assert plan.returncode == 0, plan.stderr
    assert "visits" in plan.stdout
