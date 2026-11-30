"""Build a portable ZIP and atomically select a clean local marketplace snapshot."""
import argparse
import ast
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import zipfile


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
MANIFEST = Path(".agents/plugins/marketplace.json")
PLUGIN = Path("plugins/codex-usage-meter")


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def declared_version(source):
    for statement in ast.parse(source).body:
        if isinstance(statement, ast.Assign):
            target = statement.targets[0]
            if isinstance(target, ast.Name) and target.id == "VERSION":
                return ast.literal_eval(statement.value)
    raise ValueError("Missing VERSION in meter.py")


def publish_snapshot(snapshot, release):
    for attempt in range(7):
        try:
            snapshot.rename(release)
            return
        except FileExistsError:
            if release.is_dir():
                return  # Concurrent builds of a commit have identical contents.
            raise
        except PermissionError as error:
            if release.is_dir():
                return
            # On Windows a freshly extracted file can briefly block its parent's rename.
            if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 6:
                raise
            time.sleep(.1 * 2**attempt)


def package(revision=None):
    if revision is None and git("status", "--porcelain", "--untracked-files=all", "--",
                                MANIFEST.as_posix(), PLUGIN.as_posix()).strip():
        raise SystemExit("Plugin sources differ from HEAD. Commit the intended changes or pass --revision <release commit>.")
    commit = git("rev-parse", "--verify", "--end-of-options", f"{revision or 'HEAD'}^{{commit}}").decode("ascii").strip()
    DIST.mkdir(exist_ok=True)
    marketplace = DIST / "marketplace"
    release = marketplace / "releases" / commit
    with tempfile.TemporaryDirectory(dir=DIST) as folder:
        temp = Path(folder)
        archive = temp / "plugin.zip"
        git("archive", "--format=zip", f"--output={archive}", commit, "--",
            MANIFEST.as_posix(), PLUGIN.as_posix())
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read(MANIFEST.as_posix()))
            entry = next(p for p in manifest["plugins"] if p["name"] == PLUGIN.name)
            if entry["source"] != {"source": "local", "path": "./" + PLUGIN.as_posix()}:
                raise ValueError("Marketplace path does not match the packaged plugin")
            metadata = json.loads(bundle.read((PLUGIN / ".codex-plugin/plugin.json").as_posix()))
            portable = json.loads(bundle.read((PLUGIN / "plugin.json").as_posix()))
            version = metadata["version"]
            runtime_version = declared_version(bundle.read((PLUGIN / "meter.py").as_posix()))
            if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}(?:[-+][0-9A-Za-z.+-]+)?", version):
                raise ValueError(f"Invalid plugin version {version!r}")
            if portable["version"] != version or runtime_version != version:
                raise ValueError("Versions in meter.py and the two plugin manifests must match")
            unpacked = temp / "snapshot"
            bundle.extractall(unpacked)

        # The running installation can keep reading the previous release during a build.
        release.parent.mkdir(parents=True, exist_ok=True)
        if not release.exists():
            publish_snapshot(unpacked, release)
        destination = DIST / f"codex-tokeny1-meter-v{version}.zip"
        archive.replace(destination)
        entry["source"]["path"] = "./" + (release / PLUGIN).relative_to(marketplace).as_posix()
        current = marketplace / MANIFEST
        current.parent.mkdir(parents=True, exist_ok=True)
        pointer = temp / "marketplace.json"
        pointer.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8", newline="\n")
        pointer.replace(current)
    print(f"{version} ({commit[:12]})\n{destination}\n{marketplace}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", help="package the named commit even when the working tree has changes")
    package(parser.parse_args().revision)
