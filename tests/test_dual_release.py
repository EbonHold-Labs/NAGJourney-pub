import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts import upload_curseforge as u

VERSION = "1.0.24"
SOURCE = "c" * 40
SCRIPT = Path(u.__file__).resolve()
LOADER = "NAGJourney/Guide/NAGJourneyDungeonRoute.lua"
REVISION = "NAGJourney/Guide/Data/Revision.lua"


def create_fixture(directory, merged, mutate=None):
    filename, manifest_name, checksum_name = u.asset_names(VERSION, merged)
    roots = u.MERGED_LAYOUT if merged else u.LEGACY_DUAL_LAYOUT
    files = {f"{folder}/{folder}.toc": f"## Interface: 16001\n## Version: {VERSION}\n".encode()
             for folder in roots}
    layout = "merged-routes" if merged else "split-routes"
    route_id = f"{SOURCE}:{VERSION}"
    rev = ("b" if merged else "a") * 64
    marker = "'NAGJourneyRoutesData'" if merged else "nil"
    files[LOADER] = (f"local ROUTES_ADDON={marker}\nlocal ROUTES_PACKAGE_ID='{route_id}'\n"
                     "_G.NAGJourneyMergedRouteLayoutVersion=ROUTES_ADDON and ROUTES_PACKAGE_ID or nil\n").encode()
    files[REVISION] = f'ns.Guide.DataRevision = "{rev}"\n'.encode()
    group = {"NAGJourneyRoutesData": u.ROUTE_FILES} if merged else {
        file.removesuffix(".lua") + "Data": (file,) for file in u.ROUTE_FILES}
    for folder, paths in group.items():
        toc = f"{folder}/{folder}.toc"
        files[toc] += ("## Dependencies: NAGJourney\n## LoadOnDemand: 1\n" + "\n".join(paths) + "\n").encode()
        files[f"{folder}/LICENSE"] = b"license"
        files[f"{folder}/THIRD_PARTY.md"] = b"notice"
        for file in paths:
            guard = f"if _G.NAGJourneyMergedRouteLayoutVersion ~= '{route_id}' then return end\n".encode() if merged else b""
            files[f"{folder}/{file}"] = guard + file.encode()
    if mutate:
        mutate(files)
    archive = directory / filename
    with zipfile.ZipFile(archive, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    manifest = {"product": "NAGJourney", "version": VERSION, "supportedClient": {"folder": "_forever_", "interface": 16001},
                "sourceCommit": SOURCE, "dataRevision": rev, "packageLayout": layout,
                "package": {"filename": filename, "sha256": digest, "size": archive.stat().st_size,
                            "fileCount": len(files), "folders": sorted({file.split("/")[0] for file in files})}}
    (directory / manifest_name).write_text(json.dumps(manifest), encoding="utf-8")
    (directory / checksum_name).write_text(f"{digest}  {filename}\n", encoding="ascii")


class DualReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        create_fixture(self.directory, False)
        create_fixture(self.directory, True)

    def verify(self, code=0, message=None):
        # The private CLI never calls gh or curl, even with upload env configured.
        env = dict(os.environ, CURSEFORGE_PROJECT_ID="123", CURSEFORGE_API_TOKEN="dummy")
        result = subprocess.run([sys.executable, str(SCRIPT), "--verify-local", str(self.directory),
                                 "--tag", f"v{VERSION}", "--require-dual"], capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        if message:
            self.assertIn(message, result.stdout + result.stderr)

    def test_exact_dual(self):
        self.verify(message="CurseForge selection remains canonical")

    def test_missing_alternate_sidecar(self):
        (self.directory / u.asset_names(VERSION, True)[2]).unlink()
        self.verify(1, "trio is incomplete")

    def test_all_alternate_sidecars_missing(self):
        for name in u.asset_names(VERSION, True):
            (self.directory / name).unlink()
        self.verify(1, "missing the merged-route artifact trio")

    def test_wrong_hash(self):
        name = u.asset_names(VERSION, True)[2]
        (self.directory / name).write_text("f" * 64, encoding="ascii")
        self.verify(1, "do not match")

    def test_wrong_version_with_recomputed_hash(self):
        create_fixture(self.directory, True, lambda f: f.update({"NAGJourneyRoutesData/NAGJourneyRoutesData.toc":
                        f["NAGJourneyRoutesData/NAGJourneyRoutesData.toc"].replace(VERSION.encode(), b"1.0.23")}))
        self.verify(1, "unexpected Version")

    def test_mixed_roots_with_recomputed_hash(self):
        create_fixture(self.directory, True, lambda f: f.update({"NAGJourneyDungeonRoutesData/NAGJourneyDungeonRoutesData.toc": b"x"}))
        self.verify(1, "invalid contents")

    def test_route_payload_drift_with_recomputed_hash(self):
        create_fixture(self.directory, True, lambda f: f.update({"NAGJourneyRoutesData/NAGJourneyDungeonRoutes.lua":
                       f["NAGJourneyRoutesData/NAGJourneyDungeonRoutes.lua"] + b"bad"}))
        self.verify(1, "route data/license differs")

    def test_core_drift_with_recomputed_hash(self):
        create_fixture(self.directory, False, lambda f: f.update({"NAGJourney/unexpected.lua": b"x"}))
        self.verify(1, "shared core/terrain/quest steps differs")

    def test_wrong_source(self):
        p = self.directory / u.asset_names(VERSION, True)[1]
        m = json.loads(p.read_text())
        m["sourceCommit"] = "d" * 40
        p.write_text(json.dumps(m))
        self.verify(1, "source/client/layout mismatch")

    def test_wrong_revision(self):
        p = self.directory / u.asset_names(VERSION, True)[1]
        m = json.loads(p.read_text())
        m["dataRevision"] = "d" * 64
        p.write_text(json.dumps(m))
        self.verify(1, "data revision")

    def test_published_path_selects_same_canonical(self):
        with patch.object(u.subprocess, "run") as download:
            selected, _ = u.download_package(self.directory, f"v{VERSION}", VERSION, dual=True)
        self.assertEqual(selected.name, u.asset_names(VERSION)[0])
        command = download.call_args.args[0]
        self.assertEqual([command[i+1] for i, value in enumerate(command) if value == "--pattern"],
                         list(u.asset_names(VERSION) + u.asset_names(VERSION, True)))
