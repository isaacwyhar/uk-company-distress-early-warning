"""Step 4 tests: the GitHub Actions workflow file is valid and safe.

We cannot run GitHub's servers locally, but we can check the file parses
and contains what we expect, so a typo is caught before pushing.
"""

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "daily-accounts.yml"


def load_workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_runs_on_a_daily_schedule_and_manually():
    wf = load_workflow()
    # Quirk: old-style YAML reads the bare word `on` as the boolean True.
    triggers = wf.get("on", wf.get(True))
    assert triggers["schedule"][0]["cron"] == "0 10 * * *"
    assert "workflow_dispatch" in triggers


def test_runs_tests_before_the_ingest():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    commands = [s.get("run", "") for s in steps]
    test_step = next(i for i, c in enumerate(commands) if c.startswith("pytest"))
    ingest_step = next(i for i, c in enumerate(commands) if "distress_radar.ingest_accounts" in c)
    assert test_step < ingest_step


def test_api_key_comes_from_secrets_not_hardcoded():
    wf = load_workflow()
    assert wf["jobs"]["ingest"]["env"]["COMPANIES_HOUSE_API_KEY"] == "${{ secrets.COMPANIES_HOUSE_API_KEY }}"
    # Only "contents" (Release backups) and "actions" (keep-alive); nothing else.
    assert wf["permissions"] == {"contents": "write", "actions": "write"}


def test_env_file_is_git_ignored():
    gitignore = (Path(__file__).parents[1] / ".gitignore").read_text().splitlines()
    assert ".env" in gitignore


def test_profile_lookup_runs_after_ingest_and_before_saving():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    names = [s.get("run", "") + s.get("uses", "") for s in steps]
    ingest = next(i for i, c in enumerate(names) if "distress_radar.ingest_accounts" in c)
    profiles = next(i for i, c in enumerate(names) if "distress_radar.company_profile --from-db" in c)
    save = next(i for i, c in enumerate(names) if c.startswith("actions/cache/save"))
    assert ingest < profiles < save
    # An API problem must not throw away the day's accounts.
    assert steps[profiles]["continue-on-error"] is True


def test_filing_lookup_runs_after_profiles_and_before_recording_levels():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    names = [s.get("run", "") + s.get("uses", "") for s in steps]
    profiles = next(i for i, c in enumerate(names) if "distress_radar.company_profile --from-db" in c)
    filings = next(i for i, c in enumerate(names) if "distress_radar.filing_history --from-db" in c)
    record = next(i for i, c in enumerate(names) if "distress_radar.status_changes --record" in c)
    assert profiles < filings < record     # today's levels include today's lookups
    assert steps[filings]["continue-on-error"] is True


def test_release_backup_only_on_main_and_restore_only_without_cache():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    by_run = {s.get("run", ""): s for s in steps}
    restore = by_run["python -m distress_radar.backup restore"]
    upload = by_run["python -m distress_radar.backup upload"]
    assert restore["if"] == "steps.cache.outputs.cache-matched-key == ''"
    assert upload["if"] == "github.ref == 'refs/heads/main'"
    runs = [s.get("run", "") for s in steps]
    # Restore before the ingest; back up after it.
    assert runs.index("python -m distress_radar.backup restore") < runs.index("python -m distress_radar.ingest_accounts")
    assert runs.index("python -m distress_radar.ingest_accounts") < runs.index("python -m distress_radar.backup upload")


def test_warning_levels_recorded_after_profiles_and_before_saving():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    names = [s.get("run", "") + s.get("uses", "") for s in steps]
    profiles = next(i for i, c in enumerate(names) if "distress_radar.company_profile --from-db" in c)
    record = next(i for i, c in enumerate(names) if "distress_radar.status_changes --record" in c)
    save = next(i for i, c in enumerate(names) if c.startswith("actions/cache/save"))
    # After the profiles (so today's statuses count), before the save (so it is kept).
    assert profiles < record < save
    assert steps[record]["continue-on-error"] is True


