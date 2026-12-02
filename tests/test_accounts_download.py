"""Step 2 tests: finding the latest daily file (no internet needed)."""

from datetime import date

from distress_radar.accounts_download import download_file, find_daily_files, latest_daily_file

# A cut-down copy of the Companies House download page.
FAKE_PAGE = """
<li><a href="Accounts_Bulk_Data-2026-11-28.zip">Accounts_Bulk_Data-2026-11-28.zip (152.5MiB)</a></li>
<li><a href="Accounts_Bulk_Data-2026-12-01.zip">Accounts_Bulk_Data-2026-12-01.zip (375.4MiB)</a></li>
<li><a href="Accounts_Monthly_Data-October2026.zip">Accounts_Monthly_Data-October2026.zip</a></li>
"""


def test_find_daily_files_ignores_monthly_archive():
    files = find_daily_files(FAKE_PAGE)
    assert set(files) == {date(2026, 11, 28), date(2026, 12, 1)}


def test_latest_daily_file_picks_newest_date():
    assert latest_daily_file(FAKE_PAGE) == (date(2026, 12, 1), "Accounts_Bulk_Data-2026-12-01.zip")


def test_download_skips_existing_file(tmp_path):
    # tmp_path = an empty temporary folder pytest creates for this test.
    existing = tmp_path / "already_here.zip"
    existing.write_bytes(b"old")
    # The URL is never contacted because the file already exists.
    assert download_file("https://example.invalid/x.zip", existing) == existing
    assert existing.read_bytes() == b"old"
