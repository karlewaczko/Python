"""Baut aus dem Paket ``plentytour`` eine einzelne, startbare Python-Datei.

    python tools/build_single_file.py [-o dist/Plentytour.py]

Die Ausgabe enthaelt alle Module und Web-Assets als komprimierte Nutzlast.
Beim Start registriert sie einen Import-Finder fuer die Module und entpackt
die Weboberflaeche in ein temporaeres Verzeichnis.
"""

from __future__ import annotations

import argparse
import base64
import json
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "plentytour"
ASSET_SUFFIXES = {".html", ".css", ".js", ".svg", ".png", ".md"}

TEMPLATE = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PlentyTour {version} - Vertriebs-Routenplaner als Einzeldatei.

Automatisch erzeugt aus dem Paket ``plentytour`` (tools/build_single_file.py).
Nicht direkt bearbeiten - Aenderungen gehoeren ins Paket, danach neu bauen.

Start:

    python Plentytour.py                 Weboberflaeche auf http://127.0.0.1:8000
    python Plentytour.py demo            90 Demokunden anlegen
    python Plentytour.py plan --days 10  Tourenplan in der Konsole
    python Plentytour.py --help          alle Befehle

Einmalig benoetigte Pakete:

    pip install fastapi uvicorn sqlalchemy python-multipart openpyxl requests

(openpyxl nur fuer Excel-Import, requests nur fuer OSRM/Geocoding.)

Die Datenbank (plentytour.db) wird neben dieser Datei angelegt.
"""

import base64
import importlib.abc
import importlib.util
import json
import os
import sys
import tempfile
import zlib
from pathlib import Path

__version__ = "{version}"

_PAYLOAD = "{payload}"

_BUNDLE = json.loads(zlib.decompress(base64.b64decode(_PAYLOAD)).decode("utf-8"))
_MODULES = _BUNDLE["modules"]
_PACKAGES = set(_BUNDLE["packages"])
_ASSETS = _BUNDLE["assets"]

REQUIRED = [
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("sqlalchemy", "sqlalchemy"),
    ("multipart", "python-multipart"),
]


def check_requirements():
    """Fehlende Pakete freundlich melden statt mit ImportError abzustuerzen."""
    missing = []
    for module_name, package_name in REQUIRED:
        if importlib.util.find_spec(module_name) is None:
            missing.append(package_name)
    if missing:
        print("PlentyTour braucht noch folgende Pakete:\\n")
        print("    pip install " + " ".join(missing + ["openpyxl", "requests"]) + "\\n")
        print("Danach diese Datei erneut starten.")
        return False
    return True


class _BundleLoader(importlib.abc.Loader):
    """Laedt Modulquelltext aus der eingebetteten Nutzlast."""

    def __init__(self, name, source):
        self._name = name
        self._source = source

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = str(Path(__file__).parent / (self._name.replace(".", "/") + ".py"))
        code = compile(self._source, module.__file__, "exec")
        exec(code, module.__dict__)

    def get_source(self, fullname):
        return self._source


class _BundleFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        source = _MODULES.get(fullname)
        if source is None:
            return None
        return importlib.util.spec_from_loader(
            fullname, _BundleLoader(fullname, source), is_package=fullname in _PACKAGES
        )


def extract_assets():
    """Weboberflaeche in ein temporaeres Verzeichnis schreiben."""
    target = Path(tempfile.gettempdir()) / ("plentytour-web-" + __version__)
    for relative, encoded in _ASSETS.items():
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data = base64.b64decode(encoded)
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
    return target


def bootstrap():
    sys.meta_path.insert(0, _BundleFinder())
    os.environ.setdefault("PT_WEB_DIR", str(extract_assets()))
    # Datenbank neben dieser Datei ablegen, egal aus welchem Ordner gestartet wird
    os.environ.setdefault("PT_DB_URL", "sqlite:///" + str(Path(__file__).resolve().parent / "plentytour.db"))


def serve(host="127.0.0.1", port=8000, open_browser=True):
    import uvicorn

    from plentytour.db import init_db, session_scope
    from plentytour.main import create_app
    from plentytour.models import Customer

    init_db()
    with session_scope() as session:
        count = session.query(Customer).count()
    if count == 0:
        print("Noch keine Kunden in der Datenbank.")
        print("  Demodaten: in der Oberflaeche unter Einstellungen -> 'Demodaten laden'")
        print("  Eigene Daten: Reiter Kunden -> Import (CSV/Excel)\\n")
    url = "http://{{}}:{{}}".format(host, port)
    print("PlentyTour laeuft auf " + url + "  (Beenden mit Strg+C)")
    if open_browser:
        import threading
        import webbrowser

        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(), host=host, port=port, log_level="warning")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not check_requirements():
        return 1
    bootstrap()
    if not argv:  # Doppelklick / Start ohne Argumente
        serve()
        return 0
    prog = Path(sys.argv[0]).name or "Plentytour.py"
    if argv[0] == "serve":
        from plentytour.cli import build_parser

        args = build_parser(prog).parse_args(argv)
        if getattr(args, "db", None):
            from plentytour.config import settings

            settings.db_url = args.db
        serve(args.host, args.port, open_browser=False)
        return 0
    from plentytour.cli import main as cli_main

    return cli_main(argv, prog=prog)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\\nBeendet.")
'''


def collect() -> dict:
    modules: dict[str, str] = {}
    packages: list[str] = []
    assets: dict[str, str] = {}

    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(PACKAGE.parent)
        parts = list(relative.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
            packages.append(".".join(parts))
        modules[".".join(parts)] = path.read_text(encoding="utf-8")

    web_dir = PACKAGE / "web"
    for path in sorted(web_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in ASSET_SUFFIXES:
            key = path.relative_to(web_dir).as_posix()
            assets[key] = base64.b64encode(path.read_bytes()).decode("ascii")

    return {"modules": modules, "packages": packages, "assets": assets}


def build(output: Path) -> Path:
    bundle = collect()
    version = {}
    exec(  # noqa: S102 - eigene Quelle
        "\n".join(
            line for line in bundle["modules"]["plentytour"].splitlines()
            if line.startswith("__version__")
        ),
        version,
    )
    payload = base64.b64encode(
        zlib.compress(json.dumps(bundle, ensure_ascii=False).encode("utf-8"), 9)
    ).decode("ascii")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        TEMPLATE.format(version=version.get("__version__", "0.0.0"), payload=payload),
        encoding="utf-8",
    )
    print(
        f"{output} geschrieben: {len(bundle['modules'])} Module, "
        f"{len(bundle['assets'])} Assets, {output.stat().st_size / 1024:.0f} KB"
    )
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", default=str(ROOT / "dist" / "Plentytour.py"))
    build(Path(parser.parse_args().output))
