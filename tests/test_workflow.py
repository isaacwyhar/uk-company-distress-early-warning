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
    assert wf["permissions"] == {"contents": "read"}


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
