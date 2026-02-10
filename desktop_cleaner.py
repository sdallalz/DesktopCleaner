from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Optional

from watchdog.events import FileSystemEventHandler, FileSystemEvent
from watchdog.observers import Observer


# -----------------------
# Config (edit if you want)
# -----------------------

DEFAULT_RULES: Dict[str, Iterable[str]] = {
    "Images": (".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tiff", ".svg"),
    "Videos": (".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"),
    "Audio": (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"),
    "Docs": (".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".txt", ".rtf", ".md"),
    "Archives": (".zip", ".rar", ".7z", ".tar", ".gz"),
    "Apps": (".dmg", ".pkg", ".app", ".exe", ".msi"),
}

IGNORE_NAMES = {
    ".ds_store",
}
IGNORE_PREFIXES = (
    "~$",          # MS Office temp files
    ".~",          # some temp files
)
IGNORE_SUFFIXES = (
    ".crdownload", # Chrome incomplete
    ".download",   # Safari incomplete
    ".part",       # Firefox incomplete
    ".tmp",
)

# If you want the cleaner folders to live inside a single folder:
# Desktop/Cleaned/Images, Desktop/Cleaned/Docs, ...
DEFAULT_BUCKET_ROOT_NAME = "Cleaned"


# -----------------------
# Helpers
# -----------------------

def is_ignored(path: Path) -> bool:
    name = path.name.lower()
    if name in IGNORE_NAMES:
        return True
    if any(path.name.startswith(p) for p in IGNORE_PREFIXES):
        return True
    if any(path.name.endswith(s) for s in IGNORE_SUFFIXES):
        return True
    return False


def ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)


def unique_destination(dest_dir: Path, filename: str) -> Path:
    """
    If dest already has filename, produce 'name (1).ext', 'name (2).ext', etc.
    """
    base = Path(filename).stem
    ext = Path(filename).suffix
    candidate = dest_dir / filename
    counter = 1
    while candidate.exists():
        candidate = dest_dir / f"{base} ({counter}){ext}"
        counter += 1
    return candidate


def detect_bucket(file_path: Path, rules: Dict[str, Iterable[str]]) -> str:
    ext = file_path.suffix.lower()
    for bucket, exts in rules.items():
        if ext in exts:
            return bucket
    return "Other"


def stable_file(path: Path, checks: int = 3, delay: float = 0.25) -> bool:
    """
    Helps avoid moving a file while it is still downloading/copying.
    Checks whether file size is stable across a few reads.
    """
    try:
        prev = path.stat().st_size
        for _ in range(checks):
            time.sleep(delay)
            now = path.stat().st_size
            if now != prev:
                prev = now
            else:
                # stable this round; continue checking
                pass
        # if it still exists, assume stable enough
        return path.exists()
    except FileNotFoundError:
        return False


@dataclass
class CleanerConfig:
    watch_dir: Path
    bucket_root: Path
    dry_run: bool
    rules: Dict[str, Iterable[str]]


class DesktopCleaner(FileSystemEventHandler):
    def __init__(self, cfg: CleanerConfig) -> None:
        self.cfg = cfg
        super().__init__()

    def on_created(self, event: FileSystemEvent) -> None:
        self._handle(event)

    def on_moved(self, event: FileSystemEvent) -> None:
        self._handle(event)

    def on_modified(self, event: FileSystemEvent) -> None:
        # optional: you can enable if you want more aggressive handling
        return

    def _handle(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return

        src_path = Path(getattr(event, "dest_path", None) or event.src_path)

        # Only handle direct children of watch_dir (avoid infinite moving loops)
        try:
            if src_path.parent.resolve() != self.cfg.watch_dir.resolve():
                return
        except Exception:
            return

        if is_ignored(src_path):
            return

        # Don’t try to move something that isn’t there yet / still copying
        if not src_path.exists():
            return
        if not stable_file(src_path):
            return

        bucket = detect_bucket(src_path, self.cfg.rules)
        dest_dir = self.cfg.bucket_root / bucket
        ensure_dir(dest_dir)

        dest_path = unique_destination(dest_dir, src_path.name)

        logging.info("Move: %s -> %s", src_path, dest_path)

        if self.cfg.dry_run:
            return

        try:
            shutil.move(str(src_path), str(dest_path))
        except Exception as e:
            logging.warning("Failed to move %s: %s", src_path, e)


def clean_existing(cfg: CleanerConfig) -> None:
    handler = DesktopCleaner(cfg)
    for item in cfg.watch_dir.iterdir():
        if item.is_dir():
            continue
        fake_event = type("E", (), {"is_directory": False, "src_path": str(item)})
        handler._handle(fake_event)  # reuse same logic


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Desktop Cleaner: auto-sort files into folders.")
    p.add_argument(
        "--watch",
        type=str,
        default=str(Path.home() / "Desktop"),
        help="Folder to watch (default: ~/Desktop)",
    )
    p.add_argument(
        "--root",
        type=str,
        default=None,
        help=f"Where to create category folders (default: <watch>/{DEFAULT_BUCKET_ROOT_NAME})",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would happen, but do not move anything.",
    )
    p.add_argument(
        "--once",
        action="store_true",
        help="Clean existing files once and exit (no watching).",
    )
    p.add_argument(
        "--log",
        type=str,
        default="INFO",
        help="Logging level: DEBUG, INFO, WARNING, ERROR",
    )
    return p


def main() -> int:
    args = build_arg_parser().parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)s | %(message)s",
    )

    watch_dir = Path(args.watch).expanduser()
    if not watch_dir.exists() or not watch_dir.is_dir():
        logging.error("Watch directory not found: %s", watch_dir)
        return 2

    bucket_root = Path(args.root).expanduser() if args.root else (watch_dir / DEFAULT_BUCKET_ROOT_NAME)

    cfg = CleanerConfig(
        watch_dir=watch_dir,
        bucket_root=bucket_root,
        dry_run=bool(args.dry_run),
        rules=DEFAULT_RULES,
    )

    ensure_dir(cfg.bucket_root)

    if args.once:
        clean_existing(cfg)
        return 0

    event_handler = DesktopCleaner(cfg)
    observer = Observer()
    observer.schedule(event_handler, str(cfg.watch_dir), recursive=False)
    observer.start()

    logging.info("Watching: %s", cfg.watch_dir)
    logging.info("Sorting into: %s", cfg.bucket_root)
    logging.info("Dry run: %s", cfg.dry_run)

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        logging.info("Stopping...")
        observer.stop()
    observer.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
