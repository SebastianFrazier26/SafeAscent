from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parents[1]


def _script() -> ScriptDirectory:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    return ScriptDirectory.from_config(cfg)


def test_one_head_and_the_supplemental_catalog_runs_straight_after_0010():
    # Owner ruling 2026-12-21 (mig-order): the added routes reach production at 0010, before the weather run.
    script = _script()
    assert script.get_heads() == ["0018_route_daily_scores"]
    chain = [r.revision for r in reversed(list(script.walk_revisions("base", "heads")))]
    tail = chain[chain.index("0010_accident_route_links"):]
    # 0014 too (2026-12-22): the owner session runs it before the weather window, and training (0012) needs it.
    assert tail == ["0010_accident_route_links", "0010s_supplemental_catalog", "0014_multi_fatal_severity",
                    "0015_story_death_tags", "0016_search_trgm_indexes", "0017_map_hidden_routes", "0020_accident_coord_source", "0021_weather_archive", "0019_accident_date_confidence", "0011_exposure_index", "0012_model_registry",
                    "0013_drop_legacy_weather",
                    "0018_route_daily_scores"]
    assert all(len(r) <= 32 for r in chain)


def test_grant_and_verify_scripts_order_the_supplemental_block_between_0010_and_0011():
    for name in ("grants_phase2.sql", "verify_roles_phase2.sql"):
        sql = (BACKEND / "db" / "roles" / name).read_text()
        assert "'0010', '0010s', '0011', '0015', '0021']" in sql
        assert "WHEN '0010s' THEN 10.1 WHEN '0014' THEN 10.2 WHEN '0015' THEN 10.3" in sql
