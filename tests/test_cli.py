from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from slo_as_code import __version__
from slo_as_code.cli import main

from .conftest import REPO, minimal_spec_data


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(list(argv), out=out)
    return code, out.getvalue()


def write_spec(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


# --- validate -----------------------------------------------------------------


def test_validate_examples_ok() -> None:
    code, out = run("validate", str(REPO / "examples"))
    assert code == 0, out
    assert out.count(": ok (") == 3
    assert "checkout-api, 2 SLOs" in out


def test_validate_reports_every_problem_with_location(tmp_path: Path) -> None:
    data = minimal_spec_data(objective=100, window="soon")
    spec = write_spec(tmp_path / "bad.slo.yaml", data)
    code, out = run("validate", str(spec))
    assert code == 1
    assert f"{spec}: error: slos[0].objective: Input should be less than 100" in out
    assert f"{spec}: error: slos[0].window: invalid duration 'soon'" in out


def test_validate_github_format(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "bad.slo.yaml", minimal_spec_data(objective=100))
    code, out = run("validate", "--format", "github", str(spec))
    assert code == 1
    assert out.startswith(f"::error file={spec.as_posix()}::slos[0].objective:")


def test_validate_github_format_escapes_newlines(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "w.slo.yaml", minimal_spec_data(description="", window="7d"))
    code, out = run("validate", "--format", "github", str(spec))
    assert code == 0
    assert out.count("::warning file=") == 2


def test_validate_strict_fails_on_warnings(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "w.slo.yaml", minimal_spec_data(description=""))
    assert run("validate", str(spec))[0] == 0
    code, out = run("validate", "--strict", str(spec))
    assert code == 1
    assert "warning: slos[0] (availability): no description" in out


def test_validate_duplicate_service_across_files(tmp_path: Path) -> None:
    write_spec(tmp_path / "a.slo.yaml", minimal_spec_data())
    write_spec(tmp_path / "b.slo.yml", minimal_spec_data())
    code, out = run("validate", str(tmp_path))
    assert code == 1
    assert "service 'api' is also defined in" in out


def test_validate_no_specs(tmp_path: Path) -> None:
    code, out = run("validate", str(tmp_path))
    assert code == 1
    assert "no spec files found" in out


def test_find_specs_deduplicates(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "a.slo.yaml", minimal_spec_data())
    code, out = run("validate", str(spec), str(tmp_path))
    assert code == 0
    assert out.count(": ok (") == 1


# --- generate -----------------------------------------------------------------


def test_generate_writes_then_check_passes_then_detects_drift(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "api.slo.yaml", minimal_spec_data())
    out_dir = tmp_path / "out"

    code, out = run("generate", str(spec), "--out", str(out_dir))
    assert code == 0, out
    rules = out_dir / "rules" / "api.rules.yaml"
    dash = out_dir / "dashboards" / "api.json"
    assert rules.exists()
    assert dash.exists()
    assert b"\r\n" not in rules.read_bytes()

    assert run("generate", str(spec), "--out", str(out_dir), "--check") == (0, f"up to date: 2 file(s) in {out_dir}\n")
    code, out = run("generate", str(spec), "--out", str(out_dir))
    assert "unchanged" in out

    write_spec(spec, minimal_spec_data(objective=99.5))
    code, out = run("generate", str(spec), "--out", str(out_dir), "--check")
    assert code == 1
    assert f"out of date: {rules}" in out
    assert "run `slo-as-code generate`" in out

    dash.unlink()
    code, out = run("generate", str(spec), "--out", str(out_dir), "--check")
    assert f"missing: {dash}" in out


def test_generate_detects_stale_files(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "api.slo.yaml", minimal_spec_data())
    out_dir = tmp_path / "out"
    assert run("generate", str(spec), "--out", str(out_dir), "--no-dashboards")[0] == 0
    assert not (out_dir / "dashboards").exists()

    # Rename the service: the old rules file is now stale.
    data = minimal_spec_data()
    data["service"] = "api-v2"
    write_spec(spec, data)
    (out_dir / "rules" / "hand-written.rules.yaml").write_text("groups: []\n", encoding="utf-8")
    code, out = run("generate", str(spec), "--out", str(out_dir), "--no-dashboards", "--check")
    assert code == 1
    assert "stale (no spec generates it any more)" in out
    assert "hand-written" not in out  # only files we generated are ever called stale
    code, out = run("generate", str(spec), "--out", str(out_dir), "--no-dashboards")
    assert code == 0
    assert "api.rules.yaml was generated earlier but no spec produces it now" in out


def test_generate_refuses_invalid_specs(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "api.slo.yaml", minimal_spec_data(objective=0))
    code, out = run("generate", str(spec), "--out", str(tmp_path / "out"))
    assert code == 1
    assert "not generating anything" in out
    assert not (tmp_path / "out").exists()


def test_generate_no_specs(tmp_path: Path) -> None:
    code, out = run("generate", str(tmp_path))
    assert code == 1
    assert "no spec files found" in out


# --- budget -------------------------------------------------------------------


def test_budget_with_objective() -> None:
    code, out = run("budget", "--objective", "99.9", "--error-ratio", "0.2%", "--elapsed", "10d")
    assert code == 0
    assert "Budget remaining          33.3%" in out
    assert "Time to exhaustion        5d (before the window ends in 20d)" in out


def test_budget_json_from_spec() -> None:
    code, out = run(
        "budget",
        "--spec",
        str(REPO / "examples" / "payments-worker.slo.yaml"),
        "--error-ratio",
        "0.01",
        "--elapsed",
        "7d",
        "--format",
        "json",
    )
    assert code == 0, out
    data = json.loads(out)
    assert data["objective_percent"] == 99.5
    assert data["window_seconds"] == 28 * 86400
    assert data["burn_rate"] == pytest.approx(2.0)
    assert data["budget_remaining"] == pytest.approx(0.5)
    # 2x is below every burn threshold in that spec except the 0.93x ticket window.
    assert [a["burn_rate"] for a in data["triggered_alerts"]] == [0.93]


def test_budget_spec_needs_slo_when_ambiguous() -> None:
    spec = str(REPO / "examples" / "checkout-api.slo.yaml")
    code, out = run("budget", "--spec", spec, "--error-ratio", "0.001")
    assert code == 2
    assert "--slo is required" in out
    code, out = run("budget", "--spec", spec, "--slo", "nope", "--error-ratio", "0.001")
    assert code == 2
    assert "no SLO named 'nope'" in out
    code, out = run("budget", "--spec", spec, "--slo", "latency", "--error-ratio", "0.001")
    assert code == 0
    assert "Objective                 99% over 30d" in out


def test_budget_spec_with_alerting_disabled(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "a.slo.yaml", minimal_spec_data(alerting={"enabled": False}))
    code, out = run("budget", "--spec", str(spec), "--error-ratio", "0.5", "--forecast-error-ratio", "0.0001")
    assert code == 0
    assert "Burn alerts at this rate  none" in out
    assert "Forecast error ratio" in out


def test_budget_invalid_spec(tmp_path: Path) -> None:
    spec = write_spec(tmp_path / "a.slo.yaml", minimal_spec_data(objective=0))
    code, out = run("budget", "--spec", str(spec), "--error-ratio", "0.001")
    assert code == 1
    assert "error: slos[0].objective" in out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--error-ratio", "0.001"], "give --objective"),
        (["--objective", "99.9", "--error-ratio", "lots"], "is not a ratio"),
        (["--objective", "99.9", "--error-ratio", "0.001", "--window", "1 month"], "invalid duration"),
        (["--objective", "99.9", "--error-ratio", "0.001", "--elapsed", "40d"], "elapsed time cannot be longer"),
    ],
)
def test_budget_input_errors(argv: list[str], message: str) -> None:
    code, out = run("budget", *argv)
    assert code == 2
    assert message in out


