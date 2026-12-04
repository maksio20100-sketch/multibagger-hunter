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


def gate(expression, **values):
    """Evaluate a workflow `if:` expression (only literals, ==, && and || are allowed) for given context values. Unset variables are the empty string, as in GitHub."""
    body = expression.strip()
    body = body[3:-2].strip() if body.startswith("${{") else body
    assert re.fullmatch(r"[\w./\s'()&|=-]+", body), body
    python = body.replace("&&", " and ").replace("||", " or ")
    python = re.sub(r"'([^']*)'", lambda m: repr(m.group(1).lower()), python)          # GitHub compares strings IGNORING CASE: model it (lower-case both sides)
    for name in ("github.event_name", "inputs.mode", "github.ref", "vars.PIPELINE_PUBLISH_ENABLED"):
        python = python.replace(name, repr(values.get(name, "").lower()))
    return bool(eval(python, {"__builtins__": {}}, {}))  # noqa: S307 - the expression is this repository's own text, validated above


def kill_switch_step_passes(switch):
    """Run the publish job's first step (the exact, case-sensitive kill switch) with the variable set to `switch`: does the job go on?"""
    step = steps(load("pipeline.yml"), "publish")[0]
    assert step["name"].startswith("Kill switch") and step["env"] == {"PIPELINE_PUBLISH_ENABLED": "${{ vars.PIPELINE_PUBLISH_ENABLED }}"}
    import subprocess
    return subprocess.run(["bash", "-c", step["run"]], env={"PIPELINE_PUBLISH_ENABLED": switch, "PATH": "/usr/bin:/bin"}, capture_output=True).returncode == 0


def publishes(**values):
    """Does a publish actually happen: the job condition (as GitHub evaluates it) AND the exact kill-switch step?"""
    return gate(load("pipeline.yml")["jobs"]["publish"]["if"], **values) and kill_switch_step_passes(values.get("vars.PIPELINE_PUBLISH_ENABLED", ""))


def test_the_dry_run_job_cannot_write_and_publish_needs_independent_conditions():
    doc = load("pipeline.yml")
    assert doc["permissions"] == {}                                           # nothing by default
    assert doc["jobs"]["dry-run"]["permissions"] == {"contents": "read"}
    assert doc["jobs"]["publish"]["permissions"] == {"contents": "write"}      # and nothing else: no issues, pull-requests, actions, id-token, packages...
    assert "--mode dry-run" in str(steps(doc, "dry-run")[-1]["run"]) and "--mode publish" in str(steps(doc, "publish")[-1]["run"])
    assert "--mode publish" not in text("pipeline.yml").split("  publish:")[0]


def test_the_publish_condition_over_every_combination_of_trigger_branch_and_kill_switch():
    publish = load("pipeline.yml")["jobs"]["publish"]["if"]
    dry = load("pipeline.yml")["jobs"]["dry-run"]["if"]
    for event, mode in (("workflow_dispatch", "publish"), ("workflow_dispatch", "dry-run"), ("schedule", ""), ("push", ""), ("pull_request", "")):
        for ref in ("refs/heads/main", "refs/heads/other", "refs/pull/1/merge"):
            for switch in ("true", "false", "TRUE", "yes", ""):
                ctx = {"github.event_name": event, "inputs.mode": mode, "github.ref": ref, "vars.PIPELINE_PUBLISH_ENABLED": switch}
                expected = ((event == "workflow_dispatch" and mode == "publish") or event == "schedule") and ref == "refs/heads/main" and switch == "true"
                assert publishes(**ctx) is expected, ctx
                assert gate(dry, **ctx) is (event == "workflow_dispatch" and mode == "dry-run"), ctx             # a scheduled run is never a dry run


def test_the_kill_switch_stops_every_publication_whatever_started_it():
    publish = load("pipeline.yml")["jobs"]["publish"]["if"]
    for event, mode in (("workflow_dispatch", "publish"), ("schedule", "")):
        assert publishes(**{"github.event_name": event, "inputs.mode": mode, "github.ref": "refs/heads/main", "vars.PIPELINE_PUBLISH_ENABLED": "true"}) is True
        for off in ("", "false", "False", "0", "no", "disabled", "true ", "TRUE", "True"):
            assert publishes(**{"github.event_name": event, "inputs.mode": mode, "github.ref": "refs/heads/main", "vars.PIPELINE_PUBLISH_ENABLED": off}) is False, off