def test_keep_alive_only_on_main_and_never_fails_the_run():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    keep_alive = next(s for s in steps if "/actions/workflows/daily-accounts.yml/enable" in s.get("run", ""))
    assert keep_alive["run"].startswith("gh api --method PUT")
    assert keep_alive["if"] == "github.ref == 'refs/heads/main'"
    assert keep_alive["continue-on-error"] is True
    # The file name in the API call must match this workflow's real file name.
    assert WORKFLOW.name in keep_alive["run"]


def test_dashboard_is_built_after_saving_and_never_fails_the_run():
    job = load_workflow()["jobs"]["ingest"]
    steps = job["steps"]
    names = [s.get("run", "") + s.get("uses", "") for s in steps]
    save = next(i for i, c in enumerate(names) if c.startswith("actions/cache/save"))
    build = next(i for i, c in enumerate(names) if c == "python -m distress_radar.dashboard")
    package = next(i for i, c in enumerate(names) if c.startswith("actions/upload-pages-artifact"))
    # Today's data is safely saved before the page is built, then packaged.
    assert save < build < package
    assert steps[build]["continue-on-error"] is True
    assert steps[package]["with"]["path"] == "site"
    assert steps[package]["if"] == "steps.dashboard.outcome == 'success'"
    assert job["outputs"]["dashboard"] == "${{ steps.dashboard.outcome }}"


def test_only_main_publishes_and_only_the_publish_job_gets_pages_rights():
    jobs = load_workflow()["jobs"]
    publish = jobs["publish"]
    assert publish["needs"] == "ingest"
    assert publish["if"] == "github.ref == 'refs/heads/main' && needs.ingest.outputs.dashboard == 'success'"
    assert publish["permissions"] == {"pages": "write", "id-token": "write"}
    assert publish["environment"]["name"] == "github-pages"
    assert publish["steps"][-1]["uses"].startswith("actions/deploy-pages@")
    # The data job never gets the Pages rights.
    assert "permissions" not in jobs["ingest"]


def test_power_bi_files_are_published_with_the_page():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    names = [s.get("run", "") + s.get("uses", "") for s in steps]
    build = names.index("python -m distress_radar.dashboard")
    export = names.index("python -m distress_radar.powerbi_export --out site/data")
    package = next(i for i, c in enumerate(names) if c.startswith("actions/upload-pages-artifact"))
    # Built after the page, inside site/ so it is packaged and published with it.
    assert build < export < package
    assert steps[export]["continue-on-error"] is True


def test_names_are_filled_in_after_the_ingest_and_never_fail_the_run():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    names = [s.get("run", "") + s.get("uses", "") for s in steps]
    ingest = next(i for i, c in enumerate(names) if "distress_radar.ingest_accounts" in c)
    backfill = next(i for i, c in enumerate(names) if "distress_radar.backfill_names" in c)
    save = next(i for i, c in enumerate(names) if c.startswith("actions/cache/save"))
    assert ingest < backfill < save
    assert steps[backfill]["continue-on-error"] is True


def test_monthly_snapshot_is_loaded_before_the_lookups_and_never_fails_the_run():
    steps = load_workflow()["jobs"]["ingest"]["steps"]
    names = [s.get("run", "") + s.get("uses", "") for s in steps]
    ingest = next(i for i, c in enumerate(names) if "distress_radar.ingest_accounts" in c)
    snapshot = next(i for i, c in enumerate(names) if "distress_radar.company_snapshot" in c)
    profiles = next(i for i, c in enumerate(names) if "distress_radar.company_profile" in c)
    save = next(i for i, c in enumerate(names) if c.startswith("actions/cache/save"))
    # After the ingest (so new companies are known), before the API lookups
    # and before the database is saved for the next run.
    assert ingest < snapshot < profiles < save
    assert steps[snapshot]["continue-on-error"] is True
    assert steps[snapshot]["timeout-minutes"] <= 30
