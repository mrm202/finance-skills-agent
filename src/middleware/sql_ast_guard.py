"""Deterministic sqlglot AST read-only SQL validator, volatile-function blocker, and view allowlist."""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class SQLSecurityError(ValueError):
    """Raised when SQL fails AST read-only, single-statement, function, or semantic-view checks."""


FORBIDDEN_AST_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Lock,
    exp.Into,
    exp.Set,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
)

# Block volatile / DoS / filesystem / side-effect functions even inside SELECT expressions
FORBIDDEN_SQL_FUNCTIONS = frozenset(
    {
        "pg_sleep",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "lo_import",
        "lo_export",
        "dblink",
        "dblink_exec",
        "query_to_xml",
        "set_config",
        "current_setting",
        "load_extension",
        "randomblob",
        "zeroblob",
    }
)

ALLOWED_SEMANTIC_VIEWS = frozenset(
    {
        "sem_finance_v_mrr_movements",
        "sem_finance_v_asc606_recognized_revenue",
        "sem_finance.v_mrr_movements",
        "sem_finance.v_asc606_recognized_revenue",
    }
)


def validate_and_normalize_sql(
    raw_sql: str,
    *,
    input_dialect: str = "postgres",
    output_dialect: str = "sqlite",
    max_limit: int = 500,
    allowed_views: frozenset[str] = ALLOWED_SEMANTIC_VIEWS,
) -> str:
    """Parse SQL into an AST and fail closed on mutation, dangerous functions, or unallowlisted views."""
    sql_clean = (raw_sql or "").strip()
    if not sql_clean:
        raise SQLSecurityError("Empty SQL query rejected")

    try:
        statements = sqlglot.parse(sql_clean, read=input_dialect)
    except ParseError as exc:
        raise SQLSecurityError(f"Unparseable SQL rejected (fail-closed): {exc}") from exc

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise SQLSecurityError(f"Expected exactly 1 SQL statement, got {len(statements)}")

    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union)):
        raise SQLSecurityError(
            f"Top-level statement must be SELECT or UNION, got {type(tree).__name__}"
        )

    # Walk entire AST recursively so writable CTEs / subqueries / dangerous functions are blocked.
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_AST_NODES):
            raise SQLSecurityError(f"Forbidden SQL AST node detected: {type(node).__name__}")
        if isinstance(node, exp.Func):
            fn_name = (node.sql_name() if hasattr(node, "sql_name") else str(node.name or "")).lower()
            if isinstance(node, exp.Anonymous):
                fn_name = str(node.this or "").lower()
            if fn_name in FORBIDDEN_SQL_FUNCTIONS:
                raise SQLSecurityError(f"Forbidden volatile/system SQL function detected: {fn_name}()")

    cte_names: set[str] = set()
    for cte in tree.find_all(exp.CTE):
        alias = cte.alias_or_name
        if alias:
            cte_names.add(alias.lower())

    referenced_tables: list[str] = []
    for table in tree.find_all(exp.Table):
        db_part = table.db.lower() if table.db else ""
        tbl_part = table.name.lower() if table.name else ""
        full_name = f"{db_part}.{tbl_part}" if db_part else tbl_part
        if not db_part and tbl_part in cte_names:
            continue
        referenced_tables.append(full_name)
        if full_name not in allowed_views:
            raise SQLSecurityError(
                f"Table/view '{full_name}' is not in allowlisted semantic views {sorted(allowed_views)}"
            )

    if not referenced_tables:
        raise SQLSecurityError("Query must reference at least one allowlisted semantic view")

    existing_limit = tree.args.get("limit")
    if existing_limit is None:
        tree = tree.limit(max_limit)
    else:
        limit_expr = existing_limit.expression
        if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
            val = int(limit_expr.this)
            if val <= 0 or val > max_limit:
                tree.set("limit", exp.Limit(expression=exp.Literal.number(max_limit)))
        else:
            tree.set("limit", exp.Limit(expression=exp.Literal.number(max_limit)))

    return tree.sql(dialect=output_dialect)