# --- schema / misc ------------------------------------------------------------


def test_schema_command_matches_committed_schema() -> None:
    code, out = run("schema")
    assert code == 0
    committed = (REPO / "schema" / "slo-spec.v1.json").read_text(encoding="utf-8")
    assert json.loads(out) == json.loads(committed), "run `slo-as-code schema > schema/slo-spec.v1.json`"


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.strip() == f"slo-as-code {__version__}"


def test_module_entrypoint(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "slo_as_code", "validate", str(REPO / "examples")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_committed_generated_output_is_up_to_date(tmp_path: Path) -> None:
    """Same check CI runs; catches a spec edited without regenerating."""
    assert run("generate", str(REPO / "examples"), "--out", str(REPO / "generated"), "--check")[0] == 0
    fixture = REPO / "tests" / "promtool"
    code, out = run(
        "generate", str(fixture / "fixture.slo.yaml"), "--out", str(fixture / "generated"), "--no-dashboards", "--check"
    )
    assert code == 0, out


def test_generate_is_deterministic(tmp_path: Path) -> None:
    for name in ("a", "b"):
        shutil.copytree(REPO / "examples", tmp_path / name / "examples")
        assert run("generate", str(tmp_path / name / "examples"), "--out", str(tmp_path / name / "out"))[0] == 0
    for file in (tmp_path / "a" / "out").rglob("*"):
        if file.is_file():
            twin = tmp_path / "b" / "out" / file.relative_to(tmp_path / "a" / "out")
            assert file.read_bytes() == twin.read_bytes()
