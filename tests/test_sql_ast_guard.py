"""Tests for sqlglot AST SQL guard."""

from __future__ import annotations

import pytest

from src.middleware.sql_ast_guard import SQLSecurityError, validate_and_normalize_sql


def test_valid_select_with_delete_string_literal_allowed_and_limited() -> None:
    sql = (
        "SELECT customer_id, ending_arr FROM sem_finance_v_mrr_movements "
        "WHERE segment != 'DELETE_SEAT'"
    )
    out = validate_and_normalize_sql(sql)
    assert "LIMIT 500" in out
    assert "'DELETE_SEAT'" in out


def test_writable_cte_bypass_blocked() -> None:
    sql = "WITH x AS (DELETE FROM raw_customer_quarter_metrics RETURNING *) SELECT * FROM x"
    with pytest.raises(SQLSecurityError, match="Forbidden SQL AST node"):
        validate_and_normalize_sql(sql)


def test_stacked_statement_and_unallowlisted_table_blocked() -> None:
    with pytest.raises(SQLSecurityError, match="Expected exactly 1 SQL statement"):
        validate_and_normalize_sql(
            "SELECT * FROM sem_finance_v_mrr_movements; DROP TABLE raw_customer_quarter_metrics;"
        )

    with pytest.raises(SQLSecurityError, match="not in allowlisted semantic views"):
        validate_and_normalize_sql("SELECT * FROM raw_customer_quarter_metrics")


def test_excessive_limit_clamped_and_unparseable_rejected() -> None:
    out = validate_and_normalize_sql("SELECT customer_id FROM sem_finance_v_mrr_movements LIMIT 99999")
    assert "LIMIT 500" in out

    with pytest.raises(SQLSecurityError, match="Unparseable SQL"):
        validate_and_normalize_sql("SELECT * FROM ??? WHERE ((")


def test_volatile_system_functions_blocked_in_select() -> None:
    for bad in (
        "SELECT pg_sleep(10) FROM sem_finance_v_mrr_movements",
        "SELECT pg_read_file('/etc/passwd') FROM sem_finance_v_mrr_movements",
        "SELECT dblink('host=evil', 'SELECT 1') FROM sem_finance_v_mrr_movements",
    ):
        with pytest.raises(SQLSecurityError, match="Forbidden volatile/system SQL function"):
            validate_and_normalize_sql(bad)
