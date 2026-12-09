"""Week 3, step 1 tests: database backups in a GitHub Release.

GitHub itself is replaced by a small fake, so no network or token is needed.
"""

from datetime import date
from pathlib import Path

import pytest

from distress_radar import backup
from distress_radar.backup import (
    backup_name,
    backup_names,
    compress,
    decompress,
    names_to_delete,
    row_count,
)
from distress_radar.db import get_connection, save_accounts


def make_db(path, rows=2):
    con = get_connection(path)
    save_accounts(con, [{"source_file": f"{i}.html", "company_number": f"0000000{i}",
                         "bulk_date": date(2026, 12, 1)} for i in range(rows)])
    con.close()


def test_backup_name_is_dated():
    assert backup_name(date(2026, 12, 9)) == "distress-2026-12-09.duckdb.gz"


def test_only_backups_newest_first():
    names = ["notes.txt", "distress-2026-12-01.duckdb.gz", "distress-2026-12-09.duckdb.gz"]
    assert backup_names(names) == ["distress-2026-12-09.duckdb.gz", "distress-2026-12-01.duckdb.gz"]


def test_keeps_newest_seven():
    names = [backup_name(date(2026, 12, d)) for d in range(1, 11)]  # 1..10 Dec
    assert names_to_delete(names) == [backup_name(date(2026, 12, d)) for d in (3, 2, 1)]
    assert names_to_delete(names[:7]) == []


def test_compress_and_decompress_give_the_same_database(tmp_path):
    make_db(tmp_path / "a.duckdb", rows=3)
    compress(tmp_path / "a.duckdb", tmp_path / "a.gz")
    decompress(tmp_path / "a.gz", tmp_path / "b.duckdb")
    assert row_count(tmp_path / "b.duckdb") == 3


def test_row_count_of_missing_database_is_zero(tmp_path):
    assert row_count(tmp_path / "nothing.duckdb") == 0


class FakeRelease:
    """Pretends to be `gh release ...`: keeps 'uploaded' files in a folder."""

    def __init__(self, folder):
        self.folder = folder
        self.exists = False

    def __call__(self, *args):
        command = args[:2]
        if command == ("release", "view"):
            if not self.exists:
                raise RuntimeError("gh release view failed: release not found")
            if "assets" in args:
                names = [p.name for p in self.folder.iterdir()]
                return '{"assets": [%s]}' % ", ".join(f'{{"name": "{n}"}}' for n in names)
            return "{}"
        if command == ("release", "create"):
            self.exists = True
        elif command == ("release", "upload"):      # gh release upload TAG FILE --clobber
            src = Path(args[3])
            (self.folder / src.name).write_bytes(src.read_bytes())
        elif command == ("release", "delete-asset"):  # gh release delete-asset TAG NAME --yes
            (self.folder / args[3]).unlink()
        elif command == ("release", "download"):    # gh release download TAG --pattern NAME --dir DIR
            name, dest = args[4], Path(args[6])
            (dest / name).write_bytes((self.folder / name).read_bytes())
        return ""


@pytest.fixture
def fake_github(tmp_path, monkeypatch):
    store = tmp_path / "release"
    store.mkdir()
    fake = FakeRelease(store)
    monkeypatch.setattr(backup, "gh", fake)
    return store


def test_upload_then_restore_round_trip(tmp_path, fake_github):
    make_db(tmp_path / "live.duckdb", rows=5)
    backup.upload(tmp_path / "live.duckdb", day=date(2026, 12, 9))
    assert [p.name for p in fake_github.iterdir()] == ["distress-2026-12-09.duckdb.gz"]

    # A new runner with no database: restore brings the 5 rows back.
    assert backup.restore(tmp_path / "new" / "distress.duckdb") == "distress-2026-12-09.duckdb.gz"
    assert row_count(tmp_path / "new" / "distress.duckdb") == 5


def test_upload_rotates_old_copies(tmp_path, fake_github):
    make_db(tmp_path / "live.duckdb")
    for day in range(1, 10):  # 9 daily runs
        backup.upload(tmp_path / "live.duckdb", day=date(2026, 12, day))
    names = sorted(p.name for p in fake_github.iterdir())
    assert len(names) == 7
    assert names[0] == "distress-2026-12-03.duckdb.gz"


def test_refuses_to_back_up_an_empty_database(tmp_path, fake_github):
    with pytest.raises(SystemExit):
        backup.upload(tmp_path / "empty.duckdb", day=date(2026, 12, 9))
    assert list(fake_github.iterdir()) == []


def test_restore_with_no_backups_starts_empty(tmp_path, fake_github):
    assert backup.restore(tmp_path / "distress.duckdb") is None
    assert not (tmp_path / "distress.duckdb").exists()
