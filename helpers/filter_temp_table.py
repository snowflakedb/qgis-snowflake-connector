"""Upload oversized filter geometries to a session TEMPORARY table.

Used when inline WKT exceeds the SQL size cap (issue #136 P2). The download
query must run on the same Snowflake connection/session as the create/insert
so the TEMPORARY table remains visible.
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from typing import Iterator, Optional

from qgis.core import Qgis, QgsMessageLog

from ..helpers.sql import quote_identifier
from ..managers.sf_connection_manager import SFConnectionManager, build_op_tag


def _temp_table_name() -> str:
    # Unquoted identifiers fold to uppercase; keep a unique suffix.
    suffix = uuid.uuid4().hex[:12]
    return f"QGIS_SF_FILTER_{int(time.time())}_{suffix}"


def create_filter_temp_table(
    connection_name: str,
    wkt: str,
    geo_column_type: str,
    srid=None,
    context_information: Optional[dict] = None,
) -> str:
    """Create a TEMPORARY table with one GEOGRAPHY/GEOMETRY row from ``wkt``.

    Returns the unquoted table name. Caller must drop it when finished.
    """
    mgr = SFConnectionManager.get_instance()
    table = _temp_table_name()
    qtable = quote_identifier(table)
    column_type = (geo_column_type or "GEOGRAPHY").upper()
    if column_type == "GEOMETRY":
        try:
            srid_int = int(srid) if srid else 0
        except (TypeError, ValueError):
            srid_int = 0
        col_ddl = "GEOM GEOMETRY"
        if srid_int:
            insert_expr = "ST_GEOMETRYFROMWKT(%(wkt)s, %(srid)s)"
            params = {"wkt": wkt, "srid": srid_int}
        else:
            insert_expr = "ST_GEOMETRYFROMWKT(%(wkt)s)"
            params = {"wkt": wkt}
    else:
        # GEOGRAPHY and H3 filters are expressed as GEOGRAPHY.
        col_ddl = "GEOM GEOGRAPHY"
        insert_expr = "TO_GEOGRAPHY(%(wkt)s)"
        params = {"wkt": wkt}

    ctx = context_information or {}
    create_sql = f"CREATE TEMPORARY TABLE {qtable} ({col_ddl})"  # nosec B608 - qtable from quote_identifier
    insert_sql = f"INSERT INTO {qtable} (GEOM) SELECT {insert_expr}"  # nosec B608 - qtable quoted; expr uses binds

    create_cur = None
    insert_cur = None
    try:
        create_cur = mgr.execute_query(
            connection_name=connection_name,
            query=create_sql,
            context_information=ctx,
            op_tag=build_op_tag(
                "filter_temp_create", connection_name=connection_name
            ),
        )
        insert_cur = mgr.execute_query_with_params(
            connection_name=connection_name,
            query=insert_sql,
            params=params,
            context_information=ctx,
            op_tag=build_op_tag(
                "filter_temp_insert", connection_name=connection_name
            ),
        )
    except Exception:
        drop_filter_temp_table(connection_name, table, context_information=ctx)
        raise
    finally:
        for cur in (create_cur, insert_cur):
            if cur is not None:
                try:
                    cur.close()
                except Exception:  # nosec B110 - best-effort cursor close
                    pass
    return table


def filter_temp_subquery(table_name: str) -> str:
    """SQL expression selecting the uploaded filter geometry."""
    return f"(SELECT GEOM FROM {quote_identifier(table_name)})"


def drop_filter_temp_table(
    connection_name: str,
    table_name: str,
    context_information: Optional[dict] = None,
) -> None:
    """Best-effort DROP of a filter temp table."""
    if not table_name:
        return
    mgr = SFConnectionManager.get_instance()
    sql = f"DROP TABLE IF EXISTS {quote_identifier(table_name)}"  # nosec B608 - quote_identifier
    cur = None
    try:
        cur = mgr.execute_query(
            connection_name=connection_name,
            query=sql,
            context_information=context_information or {},
            op_tag=build_op_tag(
                "filter_temp_drop", connection_name=connection_name
            ),
        )
    except Exception as exc:
        QgsMessageLog.logMessage(
            f"Failed to drop filter temp table {table_name}: {exc}",
            "Snowflake Plugin",
            Qgis.MessageLevel.Warning,
        )
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:  # nosec B110 - best-effort cursor close
                pass


@contextmanager
def filter_temp_table_session(
    connection_name: str,
    wkt: str,
    geo_column_type: str,
    srid=None,
    context_information: Optional[dict] = None,
) -> Iterator[str]:
    """Context manager that yields a TEMPORARY table name and always drops it."""
    table = create_filter_temp_table(
        connection_name=connection_name,
        wkt=wkt,
        geo_column_type=geo_column_type,
        srid=srid,
        context_information=context_information,
    )
    try:
        yield table
    finally:
        drop_filter_temp_table(
            connection_name, table, context_information=context_information
        )
