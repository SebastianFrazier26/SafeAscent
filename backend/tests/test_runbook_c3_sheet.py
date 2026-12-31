"""The Stage C3 run sheet in the rollout runbook: the paid blocks' guards, checked from the text
and, for the 4a gate, by running the block against stubbed helpers."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs/runbooks/2026-11-15-prod-rollout.md"
HELPERS = ROOT / "backend/scripts/runbook_helpers.sh"
BLOCK = re.compile(r"<!-- c3-sheet:([a-z0-9-]+) -->\n```bash\n(.*?)\n```", re.S)
KEY_FILE_CHECK = (
    'OM_KEY_FILE="$HOME/Developer/safeascent-private/.openmeteo-pro"; [ -s "$OM_KEY_FILE" ] && '
    '[ "$(stat -f %Lp "$OM_KEY_FILE")" = 600 ] || '
    '{ echo "refusing: $OM_KEY_FILE missing, empty or not mode 600" >&2; exit 1; }'
)
KEY_LINE = 'OPEN_METEO_API_KEY="$(tr -d \'[:space:]\' < "$OM_KEY_FILE")" || exit 1'
KEY_GUARD = '[ -n "${OPEN_METEO_API_KEY:-}" ] || { echo "refusing: OPEN_METEO_API_KEY missing" >&2; exit 1; }'
PROD_CAPS = {"4d": "--max-units 1000000", "4e": "--max-units 2500000", "4f": '--max-units "$CAP"'}


def _blocks() -> dict[str, str]:
    blocks = dict(BLOCK.findall(RUNBOOK.read_text()))
    assert set(blocks) == {"s1", "s2", "s3-plan", "s3-slice", "s3-after", "4a", "4c-preview", "4c-go", "4c-register",
                           "4c-registered", "4d", "4e", "4f", "4g"}
    return blocks


@pytest.mark.parametrize("name", sorted(_blocks()))
def test_every_block_is_valid_bash(name):
    out = subprocess.run(["bash", "-n"], input=_blocks()[name], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr


def test_no_block_uses_the_old_key_sources_or_the_deleted_r6_module():
    for name, body in _blocks().items():
        assert ".env.openmeteo" not in body and "r6_verify" not in body, name
        assert "railway variable" not in body, name


def _read_key(home: Path) -> subprocess.CompletedProcess[str]:
    script = f'( {KEY_FILE_CHECK}\n  {KEY_LINE}\n  [ -n "$OPEN_METEO_API_KEY" ] && echo "len=${{#OPEN_METEO_API_KEY}}" )'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"})


@pytest.mark.skipif(subprocess.run(["stat", "-f", "%Lp", "/"], capture_output=True).returncode != 0,
                    reason="BSD stat (macOS) only: the sheet runs on the owner's Mac")
@pytest.mark.parametrize("content, mode, ok", [
    ("abcdefgh12345678\n", 0o600, True),
    (None, 0o600, False),
    ("", 0o600, False),
    ("abcdefgh12345678\n", 0o644, False),
])
def test_the_key_file_must_exist_be_non_empty_and_mode_600(tmp_path, content, mode, ok):
    key_dir = tmp_path / "Developer/safeascent-private"
    key_dir.mkdir(parents=True)
    if content is not None:
        key_file = key_dir / ".openmeteo-pro"
        key_file.write_text(content)
        key_file.chmod(mode)
    out = _read_key(tmp_path)
    assert "abcdefgh" not in out.stdout + out.stderr
    if ok:
        assert out.returncode == 0 and out.stdout.strip() == "len=16"
    else:
        assert out.returncode == 1 and "refusing:" in out.stderr and out.stdout == ""


def test_paid_blocks_take_the_key_from_the_shell_and_refuse_without_it():
    paid = {name: body for name, body in _blocks().items() if "era5_window run" in body}
    assert set(paid) == {"s3-slice", *PROD_CAPS}
    for name, body in paid.items():
        lines = body.splitlines()
        key = next(i for i, line in enumerate(lines) if KEY_LINE in line)
        assert lines[key - 1].strip() == KEY_FILE_CHECK, name
        assert lines[key + 1].strip() == KEY_GUARD, name
        assert lines[key + 2].strip() == "export OPEN_METEO_API_KEY", name
        assert "bg_start" in lines[-1] and key + 2 < len(lines) - 1, name
        assert "echo \"$OPEN_METEO_API_KEY" not in body and "print(OPEN" not in body, name


def test_prod_paid_blocks_are_gated_and_capped():
    blocks = _blocks()
    for name, cap in PROD_CAPS.items():
        body = blocks[name]
        assert "export TARGET_HOST=production GATE_DIR=../data/review/gates_era5w1_prod" in body, name
        assert body.index("gate_require") < body.index(KEY_LINE) < body.index("bg_start"), name
        assert body.rstrip().endswith(f"--initial-window {cap} )"), name
    assert "gate_require owner_prod_plan_ack" in blocks["4d"]
    assert "CAP=$((4500000 - $(cat ../data/review/era5w1_branch_spent.txt)))" in blocks["4f"]


def test_branch_slice_refuses_production_and_is_capped_at_20000():
    body = _blocks()["s3-slice"]
    assert body.startswith('( [ -n "${TARGET_HOST-}" ] && [ "$TARGET_HOST" != production ] ||')
    assert body.rstrip().endswith("--initial-window --max-units 20000 )")


def test_verify_block_runs_only_the_stages_on_prod():
    body = _blocks()["4g"]
    files = re.findall(r"tests/verify/(\w+)\.py", body)
    assert files == ["test_phase2a_foundation", "test_phase2a_repair", "test_phase2a_conditions", "test_mp_catalog",
                     "test_mp_features"]
    assert all((ROOT / "backend/tests/verify" / f"{f}.py").exists() for f in files)
    assert "era5_window" not in body
    text = RUNBOOK.read_text()
    assert "4g passes only on `finished ok` (46 passed, 1 skipped; C3-11)" in text
    assert "except cells that name a later stage" not in text


ALL_GATES = ("gates_era5w1_prod/owner_purchase_confirmed", "gates_era5w1_prod/owner_units_confirmed_branch",
             "gates_2a4_prod/verified_2a4", "gates_mpc2_prod/c2_epqs")


def _run_4a(tmp_path, *, cur="0019_accident_date_confidence", missing=(), routes_exit="RUNBOOK_EXIT=0",
            ingest_url="postgresql+asyncpg://u:p@ep-direct.example/db?ssl=verify-full", spent="20000\n"):
    backend, review = tmp_path / "backend", tmp_path / "data/review"
    (backend / "scripts").mkdir(parents=True)
    (review / "logs").mkdir(parents=True)
    (backend / "scripts/runbook_helpers.sh").write_text(
        HELPERS.read_text() + "\nMIG() { [ -n \"$STUB_CUR\" ] || return 1; printf '%s\\n' \"$STUB_CUR\"; }\n")
    (backend / ".env.ingest").write_text(f"INGEST_DATABASE_URL={ingest_url}\n")
    for gate in ALL_GATES:
        if gate not in missing:
            path = review / f"{gate}.ok"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
    (review / "logs/mpc2_routes_prod.log").write_text(f'{{"routes": 1}}\n{routes_exit}\n')
    (review / "era5w1_branch_spent.txt").write_text(spent)
    script = _blocks()["4a"].replace("<repo-root>", str(tmp_path))
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "STUB_CUR": cur})
    return out, (review / "gates_era5w1_prod/prod_ready.ok").exists()


@pytest.mark.parametrize("cur", ["0019_accident_date_confidence"])
def test_4a_passes_only_with_every_dependency(tmp_path, cur):
    out, ready = _run_4a(tmp_path, cur=cur)
    assert out.returncode == 0 and ready, out.stderr
    assert "GATE OK: prod_ready" in out.stdout


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"cur": "0007_cell_daily_conditions (head)"}, "prod is not at 0019_accident_date_confidence"),
        # Before the D3 owner session (owner sequencing 2026-12-21: routes and links first, then the window).
        ({"cur": "0010_accident_route_links"}, "run the D3 owner session, then the pre-weather migrations, first"),
        ({"cur": "0010s_supplemental_catalog"}, "run the D3 owner session, then the pre-weather migrations, first"),
        ({"cur": "0014_multi_fatal_severity"}, "run the D3 owner session, then the pre-weather migrations, first"),
        # Owner session order 2026-12-23: the re-chained pre-weather migrations run before C3, and main's
        # ERA5 code needs 0021's weather archive, so 0015 and every revision short of 0019 are refused.
        ({"cur": "0015_story_death_tags"}, "prod is not at 0019_accident_date_confidence"),
        ({"cur": "0017_map_hidden_routes"}, "prod is not at 0019_accident_date_confidence"),
        ({"cur": "0021_weather_archive"}, "prod is not at 0019_accident_date_confidence"),
        # 0019 is never main's head (0011-0013 and 0018 follow it), so " (head)" means a different chain.
        ({"cur": "0019_accident_date_confidence (head)"}, "prod is not at 0019_accident_date_confidence"),
        ({"cur": "0011_exposure_index"}, "prod is not at 0019_accident_date_confidence"),
        ({"cur": ""}, ""),
        ({"missing": ("gates_era5w1_prod/owner_purchase_confirmed",)}, "gate owner_purchase_confirmed has not passed"),
        ({"missing": ("gates_era5w1_prod/owner_units_confirmed_branch",)}, "gate owner_units_confirmed_branch has not passed"),
        ({"missing": ("gates_2a4_prod/verified_2a4",)}, "Task 13 has not finished on prod"),
        ({"missing": ("gates_mpc2_prod/c2_epqs",)}, "D2 is not on prod"),
        ({"routes_exit": "RUNBOOK_EXIT=1"}, "D2 is not on prod"),
        ({"spent": ""}, "branch spend not recorded"),
        ({"ingest_url": "postgresql+asyncpg://u:p@ep-x-pooler.example/db"}, "-pooler host"),
        ({"ingest_url": ""}, "ingest URL is missing"),
    ],
)
def test_4a_refuses_and_leaves_no_marker(tmp_path, kwargs, message):
    out, ready = _run_4a(tmp_path, **kwargs)
    assert out.returncode != 0 and not ready
    assert message in out.stderr


def test_register_runs_on_prod_before_the_4c_plan_gate():
    # Review of PR #47: Task 14's 4c stops on any unregistered bucket, and with the border rule
    # (PR #49) merged prod has some until register runs, so the sheet registers first.
    text = RUNBOOK.read_text()
    order = [text.index(f"<!-- c3-sheet:{n} -->") for n in ("4a", "4c-preview", "4c-go", "4c-register", "4c-registered", "4d")]
    assert order == sorted(order)
    assert text.index("<!-- c3-sheet:4c-registered -->") < text.index("4c (the plan gate") < text.index("<!-- c3-sheet:4d -->")
    blocks = _blocks()
    writes = [n for n, b in blocks.items() if "era5_window register" in b]
    assert writes == ["4c-register"]
    body = blocks["4c-register"]
    assert "export TARGET_HOST=production GATE_DIR=../data/review/gates_era5w1_prod" in body
    assert body.index("gate_require owner_register_go") < body.index("target host:") < body.index("bg_start")
    assert "differs from the one the owner confirmed: STOP" in body
    assert "OPEN_METEO_API_KEY" not in body and "era5_window run" not in body
    preview = blocks["4c-preview"]
    assert "# PRODUCTION (read-only)" in preview and "era5_window plan" in preview and "register" not in preview.replace(
        "era5w1_register_host", "").replace("era5w1_preregister_plan", "")
    assert "gate_pass owner_register_go" in blocks["4c-go"]
    assert "gate_pass registered" in blocks["4c-registered"]


def _run_register(tmp_path, *, confirmed="target host: ep-prod.example", url_host="ep-prod.example", go=True):
    backend, review = tmp_path / "backend", tmp_path / "data/review"
    (backend / "scripts").mkdir(parents=True)
    (review / "gates_era5w1_prod").mkdir(parents=True)
    (backend / "scripts/runbook_helpers.sh").write_text(
        HELPERS.read_text() + "\nbg_start() { printf '%s\\n' \"$*\" > \"$STUB_OUT\"; }\n")
    (backend / ".env.ingest").write_text(f"INGEST_DATABASE_URL=postgresql+asyncpg://u:p@{url_host}/db\n")
    for gate in ("snapshot", *(("owner_register_go",) if go else ())):
        (review / f"gates_era5w1_prod/{gate}.ok").write_text("")
    (review / "era5w1_preregister_plan_prod.json").write_text("{}\n")
    (review / "era5w1_register_host.txt").write_text(confirmed + "\n")
    out_file = tmp_path / "bg_start.txt"
    script = _blocks()["4c-register"].replace("<repo-root>", str(tmp_path))
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "STUB_OUT": str(out_file)})
    return out, out_file.read_text() if out_file.exists() else None


def test_register_block_runs_only_on_the_confirmed_host_after_the_owner_go(tmp_path):
    out, started = _run_register(tmp_path)
    assert out.returncode == 0, out.stderr
    assert "target host: ep-prod.example" in out.stdout
    assert started is not None and "INGMOD app.pipelines.era5_window register" in started


@pytest.mark.parametrize("kwargs, message", [
    ({"go": False}, "gate owner_register_go has not passed"),
    ({"url_host": "ep-other.example"}, "differs from the one the owner confirmed"),
])
def test_register_block_refuses_and_starts_nothing(tmp_path, kwargs, message):
    out, started = _run_register(tmp_path, **kwargs)
    assert out.returncode != 0 and started is None
    assert message in out.stderr


def test_sheet_quotes_the_narrowed_border_rule_counts():
    text = RUNBOOK.read_text()
    assert "local, not yet a PR" not in text
    assert "PR #49 (`fix/border-nearest-us-zone`)" in text
    assert "`unregistered_route_buckets: 9`" in text and "`unregistered_route_buckets: 7`" not in text