def test_regression_github_ignores_case_so_the_job_condition_alone_lets_TRUE_through_and_the_exact_step_stops_it():
    publish = load("pipeline.yml")["jobs"]["publish"]["if"]
    ctx = {"github.event_name": "workflow_dispatch", "inputs.mode": "publish", "github.ref": "refs/heads/main", "vars.PIPELINE_PUBLISH_ENABLED": "TRUE"}
    assert gate(publish, **ctx) is True                       # the Codex finding: GitHub's == is case-insensitive
    assert kill_switch_step_passes("TRUE") is False and kill_switch_step_passes("true") is True
    assert publishes(**ctx) is False


def switched_on(name):
    """The workflow text with its PREPARED schedule block uncommented, exactly as the owner is told to do it."""
    body = text(name)
    out, inside = [], False
    for line in body.splitlines():
        if re.fullmatch(r"  # schedule:", line):
            inside = True
        if inside and re.fullmatch(r"  #( {3}- cron: .*|)", line.rstrip()) is None and not line.startswith("  # schedule:"):
            inside = False
        out.append(line.replace("# ", "", 1) if inside else line)
    return "\n".join(out) + "\n"


def test_the_prepared_pipeline_schedule_parses_when_switched_on_and_keeps_every_gate():
    doc = yaml.safe_load(switched_on("pipeline.yml"))
    crons = [c["cron"] for c in triggers(doc)["schedule"]]
    assert len(crons) == 2 and set(triggers(doc)) == {"workflow_dispatch", "schedule"}
    hours = sorted(int(c.split()[1]) for c in crons)
    assert hours[1] - hours[0] == 12                                           # two runs a day cover for each other
    assert all(c.split()[0] not in ("0", "00", "15", "30", "45") for c in crons) and all(c.split()[2:] == ["*", "*", "*"] for c in crons)    # odd minute, every day
    assert doc["permissions"] == {} and doc["jobs"]["dry-run"]["permissions"] == {"contents": "read"} and doc["jobs"]["publish"]["permissions"] == {"contents": "write"}
    assert doc["concurrency"] == {"group": "m2-pipeline", "cancel-in-progress": False} and doc["jobs"]["publish"]["timeout-minutes"] == 45
    assert '--expect-commit "$GITHUB_SHA"' in steps(doc, "publish")[-1]["run"] and "--mode publish" in steps(doc, "publish")[-1]["run"]
    publish = doc["jobs"]["publish"]["if"]
    assert gate(publish, **{"github.event_name": "schedule", "github.ref": "refs/heads/main", "vars.PIPELINE_PUBLISH_ENABLED": "true"}) is True
    assert gate(publish, **{"github.event_name": "schedule", "github.ref": "refs/heads/main", "vars.PIPELINE_PUBLISH_ENABLED": "false"}) is False
    assert gate(doc["jobs"]["dry-run"]["if"], **{"github.event_name": "schedule", "github.ref": "refs/heads/main", "vars.PIPELINE_PUBLISH_ENABLED": "true"}) is False


def test_the_prepared_watchdog_schedule_parses_when_switched_on_and_stands_down_when_publication_is_off():
    doc = yaml.safe_load(switched_on("pipeline-watchdog.yml"))
    crons = [c["cron"] for c in triggers(doc)["schedule"]]
    assert len(crons) == 1 and crons[0].split()[0] not in ("0", "00") and doc["permissions"] == {"contents": "read"}
    condition = doc["jobs"]["watchdog"]["if"]
    assert gate(condition, **{"github.event_name": "schedule", "vars.PIPELINE_PUBLISH_ENABLED": "true"}) is True
    assert gate(condition, **{"github.event_name": "schedule", "vars.PIPELINE_PUBLISH_ENABLED": ""}) is False       # a deliberate stop raises no false alarm
    assert gate(condition, **{"github.event_name": "workflow_dispatch", "vars.PIPELINE_PUBLISH_ENABLED": ""}) is True   # a manual check always works
    assert "--max-age-hours 36" in steps(doc, "watchdog")[-1]["run"]


def test_the_watchdog_limit_covers_the_worst_expected_scheduling_delay():
    """Two runs a day (12 h apart); GitHub delays of up to about 12 h were observed. One dropped run plus one delayed run gives a gap of 12 + 12 + 12 = 36 h."""
    runs_per_day, observed_delay_h = 2, 11.6
    gap_with_one_drop = 24 / runs_per_day * 2 + observed_delay_h
    limit = int(re.search(r"--max-age-hours (\d+)", text("pipeline-watchdog.yml")).group(1))
    assert limit >= 24 / runs_per_day * 2 + 12 and gap_with_one_drop <= limit + 0.5
    import importlib.util
    spec = importlib.util.spec_from_file_location("pipeline_cloud", ROOT / "scripts" / "pipeline_cloud.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.__doc__ and "36.0" in (ROOT / "scripts" / "pipeline_cloud.py").read_text()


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
