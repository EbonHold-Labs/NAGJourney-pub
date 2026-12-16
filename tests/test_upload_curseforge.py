import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts import upload_curseforge


VERSION = "1.0.6"
LEGACY = ("NAGJourney", "NAGJourneyTerrainData")
SPLIT = ("NAGJourney", "NAGJourneyTerrainData0", "NAGJourneyTerrainData1", "NAGJourneyTerrainData2991")
QUEST_STEPS = (*SPLIT, "NAGJourneyQuestStepsData")
QUEST_ROUTES = (*QUEST_STEPS, "NAGJourneyDungeonRoutesData", "NAGJourneyTier05RoutesData")
ATTUNEMENT_ROUTES = (*QUEST_ROUTES, "NAGJourneyAttunementRoutesData")


class PackageLayoutTest(unittest.TestCase):
    def validate(self, folders, wrong_version=None):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            archive = directory / f"NAGJourney-{VERSION}.zip"
            with zipfile.ZipFile(archive, "w") as package:
                for folder in folders:
                    version = "1.0.5" if folder == wrong_version else VERSION
                    package.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Version: {version}\n")

            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            manifest = {
                "product": "NAGJourney",
                "version": VERSION,
                "supportedClient": {"folder": "_forever_", "interface": 16001},
                "package": {"filename": archive.name, "sha256": digest,
                            "size": archive.stat().st_size, "fileCount": len(folders)},
            }
            (directory / f"NAGJourney-{VERSION}-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (directory / f"NAGJourney-{VERSION}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")

            with patch.object(upload_curseforge.subprocess, "run"):
                validated, game_version = upload_curseforge.download_package(directory, f"v{VERSION}", VERSION)
            self.assertEqual(validated, archive)
            self.assertEqual(game_version, "1.60.1")

    def test_legacy_layout(self):
        self.validate(LEGACY)

    def test_split_layout(self):
        self.validate(SPLIT)

    def test_quest_steps_layout(self):
        self.validate(QUEST_STEPS)

    def test_quest_routes_layout(self):
        self.validate(QUEST_ROUTES)

    def test_attunement_routes_layout(self):
        self.validate(ATTUNEMENT_ROUTES)

    def test_unexpected_addon_with_matching_manifest_and_checksum(self):
        for layout in (LEGACY, SPLIT, QUEST_STEPS, QUEST_ROUTES, ATTUNEMENT_ROUTES):
            with self.subTest(layout=layout), self.assertRaisesRegex(ValueError, "invalid contents"):
                self.validate((*layout, "UnexpectedAddon"))

    def test_incomplete_or_mixed_layout(self):
        for folders in (SPLIT[:-1], (*SPLIT, LEGACY[1]), QUEST_ROUTES[:-1],
                        (*QUEST_STEPS, QUEST_ROUTES[-1]), (*QUEST_STEPS, ATTUNEMENT_ROUTES[-1])):
            with self.subTest(folders=folders), self.assertRaisesRegex(ValueError, "invalid contents"):
                self.validate(folders)

    def test_each_toc_requires_matching_version(self):
        for layout in (LEGACY, SPLIT, QUEST_STEPS, QUEST_ROUTES, ATTUNEMENT_ROUTES):
            for folder in layout:
                with self.subTest(layout=layout, folder=folder), self.assertRaisesRegex(
                    ValueError, f"{folder} has unexpected Version"
                ):
                    self.validate(layout, wrong_version=folder)
