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

SQLITE_VIEW_REWRITE: dict[str, str] = {
    "sem_finance.v_mrr_movements": "sem_finance_v_mrr_movements",
    "sem_finance.v_asc606_recognized_revenue": "sem_finance_v_asc606_recognized_revenue",
}


def _rewrite_views_for_sqlite(tree: exp.Expression) -> None:
    """Rewrite Postgres schema-qualified sem_finance.v_* identifiers to flat SQLite view names."""
    for table in tree.find_all(exp.Table):
        if table.db:
            full_name = f"{table.db.lower()}.{table.name.lower()}"
            mapped = SQLITE_VIEW_REWRITE.get(full_name)
            if mapped:
                table.set("db", None)
                table.set("this", exp.to_identifier(mapped))
    for col in tree.find_all(exp.Column):
        if col.db and col.table:
            full_name = f"{col.db.lower()}.{col.table.lower()}"
            mapped = SQLITE_VIEW_REWRITE.get(full_name)
            if mapped:
                col.set("db", None)
                col.set("table", exp.to_identifier(mapped))


def _validate_tables_in_scope(
    node: exp.Expression,
    visible_ctes: frozenset[str],
    allowed_views: frozenset[str],
    referenced_tables: list[str],
) -> None:
    """Validate table references sequentially so CTEs cannot shadow forbidden base tables."""
    current_ctes = set(visible_ctes)
    with_clause = node.args.get("with_")
    if isinstance(with_clause, exp.With):
        if with_clause.args.get("recursive"):
            raise SQLSecurityError("Recursive CTEs are forbidden (DoS guard)")
        for cte in with_clause.expressions:
            _validate_tables_in_scope(cte.this, frozenset(current_ctes), allowed_views, referenced_tables)
            alias = cte.alias_or_name
            if alias:
                current_ctes.add(alias.lower())

    frozen_ctes = frozenset(current_ctes)
    for key, child in node.args.items():
        if key == "with_":
            continue
        children = child if isinstance(child, list) else [child]
        for item in children:
            if not isinstance(item, exp.Expression):
                continue
            if isinstance(item, exp.Table):
                db_part = item.db.lower() if item.db else ""
                tbl_part = item.name.lower() if item.name else ""
                full_name = f"{db_part}.{tbl_part}" if db_part else tbl_part
                if not db_part and tbl_part in frozen_ctes:
                    continue
                referenced_tables.append(full_name)
                if full_name not in allowed_views:
                    raise SQLSecurityError(
                        f"Table/view '{full_name}' is not in allowlisted semantic views {sorted(allowed_views)}"
                    )
            else:
                _validate_tables_in_scope(item, frozen_ctes, allowed_views, referenced_tables)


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
            if fn_name in FORBIDDEN_SQL_FUNCTIONS or fn_name.startswith("pragma_"):
                raise SQLSecurityError(f"Forbidden volatile/system SQL function detected: {fn_name}()")

    referenced_tables: list[str] = []
    _validate_tables_in_scope(tree, frozenset(), allowed_views, referenced_tables)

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

    if output_dialect == "sqlite":
        _rewrite_views_for_sqlite(tree)
    return tree.sql(dialect=output_dialect)