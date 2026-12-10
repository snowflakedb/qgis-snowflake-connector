"""Bulk loading of rows into Snowflake through a stage and ``COPY INTO``.

Pure Python (no QGIS imports) so it can be unit-tested. Rows are written as
gzip CSV chunks, uploaded with a single ``PUT`` to the user stage (``@~``,
which needs no extra privileges) and loaded by one ``COPY INTO`` that applies
the same SQL expressions as the old ``INSERT ... FROM VALUES`` path (geometry
construction, ``PARSE_JSON`` for VARIANT columns).
"""

import gzip
import typing
import uuid
from pathlib import Path

ROWS_PER_FILE = 100_000
STAGE_ROOT = "@~/qgis_export"
CHUNK_PATTERN = "chunk_*.csv.gz"

# Default marker for SQL NULL. Snowflake applies NULL_IF to quoted fields too,
# so exports pass a per-export token (see ``new_null_token``) to keep a real
# ``\N`` string value intact.
_NULL_FIELD = "\\N"

_QT_DATE_FORMATS = {
    "date": "yyyy-MM-dd",
    "time": "hh:mm:ss",
    "datetime": "yyyy-MM-dd hh:mm:ss",
}


class StageUploadError(Exception):
    """Raised when the PUT to the user stage fails (e.g. blocked storage)."""


def format_value(value, kind: str) -> typing.Optional[str]:
    """Serialize one attribute as the text stored in the CSV (``None`` = NULL).

    ``kind`` is ``string`` (``str(value)``), ``date`` / ``time`` / ``datetime``
    (Qt values formatted like the old VALUES builder) or ``other`` (bool as
    TRUE/FALSE, numbers via ``repr``, anything else ``str``). Callers unwrap
    QVariant wrappers first.
    """
    if value is None:
        return None
    if kind == "string":
        return str(value)
    if kind in _QT_DATE_FORMATS and hasattr(value, "toString"):
        return value.toString(_QT_DATE_FORMATS[kind])
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    return str(value)


def new_null_token() -> str:
    """A NULL marker that cannot collide with real data."""
    return f"__QGIS_NULL_{uuid.uuid4().hex}__"


def csv_line(
    values: typing.Sequence[typing.Optional[str]], null_token: str = _NULL_FIELD
) -> str:
    """One CSV record: values always enclosed in ``"`` (quotes doubled), NULL
    as a bare ``null_token``. Enclosed fields keep embedded newlines and
    commas."""
    return (
        ",".join(
            null_token if v is None else '"' + v.replace('"', '""') + '"'
            for v in values
        )
        + "\n"
    )


def write_gzip_csv_chunks(
    rows: typing.Iterable[typing.Sequence[typing.Optional[str]]],
    directory: Path,
    rows_per_file: int = ROWS_PER_FILE,
    null_token: str = _NULL_FIELD,
) -> typing.Tuple[typing.List[Path], int]:
    """Write ``rows`` to ``chunk_0001.csv.gz``, ``chunk_0002.csv.gz``, ... in
    ``directory`` and return ``(paths, row_count)``.

    ``rows`` is consumed lazily, so a generator can report progress and stop
    early (cancel) between rows.
    """
    paths: typing.List[Path] = []
    total = 0
    handle = None
    in_file = 0
    try:
        for row in rows:
            if handle is None or in_file >= rows_per_file:
                if handle is not None:
                    handle.close()
                path = directory / f"chunk_{len(paths) + 1:04d}.csv.gz"
                paths.append(path)
                handle = gzip.open(
                    path, "wt", encoding="utf-8", newline="", compresslevel=1
                )
                in_file = 0
            handle.write(csv_line(row, null_token))
            in_file += 1
            total += 1
    finally:
        if handle is not None:
            handle.close()
    return paths, total


def build_put_sql(directory: Path, stage_path: str) -> str:
    local = (directory.as_posix() + "/" + CHUNK_PATTERN).replace("'", "''")
    return f"PUT 'file://{local}' {stage_path} AUTO_COMPRESS=FALSE OVERWRITE=TRUE"


def build_copy_sql(
    fq_table: str,
    quoted_columns: typing.Sequence[str],
    select_expressions: typing.Sequence[str],
    stage_path: str,
    null_token: str = _NULL_FIELD,
) -> str:
    """``COPY INTO`` that loads the staged CSV through ``select_expressions``
    (``$1`` is the first CSV column, ...), one per target column."""
    null_if = null_token.replace("\\", "\\\\").replace("'", "''")
    return (
        f"COPY INTO {fq_table} ({', '.join(quoted_columns)}) "  # nosec B608 - fq_table and columns come from quote helpers; stage_path is a generated uuid path
        f"FROM (SELECT {', '.join(select_expressions)} FROM {stage_path}) "
        "FILE_FORMAT = (TYPE = CSV COMPRESSION = GZIP "
        f"FIELD_OPTIONALLY_ENCLOSED_BY = '\"' NULL_IF = ('{null_if}') "
        "EMPTY_FIELD_AS_NULL = FALSE ESCAPE_UNENCLOSED_FIELD = NONE) "
        "PURGE = TRUE"
    )


def rows_loaded(copy_result_rows: typing.Iterable[typing.Sequence]) -> int:
    """Sum ``rows_loaded`` (4th column) of the per-file COPY result."""
    total = 0
    for row in copy_result_rows:
        if len(row) > 3 and isinstance(row[3], int):
            total += row[3]
    return total


def stage_and_copy(
    execute: typing.Callable[[str], typing.Any],
    fq_table: str,
    quoted_columns: typing.Sequence[str],
    select_expressions: typing.Sequence[str],
    directory: Path,
    log: typing.Optional[typing.Callable[[str], None]] = None,
    null_token: str = _NULL_FIELD,
) -> int:
    """PUT the chunk files, COPY them into ``fq_table`` and always REMOVE the
    staged files. ``execute(sql)`` must return a cursor.

    Returns the number of rows loaded. Raises :class:`StageUploadError` when
    the PUT fails (nothing has been loaded); COPY errors propagate unchanged.
    """
    stage_path = f"{STAGE_ROOT}/{uuid.uuid4().hex}/"

    def run(sql: str):
        cur = execute(sql)
        try:
            return cur.fetchall()
        finally:
            cur.close()

    try:
        try:
            run(build_put_sql(directory, stage_path))
        except Exception as exc:
            raise StageUploadError(str(exc)) from exc
        return rows_loaded(
            run(
                build_copy_sql(
                    fq_table, quoted_columns, select_expressions, stage_path, null_token
                )
            )
        )
    finally:
        try:
            run(f"REMOVE {stage_path}")
        except Exception as exc:
            if log is not None:
                log(f"Could not remove staged export files {stage_path}: {exc}")
