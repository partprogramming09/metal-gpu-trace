"""The CI's `changes` job starts the macOS and Windows jobs from the changed paths: every code and test file must start
the jobs that cover it, or a change would pass CI without them."""
import re
import subprocess

from support import ROOT


def ci_patterns():
    """Returns {job: regex} from the grep lines of test.yml's `changes` job, read as text (no YAML parser)."""
    text = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    found = dict((job, pattern) for pattern, job in re.findall(r"grep -qE '([^']+)' <<< \"\$files\" && (\w+)=true", text))
    assert set(found) == {"windows", "macos"}, found
    return {job: re.compile(pattern) for job, pattern in found.items()}


def test_ci_paths():
    """Every package module starts both jobs, every test file starts macOS (but see the next test), and the README starts neither."""
    if not (ROOT / ".git").exists():  # an unpacked sdist has no git history to list
        return
    patterns = ci_patterns()
    files = subprocess.run(["git", "ls-files", "src", "tests"], cwd=ROOT, text=True, capture_output=True,
                           check=True).stdout.split()
    modules = [f for f in files if re.fullmatch(r"src/metal_gpu_trace/[^/]+\.py", f)]
    assert modules, files
    for f in modules:
        assert patterns["windows"].search(f) and patterns["macos"].search(f), f
    for f in (f for f in files if f.startswith("tests/")):
        assert patterns["macos"].search(f), f
    for f in ("tests/test_perf_record_windows.py", "tests/test_windows_pure.py", "tests/run.py", "tests/support.py",
              "tests/conftest.py"):  # the Windows job runs these
        assert patterns["windows"].search(f), f
    assert not any(p.search("README.md") for p in patterns.values())


def test_the_conformance_tests_alone_do_not_ask_for_a_mac():
    """The macOS job does not run them, and GitHub is often short of Macs: it fails a job that waits 15 minutes for one.
    Any other file changed beside them still starts it. Runs the lines of test.yml themselves, as the runner does."""
    text = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    lines = re.search(r"files=\$\(git diff [^\n]+\n(.+?)\n +fi\n", text, re.S)[1]
    sdk = "tests/conformance/requirements.txt"
    for files, want in (([sdk], "false false"), ([sdk, "tests/conformance/test_official_client.py"], "false false"),
                        ([sdk, "tests/test_sampling.py"], "false true"), (["tests/conformance_x.py"], "false true"),
                        ([sdk, "src/metal_gpu_trace/cli.py"], "true true"), (["README.md"], "false false")):
        script = f'windows=false macos=false\n{lines}\necho "$windows $macos"'
        done = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], env={"PATH": "/usr/bin:/bin", "files": "\n".join(files)},
                              text=True, capture_output=True)
        assert (done.returncode, done.stdout.strip()) == (0, want), (files, done.stdout, done.stderr)


def test_python_floor_is_3_11_everywhere():
    """The floor is Python 3.11 (ADR-0011): pyproject, ruff and CI agree; the test job runs the floor and the newest
    stable Python on ubuntu-latest, and no job installs 3.9 or 3.10 or stays pinned to an older runner image."""
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.11"' in pyproject and 'target-version = "py311"' in pyproject
    test = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    assert re.search(r'python: \["3\.11", "3\.x"\]', test), "the test matrix is the floor and the newest stable"
    for workflow in ("test.yml", "publish.yml"):
        text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        assert not re.search(r'"3\.(9|10)"', text) and "ubuntu-24.04" not in text, workflow
        assert '"3.11"' in text, workflow


def test_ci_supply_chain():
    """Every workflow starts from read-only permissions, every action is pinned to a 40-character commit (a tag can
    be moved to other code), and the MCP registry publisher is a fixed version checked against its SHA-256."""
    workflows = ROOT / ".github" / "workflows"
    for workflow in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        text = workflow.read_text(encoding="utf-8")
        assert re.search(r"^permissions:\n  contents: read$", text, re.M), workflow.name
        for ref in re.findall(r"uses: (\S+)", text):
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), (workflow.name, ref)
    publish = (ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    assert "releases/latest" not in publish
    assert re.search(r"sha256sum -c", publish)


def test_dependabot_and_secret_scan():
    """Dependabot updates the pip dependencies and the pinned actions weekly, and every pull request is scanned for
    secrets by a fixed gitleaks CLI checked against its SHA-256 (the CLI needs no GITLEAKS_LICENSE)."""
    dependabot = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    for ecosystem in ("pip", "github-actions"):
        assert re.search(rf'package-ecosystem: "{ecosystem}"\n\s+directory: "/"\n\s+schedule:\n\s+interval: "weekly"',
                         dependabot), ecosystem
    security = (ROOT / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")
    assert re.search(r"^on:\n  pull_request:", security, re.M)
    assert "fetch-depth: 0" in security and "gitleaks-action" not in security
    assert re.search(r"gitleaks/releases/download/v\d+\.\d+\.\d+/", security) and "sha256sum -c" in security
    assert re.search(r"gitleaks git .*--log-opts=", security)


def test_ci_lint():
    """CI lints with a pinned ruff, configured in pyproject.toml for Python 3.11 and 120-character lines."""
    workflow = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r"uvx ruff@\d+\.\d+\.\d+ check", workflow), "a lint job runs a pinned ruff"
    assert "[tool.ruff]" in pyproject and 'target-version = "py311"' in pyproject and "line-length = 120" in pyproject


def test_every_winbridge_job_has_its_script():
    import json
    base = ROOT / "windows" / "winbridge-job"
    jobs = json.loads((base / "manifest.json").read_text(encoding="utf-8"))["jobs"]
    assert "metal-trace-daemon" in jobs
    for name, job in jobs.items():
        assert (base / "scripts" / job["script"]).is_file(), name


def test_ci_runs_once_per_change_and_caps_the_paid_runners():
    """test.yml runs on pull requests and on pushes to main only: a branch with a PR would otherwise run every job twice,
    and a tag a third time (publish.yml runs its own tests). The macOS and Windows jobs stop after 20 minutes instead of
    GitHub's 6 hours when a test hangs."""
    text = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    assert re.search(r"^on:\n  push:\n    branches: \[main\]\n  pull_request:\n", text, re.M), text[:200]
    for job in ("macos", "windows"):
        block = re.search(rf"^  {job}:\n((?:    .*\n|\n)+?)(?=^  \w|\Z)", text, re.M)
        assert block and re.search(r"^    timeout-minutes: 20\b", block.group(1), re.M), job
