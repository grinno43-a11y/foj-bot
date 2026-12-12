"""tools/make_dump.py must dump live source only.

Local safety snapshots (.foj-<label>-backup-<stamp>/) hold older copies of
live modules; if they are walked, patches anchored on "the dump" can target a
dead version of bot/lifecycle.py or strategy/config.py.
"""
from __future__ import annotations

from tools.make_dump import _is_backup_dir, dump_project


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_tree(root):
    _write(root / "strategy" / "config.py", "H4_SWING_LOOKBACK = 8  # LIVE\n")
    _write(root / ".env", "TELEGRAM_BOT_TOKEN=super-secret-token\n")
    for snap in (".foj-full-fix-backup-20261211-112955",
                 ".foj-h1-regime-backup-20261211-110858"):
        _write(root / snap / "strategy" / "config.py",
               "H4_SWING_LOOKBACK = 3  # STALE-BACKUP\n")
        _write(root / snap / "tools" / "backtest_all_pairs.py", "# STALE-BACKUP\n")


def test_backup_dir_predicate():
    assert _is_backup_dir(".foj-full-fix-backup-20261211-112955")
    assert _is_backup_dir(".FOJ-h1-regime-backup-20261211-110858")
    assert not _is_backup_dir("strategy")
    assert not _is_backup_dir(".foj")            # not the .foj- family
    assert not _is_backup_dir("foj-github-staging")


def test_dump_skips_foj_backup_folders(tmp_path):
    root, out = tmp_path / "proj", tmp_path / "out" / "dump.txt"
    _build_tree(root)
    dump_project(str(root), str(out))
    text = out.read_text(encoding="utf-8")

    assert "===== FILE: " + str(root.joinpath("strategy", "config.py")
                                .relative_to(root)) + " =====" in text
    assert "# LIVE" in text
    assert "STALE-BACKUP" not in text
    assert ".foj-" not in text.replace("backup dirs excluded", "")


def test_dump_counts_backup_folders_and_never_leaks_env(tmp_path):
    root, out = tmp_path / "proj", tmp_path / "dump.txt"
    _build_tree(root)
    dump_project(str(root), str(out))
    text = out.read_text(encoding="utf-8")

    assert "backup dirs excluded: 2" in text.splitlines()[1]
    assert "super-secret-token" not in text
    assert "<REDACTED" in text


def test_dump_reports_no_duplicate_when_backups_are_excluded(tmp_path):
    """The old failure mode: a live file and its backup copy both dumped."""
    root, out = tmp_path / "proj", tmp_path / "dump.txt"
    _write(root / "strategy" / "config.py", "X = 1\n")
    _write(root / ".foj-a-backup-1" / "strategy" / "config.py", "X = 1\n")
    dump_project(str(root), str(out))
    assert "IDENTICAL COPIES" not in out.read_text(encoding="utf-8")
