"""Build an independently verified copy of selected levels with readable media names."""
import argparse
from collections import defaultdict
from hashlib import file_digest
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import indexer, indexer_lower


def rename_plan(manifest):
    changes = {}
    for item in manifest["audio"]:
        number = ".".join(f"{int(n):02}" for n in item["label"].split("."))
        src = Path(item["rel_path"])
        changes[src] = src.with_name(f"{item['book'].upper()} {number}.mp3")
    for pos, item in enumerate(manifest["video"], 1):
        title = re.sub(r'[<>:"/\\|?*\x00-\x1f·]+', " ", item["label"])
        stem = f"{pos:03} - " + " ".join(title.split())[:85].rstrip(". ")
        for field in ("rel_path", "sub_rel_path", "sub_vtt_rel_path"):
            if not item.get(field):
                continue
            src = Path(item[field])
            if src.parent.name != "Video":
                continue  # Keep CPT documents and their internal references intact.
            suffix = " - Subtitles" if src.stem.endswith("_sub") else ""
            changes[src] = src.with_name(stem + suffix + src.suffix)
    return changes


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").digest()


def copy_level(module, meta, source, stage):
    folder = source / meta["folder_name"]
    files = []
    for path in [folder, *folder.rglob("*")]:
        if path.is_symlink() or path.resolve(strict=True) != path or path.name == indexer.MEDIA_NAMES:
            raise ValueError(f"Expected original files without links or mappings: {path}")
        if path.is_file():
            files.append(path.relative_to(source))
    manifest, _ = module.build_level(meta, source)
    changes = rename_plan(manifest)
    if changes.keys() - set(files):
        raise ValueError("Missing media in source")
    targets = {changes.get(p, p).as_posix().casefold() for p in files}
    if len(targets) != len(files):
        raise ValueError("Filename collision")
    size = sum((source / p).stat().st_size for p in files)
    if size + 512 * 1024**2 > shutil.disk_usage(stage).free:
        raise OSError("Not enough free space for this level")
    aliases = defaultdict(dict)
    for old in files:
        new = changes.get(old, old)
        dest = stage / new
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / old, dest)
        if digest(dest) != digest(source / old):
            raise OSError(f"Copy mismatch: {old}")
        if old != new:
            aliases[dest.parent][new.name] = old.name
    for directory, names in aliases.items():
        (directory / indexer.MEDIA_NAMES).write_text(
            json.dumps(names, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf8")
    for item in manifest["audio"] + manifest["video"]:
        for key in ("rel_path", "sub_rel_path", "sub_vtt_rel_path"):
            if item.get(key) and Path(item[key]) in changes:
                item[key] = changes[Path(item[key])].as_posix()
    actual, _ = module.build_level(meta, stage)
    if actual != manifest:
        raise ValueError(f"Index mismatch in {folder.name}: {[k for k in manifest if manifest[k] != actual.get(k)]}")
    print(folder.name, len(files), size, len(changes), "verified", flush=True)


def build(source, target, levels):
    source = source.resolve(strict=True)
    target = target.resolve()
    if target.exists() or target.is_relative_to(source):
        raise ValueError("Choose a new folder outside the library")
    selected = [(module, meta) for module, metas in
                ((indexer_lower, indexer_lower.LOWER_LEVELS), (indexer, indexer.LEVELS))
                for meta in metas if int(meta["folder_name"][:2]) in levels]
    if not selected or any(not (source / meta["folder_name"] / "Student's Book.pdf").is_file()
                           for _, meta in selected):
        raise ValueError("Missing level")
    target.parent.mkdir(parents=True, exist_ok=True)
    previous = indexer._CURRENT_ROOT
    try:
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp) / "Library"
            stage.mkdir()
            for module, meta in selected:
                copy_level(module, meta, source, stage)
            stage.rename(target)
    finally:
        indexer._reset_current_root(previous)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--level", type=int, choices=range(1, 9), action="append", required=True)
    args = parser.parse_args()
    build(args.source, args.target, args.level)
