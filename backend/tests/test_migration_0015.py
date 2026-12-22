import pytest
from alembic import command

from tests.pgtest import fetch, migrated_db, requires_pg, run_sql
from tests.test_migration_0014 import ACLS, REV_0014, SEED, VIEWDEFS, _load
from tests.test_migrations import _alembic_cfg

REV_0015 = "0015_story_death_tags"
CLEAN = "SELECT accident_id, death_count, severity_level FROM accidents_clean ORDER BY 1"
# 0014's rows for SEED (tests/test_migration_0014.py).
ROWS_0014 = [(1, 3, "multi_fatal"), (6, 1, "fatal"), (8, 1, "fatal"), (9, None, "fatal"),
             (11, None, None), (12, 1, "fatal")]


def _tag(name: str, accident_id: int, deaths: int) -> None:
    run_sql(name, "INSERT INTO internal.story_death_tags (accident_id, deaths, decided_by, rule_version) "
                  f"VALUES ({accident_id}, {deaths}, 'owner', 'mf-tags-v1')")


def test_0015_copies_0014_verbatim():
    m14, m15 = _load(REV_0014), _load(REV_0015)
    assert (m15.COLUMNS_0006, m15.WHERE_0006, m15.DEATHS_0014) == (m14.COLUMNS_0006, m14.WHERE_0006, m14.DEATHS)
    assert (m15.MULTI_FATAL_LEVEL, m15.MULTI_FATAL_MIN_DEATHS) == (m14.MULTI_FATAL_LEVEL, m14.MULTI_FATAL_MIN_DEATHS)
    assert m15.down_revision == REV_0014 and len(REV_0015) <= 32


@requires_pg
def test_0015_without_tags_changes_nothing_and_a_tag_raises_the_count_to_the_larger():
    with migrated_db(REV_0015, SEED) as name:
        assert fetch(name, CLEAN) == ROWS_0014
        # 9: a lone AAC record, its own tag. 7: the non-canonical AAC report in group 20, read through
        # its head 6. 2: a park-service row tagged by hand stays under group 10's larger count of 3.
        _tag(name, 9, 3)
        _tag(name, 7, 2)
        _tag(name, 2, 2)
        assert fetch(name, CLEAN) == [(1, 3, "multi_fatal"), (6, 2, "multi_fatal"), (8, 1, "fatal"),
                                      (9, 3, "multi_fatal"), (11, None, None), (12, 1, "fatal")]
        assert fetch(name, "SELECT accident_id, death_count FROM accidents_clean_daily WHERE accident_id = 9") == [(9, 3)]


@requires_pg
def test_0015_refuses_a_tag_below_two_or_not_from_the_owner():
    with migrated_db(REV_0015, SEED) as name:
        with pytest.raises(Exception, match="story_death_tags_deaths_check"):
            _tag(name, 9, 1)
        with pytest.raises(Exception, match="story_death_tags_by_check"):
            run_sql(name, "INSERT INTO internal.story_death_tags (accident_id, deaths, decided_by, rule_version) "
                          "VALUES (9, 2, 'auto', 'x')")


@requires_pg
def test_0015_downgrade_refuses_with_tags_then_restores_0014_exactly():
    with migrated_db(REV_0014, SEED) as name:
        before, acls = fetch(name, VIEWDEFS), fetch(name, ACLS)
        command.upgrade(_alembic_cfg(name), REV_0015)
        assert dict(fetch(name, VIEWDEFS))["accident_conditions"] == dict(before)["accident_conditions"]
        _tag(name, 9, 2)
        with pytest.raises(RuntimeError, match="has 1 owner rows"):
            command.downgrade(_alembic_cfg(name), REV_0014)
        run_sql(name, "DELETE FROM internal.story_death_tags")
        command.downgrade(_alembic_cfg(name), REV_0014)
        assert fetch(name, VIEWDEFS) == before
        assert fetch(name, ACLS) == acls
        assert fetch(name, "SELECT to_regclass('internal.story_death_tags') IS NULL") == [(True,)]
        assert fetch(name, CLEAN) == ROWS_0014
