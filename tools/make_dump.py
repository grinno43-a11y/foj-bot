"""
Dump all project SOURCE into reports/full_code_dump.txt.
    python tools/make_dump.py

Excludes runtime state, generated reports, research data, BACKUP FILES and
.foj-* BACKUP FOLDERS.

WHY BACKUPS ARE EXCLUDED
------------------------
splitext("handlers.py.bak_emptywl") yields ".bak_emptywl", not a known
binary extension, so *.bak_* files were walked and dumped as source. One
dump held FOUR copies of backtest_all_pairs.py with different contents and
nothing distinguished the live file, so patches anchored on "the dump"
could target a dead version.

REPORT NOISE
------------
Empty __init__.py is correct, not a defect — never reported.
Same-basename modules in different packages (data/providers/base.py vs
strategy/entries/base.py) are unrelated, not duplicates. A duplicate is
only reported when two files share a basename AND identical content.
"""
import os
import hashlib
from collections import defaultdict
from pathlib import Path


def _is_backup(name: str) -> bool:
    low = name.lower()
    return (".bak" in low
            or low.endswith((".orig", ".rej", ".tmp", "~")))


def _is_backup_dir(name: str) -> bool:
    """Local pre-merge safety snapshots such as .foj-full-fix-backup-20261211-112955/.

    They hold stale copies of live modules (bot/lifecycle.py, strategy/config.py,
    ...), so walking them put dead source in the dump next to the real files.
    Mirrors the .gitignore rule `.foj-*-backup-*/`, but matches the whole
    `.foj-` family so a future snapshot name cannot slip through.
    """
    return name.lower().startswith(".foj-")


def dump_project(root_dir, output_file):
    exclude_dirs = {
        '__pycache__', '.git', '.venv', 'venv', 'env',
        '.idea', '.vscode', '.pytest_cache',
        '_attic', 'logs', 'reports', 'research', 'cache',
        'winner_charts', 'winner_charts_mtf',
    }
    exclude_exts = {
        '.pyc', '.pyo', '.pyd',
        '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.ico',
        '.exe', '.dll', '.so', '.dylib', '.bin',
        '.zip', '.tar', '.gz', '.7z', '.rar',
        '.pptx', '.docx', '.xlsx', '.pdf',
        '.csv', '.parquet', '.pkl', '.npy', '.npz', '.h5', '.hdf5',
        '.db', '.sqlite', '.sqlite3',
        '.sqlite3-wal', '.sqlite3-shm', '.sqlite-wal', '.sqlite-shm',
        '.db-wal', '.db-shm',
        '.mp3', '.mp4', '.wav', '.mov', '.avi',
        '.log', '.pine',
    }
    exclude_names = {'full_code_dump.txt', 'bot_debug_dump.txt'}
    exclude_prefixes = ('bt_',)
    exclude_suffixes = ('-wal', '-shm', '-journal')

    out_abs = os.path.abspath(output_file)
    blocks: list[str] = []
    modules: dict[str, list[tuple[str, str]]] = defaultdict(list)
    empty: list[str] = []
    count = skipped = backups = backup_dirs = 0

    for root, dirs, files in os.walk(root_dir):
        backup_dirs += sum(1 for d in dirs if _is_backup_dir(d))
        dirs[:] = sorted(d for d in dirs
                         if d not in exclude_dirs and not _is_backup_dir(d))
        for file in sorted(files):
            filepath = os.path.join(root, file)
            relpath = os.path.relpath(filepath, root_dir)

            if os.path.abspath(filepath) == out_abs:
                continue
            if _is_backup(file):
                backups += 1
                skipped += 1
                continue
            if (file in exclude_names
                    or file.startswith(exclude_prefixes)
                    or file.endswith(exclude_suffixes)
                    or os.path.splitext(file)[1].lower() in exclude_exts):
                skipped += 1
                continue

            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    content = f.read()
            except Exception as e:
                content = f"<Error reading file: {e}>\n"

            if file == ".env":
                content = "<REDACTED — secret file, not included in dump>\n"

            if not content.strip() and file != "__init__.py":
                empty.append(relpath)
                content = "<EMPTY FILE — zero bytes on disk>\n"

            if file.endswith(".py") and file != "__init__.py":
                digest = hashlib.sha1(content.encode("utf-8")).hexdigest()
                modules[file].append((relpath, digest))

            blocks.append(f"===== FILE: {relpath} =====\n{content}\n")
            count += 1

    # A duplicate is a real COPY: same basename, identical bytes.
    dupes: dict[str, list[str]] = {}
    for name, entries in modules.items():
        if len(entries) < 2:
            continue
        by_hash: dict[str, list[str]] = defaultdict(list)
        for rel, h in entries:
            by_hash[h].append(rel)
        for paths in by_hash.values():
            if len(paths) > 1:
                dupes[name] = paths
                break

    header = [
        "===== DUMP MANIFEST =====",
        f"files: {count}   skipped: {skipped}   backups excluded: {backups}"
        f"   backup dirs excluded: {backup_dirs}",
    ]
    if empty:
        header.append(f"EMPTY FILES ({len(empty)}): " + ", ".join(empty))
    if dupes:
        header.append("!! IDENTICAL COPIES (same name, same bytes):")
        for name, paths in sorted(dupes.items()):
            header.append(f"!!   {name}: " + " | ".join(paths))
    header.append("=========================")

    Path(output_file).parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, 'w', encoding='utf-8') as out:
        out.write("\n".join(header) + "\n\n")
        out.write("\n".join(blocks))

    print(f"Dumped {count} files to {output_file}")
    print(f"  skipped {skipped} by name/prefix/suffix/extension "
          f"({backups} of them backups); {backup_dirs} .foj-* backup "
          f"folder(s) not walked")
    if empty:
        print(f"  EMPTY ({len(empty)}): " + ", ".join(empty))
    else:
        print("  no unexpected empty files")
    if dupes:
        print("  !! IDENTICAL COPIES:")
        for name, paths in sorted(dupes.items()):
            print(f"     {name}: " + " | ".join(paths))


if __name__ == "__main__":
    root = Path.cwd()
    output = root / "reports" / "full_code_dump.txt"
    print(f"Scanning {root} ...")
    dump_project(str(root), str(output))
    print("Done.")