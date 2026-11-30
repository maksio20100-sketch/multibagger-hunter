"""The GitHub Actions workflows and requirement files, checked as text and as structure: least privilege, pinned actions and dependencies, no active
schedule, a dry-run that cannot write, a publish job that needs three independent conditions, no secrets anywhere except named environment variables."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
yaml = pytest.importorskip("yaml")


def load(name):
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def text(name):
    return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def triggers(doc):
    return doc.get("on", doc.get(True))                 # PyYAML reads the key `on` as the boolean True


def steps(doc, job):
    return doc["jobs"][job]["steps"]


def test_the_expected_workflows_exist_and_parse():
    assert {p.name for p in WORKFLOWS} >= {"ci.yml", "pipeline.yml", "pipeline-watchdog.yml", "m0-sec-spike.yml"}
    for p in WORKFLOWS:
        assert isinstance(yaml.safe_load(p.read_text(encoding="utf-8")), dict)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_full_commit_and_checkouts_keep_no_token(path):
    body = path.read_text(encoding="utf-8")
    uses = re.findall(r"uses:\s*(\S+)", body)
    assert uses
    for u in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u), f"{u} is not pinned to a full commit SHA"
    assert body.count("actions/checkout@") == body.count("persist-credentials: false")


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_dangerous_triggers_and_no_expression_is_pasted_into_a_shell_script(path):
    body = path.read_text(encoding="utf-8")
    assert "pull_request_target" not in body and "workflow_run" not in body
    doc = yaml.safe_load(body)
    for job in doc["jobs"].values():
        assert "timeout-minutes" in job, "every job has a time limit"
        for step in job["steps"]:
            if "run" in step:
                assert "${{" not in step["run"], "an expression inside a shell script can be injected into; pass it through env instead"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_secrets_appear_only_as_values_of_named_step_environment_variables(path):
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if "secrets." in line and not line.lstrip().startswith("#"):
            assert re.fullmatch(r"\s+(SEC_USER_AGENT): \$\{\{ secrets\.SEC_USER_AGENT \}\}", line), f"{path.name}:{number}: {line}"


def test_the_pipeline_workflow_is_manual_and_has_no_active_schedule():
    doc = load("pipeline.yml")
    assert set(triggers(doc)) == {"workflow_dispatch"}
    assert not re.search(r"^\s*schedule:", text("pipeline.yml"), re.M) and not re.search(r"^\s*-?\s*cron:", text("pipeline.yml"), re.M)
    assert not re.search(r"^\s*schedule:", text("pipeline-watchdog.yml"), re.M)
    assert triggers(doc)["workflow_dispatch"]["inputs"]["mode"]["default"] == "dry-run"
    assert set(triggers(load("pipeline-watchdog.yml"))) == {"workflow_dispatch"}


def test_the_dry_run_job_cannot_write_and_publish_needs_three_independent_conditions():
    doc = load("pipeline.yml")
    assert doc["permissions"] == {}                                           # nothing by default
    assert doc["jobs"]["dry-run"]["permissions"] == {"contents": "read"}
    assert doc["jobs"]["publish"]["permissions"] == {"contents": "write"}      # and nothing else: no issues, pull-requests, actions, id-token, packages...
    condition = doc["jobs"]["publish"]["if"]
    assert "inputs.mode == 'publish'" in condition and "github.ref == 'refs/heads/main'" in condition and "vars.PIPELINE_PUBLISH_ENABLED == 'true'" in condition
    assert "inputs.mode == 'dry-run'" in doc["jobs"]["dry-run"]["if"]
    assert "--mode dry-run" in str(steps(doc, "dry-run")[-1]["run"]) and "--mode publish" in str(steps(doc, "publish")[-1]["run"])
    assert "--mode publish" not in text("pipeline.yml").split("  publish:")[0]


def test_concurrency_is_serialised_and_never_cancels_a_publication_half_way():
    doc = load("pipeline.yml")
    assert doc["concurrency"] == {"group": "m2-pipeline", "cancel-in-progress": False}


def test_the_pipeline_runs_on_python_312_with_hash_verified_dependencies_and_the_exact_commit():
    for name, job in (("pipeline.yml", "dry-run"), ("pipeline.yml", "publish"), ("pipeline-watchdog.yml", "watchdog"), ("ci.yml", "tests")):
        doc = load(name)
        setups = [s for s in steps(doc, job) if "setup-python" in s.get("uses", "")]
        assert setups and setups[0]["with"]["python-version"] == "3.12", name
        installs = " ".join(s.get("run", "") for s in steps(doc, job))
        assert "--require-hashes" in installs and "requirements-pipeline.txt" in installs, name
    for job in ("dry-run", "publish"):
        assert '--expect-commit "$GITHUB_SHA"' in steps(load("pipeline.yml"), job)[-1]["run"]


def test_the_git_token_is_the_workflows_own_short_lived_token_given_to_one_step_only():
    for name, job in (("pipeline.yml", "dry-run"), ("pipeline.yml", "publish"), ("pipeline-watchdog.yml", "watchdog")):
        with_token = [s for s in steps(load(name), job) if "PIPELINE_GIT_TOKEN" in s.get("env", {})]
        assert len(with_token) == 1 and with_token[0]["env"]["PIPELINE_GIT_TOKEN"] == "${{ github.token }}"
    assert "secrets.GITHUB_TOKEN" not in text("pipeline.yml")                 # no stored token, no personal access token


def test_ci_is_read_only_uses_no_secrets_and_runs_the_whole_suite():
    doc = load("ci.yml")
    assert doc["permissions"] == {"contents": "read"} and "secrets." not in text("ci.yml")
    assert "pytest" in steps(doc, "tests")[-1]["run"]


def test_the_pipeline_requirements_are_exact_and_every_one_has_a_hash():
    body = (ROOT / "requirements-pipeline.txt").read_text(encoding="utf-8")
    entries = re.findall(r"^([A-Za-z0-9_.-]+)==([\w.]+) \\\n((?:\s+--hash=sha256:[0-9a-f]{64}(?: \\)?\n?)+)", body, re.M)
    names = {n.lower() for n, _, _ in entries}
    assert {"requests", "pandas", "numpy", "urllib3", "certifi", "idna", "charset-normalizer", "python-dateutil", "pytz", "tzdata", "six"} <= names
    requirement_lines = [l for l in body.splitlines() if l and not l.startswith(("#", " "))]
    assert len(requirement_lines) == len(entries)                             # no unpinned or hashless line
    assert all("==" in l for l in requirement_lines)


def test_ci_requirements_are_exactly_pinned_at_top_level():
    lines = [l for l in (ROOT / "requirements-ci.txt").read_text().splitlines() if l and not l.startswith("#")]
    assert lines and all("==" in l for l in lines)


def test_scripts_named_in_the_workflows_exist_and_the_workflows_never_touch_the_production_app():
    for p in WORKFLOWS:
        for script in re.findall(r"python (scripts/\S+\.py)", p.read_text(encoding="utf-8")):
            assert (ROOT / script).exists(), script
    for name in ("pipeline.yml", "pipeline-watchdog.yml", "ci.yml"):
        assert "streamlit" not in text(name).lower()                          # no workflow builds, configures or deploys the app
        assert "app.py" not in text(name)


def test_the_pipeline_entry_point_never_prints_or_stores_a_token():
    source = (ROOT / "scripts" / "pipeline_cloud.py").read_text(encoding="utf-8")
    assert "print(os.environ" not in source and "environ[" not in source.replace('environ.get', '')
    for module in ("git_target.py", "status_branch.py"):
        body = (ROOT / module).read_text(encoding="utf-8")
        assert "remote add origin {" not in body and "https://x-access-token" not in body
