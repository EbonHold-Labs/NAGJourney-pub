"""Mirror the verified ZIP of a published NAG Journey release to CurseForge."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


REPOSITORY = "EbonHold-Labs/NAGJourney-pub"
CURSEFORGE = "https://wow.curseforge.com/api"
TAG = re.compile(r"v(\d+\.\d+\.\d+)(-beta\d+)?")
PACKAGE_LAYOUTS = (
    {"NAGJourney", "NAGJourneyTerrainData"},
    {"NAGJourney", "NAGJourneyTerrainData0", "NAGJourneyTerrainData1", "NAGJourneyTerrainData2991"},
    {
        "NAGJourney",
        "NAGJourneyQuestStepsData",
        "NAGJourneyTerrainData0",
        "NAGJourneyTerrainData1",
        "NAGJourneyTerrainData2991",
    },
    {
        "NAGJourney",
        "NAGJourneyDungeonRoutesData",
        "NAGJourneyQuestStepsData",
        "NAGJourneyTerrainData0",
        "NAGJourneyTerrainData1",
        "NAGJourneyTerrainData2991",
        "NAGJourneyTier05RoutesData",
    },
    {
        "NAGJourney",
        "NAGJourneyAttunementRoutesData",
        "NAGJourneyDungeonRoutesData",
        "NAGJourneyQuestStepsData",
        "NAGJourneyTerrainData0",
        "NAGJourneyTerrainData1",
        "NAGJourneyTerrainData2991",
        "NAGJourneyTier05RoutesData",
    },
)

MERGED_LAYOUT = {
    "NAGJourney", "NAGJourneyQuestStepsData", "NAGJourneyRoutesData",
    "NAGJourneyTerrainData0", "NAGJourneyTerrainData1", "NAGJourneyTerrainData2991",
}
LEGACY_DUAL_LAYOUT = PACKAGE_LAYOUTS[-1]
ROUTE_FILES = ("NAGJourneyDungeonRoutes.lua", "NAGJourneyTier05Routes.lua",
               "NAGJourneyAttunementRoutes.lua")


def read_release(tag):
    release = json.loads(subprocess.check_output([
        "gh", "api", f"repos/{REPOSITORY}/releases/tags/{tag}",
    ], text=True, encoding="utf-8"))
    if release["tag_name"] != tag or release["draft"] or not release["published_at"]:
        raise ValueError("A published GitHub release is required.")
    return release


def download_package(directory, tag, version, dual=False):
    filename, manifest_name, checksum_name = asset_names(version)
    names = (filename, manifest_name, checksum_name) + (asset_names(version, True) if dual else ())
    subprocess.run([
        "gh", "release", "download", tag, "--repo", REPOSITORY, "--dir", str(directory),
        *(argument for name in names for argument in ("--pattern", name)),
    ], check=True)
    return verify_local(directory, tag, require_dual=dual)


def asset_names(version, merged=False):
    stem = f"NAGJourney-{version}" + ("-merged-routes" if merged else "")
    return f"{stem}.zip", f"{stem}-manifest.json", f"{stem}.sha256"


def validate_package(directory, version, merged=False):
    filename, manifest_name, checksum_name = asset_names(version, merged)
    package = directory / filename
    manifest = json.loads((directory / manifest_name).read_text(encoding="utf-8"))
    client = manifest["supportedClient"]
    interface = client["interface"]
    if (manifest["product"] != "NAGJourney" or manifest["version"] != version
            or client["folder"] != "_forever_" or type(interface) is not int
            or not 16000 <= interface <= 16099):
        raise ValueError("Release manifest does not describe a supported Forever package.")
    with package.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    checksum = (directory / checksum_name).read_text(encoding="ascii").split()
    package_info = manifest["package"]
    if (checksum != [digest, filename] or package_info["filename"] != filename
            or package_info["sha256"] != digest or package_info["size"] != package.stat().st_size):
        raise ValueError("Release ZIP, manifest and SHA-256 file do not match.")
    with zipfile.ZipFile(package) as archive:
        files = archive.namelist()
        folders = {name.split("/", 1)[0] for name in files}
        if (len(files) != len(set(files)) or len(files) != package_info["fileCount"]
                or folders not in ((MERGED_LAYOUT,) if merged else PACKAGE_LAYOUTS)
                or any("\\" in name or any(part in ("", ".", "..") for part in name.split("/"))
                       or ":" in name for name in files)
                or archive.testzip() is not None):
            raise ValueError("Release ZIP has invalid contents.")
        for folder in sorted(folders):
            toc = archive.read(f"{folder}/{folder}.toc").decode("utf-8-sig").splitlines()
            for key, value in (("Interface", str(interface)), ("Version", version)):
                header = f"## {key}:"
                if [line for line in toc if line.startswith(header)] != [f"{header} {value}"]:
                    raise ValueError(f"{folder} has unexpected {key} metadata.")
        if merged:
            check_route_toc(archive, "NAGJourneyRoutesData", ROUTE_FILES)
        if merged or manifest.get("packageLayout") == "split-routes" or "folders" in package_info:
            if sorted(folders) != sorted(package_info["folders"]):
                raise ValueError("Manifest folder list does not match package.")
        if merged or manifest.get("packageLayout") == "split-routes":
            revision = manifest.get("dataRevision", "")
            if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
                raise ValueError("Dual package revision is malformed.")
            revision_lua = archive.read("NAGJourney/Guide/Data/Revision.lua").decode("utf-8-sig")
            if re.findall(r'(?m)^ns\.Guide\.DataRevision = "([a-f0-9]{64})"$', revision_lua) != [revision]:
                raise ValueError("Manifest data revision does not match package.")
    game_version = f"{interface // 10000}.{interface // 100 % 100}.{interface % 100}"
    print(f"Verified {filename} ({digest}) for WoW {game_version}.", flush=True)
    return package, game_version


def check_route_toc(archive, folder, expected):
    toc = archive.read(f"{folder}/{folder}.toc").decode("utf-8-sig").splitlines()
    modules = [line for line in toc if line and not line.startswith("#")]
    if modules != list(expected):
        raise ValueError(f"{folder} has unexpected route TOC modules.")
    for key in ("## Dependencies: NAGJourney", "## LoadOnDemand: 1"):
        if toc.count(key) != 1:
            raise ValueError(f"{folder} is not a load-on-demand Journey companion.")
    if {name for name in archive.namelist() if name.startswith(folder + "/")} != {
        f"{folder}/{name}" for name in (*expected, f"{folder}.toc", "LICENSE", "THIRD_PARTY.md")
    }:
        raise ValueError(f"{folder} has unexpected route contents.")


def verify_local(directory, tag, require_dual=False):
    if not TAG.fullmatch(tag):
        raise ValueError("Use a stable vX.Y.Z or beta vX.Y.Z-betaN release tag.")
    version = tag[1:]
    canonical, game_version = validate_package(directory, version)
    alternates = asset_names(version, True)
    present = [name for name in alternates if (directory / name).exists()]
    canonical_manifest = json.loads((directory / asset_names(version)[1]).read_text(encoding="utf-8"))
    if not present:
        if require_dual or canonical_manifest.get("packageLayout") == "split-routes":
            raise ValueError("Dual release is missing the merged-route artifact trio.")
        print("Verified canonical-only release; not a dual-artifact rehearsal.")
        return canonical, game_version
    if len(present) != len(alternates):
        raise ValueError("Merged route asset trio is incomplete.")
    merged, merged_game = validate_package(directory, version, True)
    merged_manifest = json.loads((directory / alternates[1]).read_text(encoding="utf-8"))
    if (game_version != merged_game or
            not re.fullmatch(r"[a-f0-9]{40}", canonical_manifest.get("sourceCommit", "")) or
            canonical_manifest["sourceCommit"] != merged_manifest.get("sourceCommit") or
            canonical_manifest.get("packageLayout") != "split-routes" or
            merged_manifest.get("packageLayout") != "merged-routes"):
        raise ValueError("Dual package source/client/layout mismatch.")
    with zipfile.ZipFile(canonical) as old, zipfile.ZipFile(merged) as new:
        if {name.split("/")[0] for name in old.namelist()} != LEGACY_DUAL_LAYOUT:
            raise ValueError("Dual release canonical requires exact legacy eight-root layout.")
        package_id = f"{canonical_manifest['sourceCommit']}:{version}"
        guard = f"if _G.NAGJourneyMergedRouteLayoutVersion ~= '{package_id}' then return end\n".encode("ascii")
        for file in ROUTE_FILES:
            folder = file.removesuffix(".lua") + "Data"
            check_route_toc(old, folder, (file,))
            for name in (file, "LICENSE", "THIRD_PARTY.md"):
                expected = old.read(f"{folder}/{name}")
                if name == file:
                    expected = guard + expected
                if expected != new.read(f"NAGJourneyRoutesData/{name}"):
                    raise ValueError("Dual package route data/license differs.")
        # Core must match except generated layout dispatcher and revision.
        exempt = {"NAGJourney/Guide/NAGJourneyDungeonRoute.lua", "NAGJourney/Guide/Data/Revision.lua"}
        shared = LEGACY_DUAL_LAYOUT & MERGED_LAYOUT
        old_names = {n for n in old.namelist() if n.split("/")[0] in shared} - exempt
        new_names = {n for n in new.namelist() if n.split("/")[0] in shared} - exempt
        if old_names != new_names or any(old.read(n) != new.read(n) for n in old_names):
            raise ValueError("Dual package shared core/terrain/quest steps differs.")
        loader = "NAGJourney/Guide/NAGJourneyDungeonRoute.lua"
        old_loader, new_loader = old.read(loader), new.read(loader)
        merged_marker = b"local ROUTES_ADDON='NAGJourneyRoutesData'"
        split_marker = b"local ROUTES_ADDON=nil"
        if (new_loader.count(merged_marker) != 1 or old_loader.count(split_marker) != 1 or
                new_loader.replace(merged_marker, split_marker) != old_loader or
                new_loader.count(f"local ROUTES_PACKAGE_ID='{package_id}'".encode("ascii")) != 1 or
                b"_G.NAGJourneyMergedRouteLayoutVersion=ROUTES_ADDON and ROUTES_PACKAGE_ID or nil" not in new_loader):
            raise ValueError("Dual package core loader layout mismatch.")
    print("Verified dual release; CurseForge selection remains canonical.")
    return canonical, game_version


def curseforge_request(path, token, directory, *arguments):
    response = directory / "curseforge-response.json"
    # Pass the credential through stdin. Never put it in the URL or command line.
    result = subprocess.run([
        "curl", "-q", "--silent", "--show-error", "--max-time", "120",
        "--proto", "=https", "--header", "@-", "--output", str(response),
        "--write-out", "%{http_code}", *arguments, f"{CURSEFORGE}{path}",
    ], input=f"X-Api-Token: {token}\n", text=True, capture_output=True)
    if result.returncode or not re.fullmatch(r"2\d\d", result.stdout):
        status = result.stdout if re.fullmatch(r"\d{3}", result.stdout) else "unavailable"
        raise ValueError(f"CurseForge request failed (HTTP {status}, curl exit {result.returncode}).")
    return json.loads(response.read_text(encoding="utf-8"))


def resolve_version(versions, name):
    matches = [entry["id"] for entry in versions if entry["name"] == name]
    if len(matches) != 1 or type(matches[0]) is not int or matches[0] <= 0:
        raise ValueError(f"CurseForge must list exactly one game version named {name}.")
    return matches[0]


def reserve_upload(tag):
    # The documented upload API has no idempotency key. Reserve once across
    # event deliveries and manual runs, including ambiguous transport failures.
    reference = f"refs/tags/curseforge-upload/{tag}"
    result = subprocess.run([
        "gh", "api", "--method", "POST", f"repos/{REPOSITORY}/git/refs",
        "-f", f"ref={reference}", "-f", f"sha={os.environ['GITHUB_SHA']}",
    ], capture_output=True)
    if result.returncode:
        raise ValueError(f"Could not reserve {reference}. Check prior runs and repository permissions before retrying.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-local", type=Path)
    parser.add_argument("--tag")
    parser.add_argument("--require-dual", action="store_true")
    args = parser.parse_args()
    if args.verify_local is not None:
        if not args.tag:
            raise ValueError("--verify-local requires --tag.")
        verify_local(args.verify_local, args.tag, args.require_dual)
        return
    if args.tag or args.require_dual:
        raise ValueError("--tag and --require-dual are only for local verification.")
    tag = os.environ.get("RELEASE_TAG", "")
    version_match = TAG.fullmatch(tag)
    if not version_match:
        raise ValueError("Use a stable vX.Y.Z or beta vX.Y.Z-betaN release tag.")
    version = tag[1:]
    beta = bool(version_match[2])
    verify_only = os.environ.get("VERIFY_ONLY", "false") == "true"
    project = os.environ.get("CURSEFORGE_PROJECT_ID", "")
    token = os.environ.get("CURSEFORGE_API_TOKEN", "")
    if not verify_only and not project and not token:
        print("::notice::CurseForge upload is disabled until the project ID and upload token are configured.")
        return
    release = read_release(tag)
    if release["prerelease"] != beta:
        raise ValueError("The release's prerelease flag must match its tag.")
    with tempfile.TemporaryDirectory(prefix="nagjourney-release-") as directory:
        directory = Path(directory)
        names = [entry["name"] for entry in release["assets"]]
        alternate_names = asset_names(version, True)
        counts = [names.count(name) for name in alternate_names]
        if any(counts) and counts != [1, 1, 1]:
            raise ValueError("Merged-route release assets are incomplete or duplicated.")
        package, game_version = download_package(directory, tag, version, dual=any(counts))
        if not re.fullmatch(r"[1-9]\d*", project) or not token or any(c in token for c in "\r\n"):
            message = "Set the CURSEFORGE_PROJECT_ID Actions variable and CURSEFORGE_API_TOKEN Actions secret."
            if verify_only:
                print(message)
                return
            raise ValueError(message)
        version_id = resolve_version(curseforge_request("/game/versions", token, directory), game_version)
        print(f"CurseForge project {project}, game version {game_version} ({version_id}).", flush=True)
        if verify_only:
            return
        metadata = directory / "metadata.json"
        metadata.write_text(json.dumps({
            "changelog": release["body"] or f"NAG Journey {version}",
            "changelogType": "markdown",
            "displayName": f"NAG Journey {version}",
            "gameVersions": [version_id],
            "releaseType": "beta" if beta else "release",
        }), encoding="utf-8")
        reserve_upload(tag)
        result = curseforge_request(f"/projects/{project}/upload-file", token, directory,
                                    "--form", f"metadata=<{metadata}", "--form", f"file=@{package}")
        file_id = result.get("id")
        if type(file_id) is not int or file_id <= 0:
            raise ValueError("CurseForge returned no file ID. Check the project before retrying.")
        print(f"CurseForge accepted {tag} as file {file_id} for review.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        sys.exit(str(error))
