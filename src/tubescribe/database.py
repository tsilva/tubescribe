"""Database transports; repository SQL uses portable upserts and bound parameters."""

import hashlib
import os
import sqlite3
import time
from contextlib import closing

from .transfer import Meter, operation


def network_database():
    return os.environ.get("TUBESCRIBE_DATABASE_URL")


def identity(root):
    from .config import database_path

    url = network_database()
    return (
        "postgres:" + hashlib.sha256(url.encode()).hexdigest() if url else str(database_path(root))
    )


def clock(db):
    """Use the database clock for network ownership and expiry decisions."""
    if getattr(db, "dialect", None) == "postgres":
        return float(db.execute("SELECT EXTRACT(EPOCH FROM clock_timestamp())").fetchone()[0])
    return time.time()


def database_errors():
    if network_database():
        import psycopg

        return (sqlite3.Error, psycopg.Error)
    return (sqlite3.Error,)


def transient_errors():
    from .blobs import StorageUnavailable

    if network_database():
        import psycopg

        return (StorageUnavailable, psycopg.OperationalError, psycopg.InterfaceError)
    return (StorageUnavailable,)


class Record:
    """Named and positional access matching the repository's existing row contract."""

    def __init__(self, names, values):
        self.names, self.values = names, values

    def keys(self):
        return self.names

    def __getitem__(self, key):
        return self.values[key if isinstance(key, (int, slice)) else self.names.index(key)]

    def __iter__(self):
        return iter(self.values)


def record_factory(cursor):
    names = [c.name for c in cursor.description] if cursor.description else []
    return lambda values: Record(names, values)


def _neon_tls_options(params):
    hosts = params.get("host", "").split(",")
    if not all(host.lower().endswith(".neon.tech") for host in hosts):
        return {}

    from certifi import where

    root_cert = params.get("sslrootcert") or os.getenv("PGSSLROOTCERT") or where()
    return {"sslmode": "verify-full", "sslrootcert": root_cert}


_tls_observed = False
_tls_probe_started = False


def _observe_neon_tls(connection):
    # Temporary diagnostics. Read the SSL object from the connection's own libpq.
    from psycopg import pq

    global _tls_observed
    pgconn = connection.pgconn
    if _tls_observed or type(pgconn) is not pq.PGconn or not pgconn.ssl_in_use:
        return
    if not connection.info.host.endswith(".neon.tech"):
        return
    _tls_observed = True
    _log_neon_tls(pgconn, connection.info.get_parameters().get("sslmode"), "database")


def _log_neon_tls(pgconn, mode, scope):
    import ctypes
    import importlib
    import re

    from psycopg import pq

    group = "unavailable"
    openssl = "unavailable"
    if mode not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
        mode = "default"
    try:
        module = importlib.import_module(f"psycopg_{pq.__impl__}.pq")
        lib = ctypes.CDLL(module.__file__)
        lib.OpenSSL_version.argtypes = [ctypes.c_int]
        lib.OpenSSL_version.restype = ctypes.c_char_p
        version = re.match(rb"OpenSSL ([0-9.]+)", lib.OpenSSL_version(0) or b"")
        if version:
            openssl = version[1].decode("ascii")
        lib.PQsslStruct.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.PQsslStruct.restype = ctypes.c_void_p
        ssl = lib.PQsslStruct(pgconn.pgconn_ptr, b"OpenSSL")
        if ssl:
            lib.SSL_ctrl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]
            lib.SSL_ctrl.restype = ctypes.c_long
            lib.SSL_group_to_name.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.SSL_group_to_name.restype = ctypes.c_char_p
            # SSL_CTRL_GET_NEGOTIATED_GROUP backs OpenSSL's SSL_get_negotiated_group macro.
            name = lib.SSL_group_to_name(ssl, lib.SSL_ctrl(ssl, 134, 0, None)) or b""
            if re.fullmatch(rb"[a-zA-Z0-9_-]{1,48}", name):
                group = name.decode("ascii")
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        pass
    print(
        f"tubescribe_neon_tls group={group} sslmode={mode} openssl={openssl} scope={scope}",
        flush=True,
    )


def probe_neon_tls():
    """Temporary production probe. Stop after verified TLS, before authentication."""
    import select

    from psycopg import conninfo, pq

    global _tls_probe_started
    url = network_database()
    if not url or _tls_probe_started:
        return
    params = conninfo.conninfo_to_dict(url)
    tls_options = _neon_tls_options(params)
    if not tls_options or "," in params["host"]:
        return
    _tls_probe_started = True
    options = conninfo.make_conninfo(
        host=params["host"],
        port=params.get("port", "5432"),
        user="transport_probe",
        dbname="transport_probe",
        **tls_options,
    )
    conn = pq.PGconn.connect_start(options.encode())
    try:
        until = time.monotonic() + 4
        while (remaining := until - time.monotonic()) > 0:
            state = conn.connect_poll()
            if conn.status == pq.ConnStatus.AWAITING_RESPONSE and conn.ssl_in_use:
                _log_neon_tls(conn, "verify-full", "transport")
                return
            if state == pq.PollingStatus.READING:
                select.select([conn.socket], [], [], remaining)
            elif state == pq.PollingStatus.WRITING:
                select.select([], [conn.socket], [], remaining)
            else:
                return
    finally:
        conn.finish()


class PostgreSQLConnection:
    dialect = "postgres"

    def __init__(self, url, *, readonly=False, root=None):
        import psycopg

        try:
            params = psycopg.conninfo.conninfo_to_dict(url)
        except psycopg.ProgrammingError:
            params = {}
        self.connection = psycopg.connect(
            url,
            autocommit=True,
            row_factory=record_factory,
            connect_timeout=5,
            **_neon_tls_options(params),
        )
        try:
            _observe_neon_tls(self.connection)
        except Exception:
            # Diagnostics must never replace a successful database connection.
            pass
        self.depth = 0
        self.meter = Meter(root) if root is not None else None
        if readonly:
            self.connection.execute("SET default_transaction_read_only = on")

    def execute(self, sql, values=()):
        # Only qmark placeholders outside SQL literals are converted. Values never enter SQL.
        import re

        if values:
            sql = sql.replace("%", "%%")
        sql = re.sub(r"'(?:[^']|'')*'|\?", lambda m: "%s" if m[0] == "?" else m[0], sql)
        started = time.monotonic()
        try:
            cursor = self.connection.execute(sql, tuple(values) if values else None)
        except Exception:
            if self.meter:
                self.meter.record(None, time.monotonic() - started, error=True)
            raise
        if self.meter:
            self.meter.record(cursor, time.monotonic() - started)
        return cursor

    def __enter__(self):
        if self.depth == 0:
            self.connection.execute("BEGIN")
        self.depth += 1
        return self

    def __exit__(self, kind, value, traceback):
        self.depth -= 1
        if self.depth == 0:
            self.rollback() if kind else self.commit()

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def close(self):
        try:
            self.connection.close()
        finally:
            if self.meter:
                self.meter.flush()


def connect(root, *, readonly=False, must_exist=False):
    from .config import database_path

    if url := network_database():
        if readonly:
            # Session-level read-only settings must not enter a transaction pool
            # that can later lend that backend to a writing worker.
            url = os.environ.get("TUBESCRIBE_DATABASE_UNPOOLED_URL") or url
        return PostgreSQLConnection(url, readonly=readonly, root=root)
    path = database_path(root)
    db = (
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
        if readonly
        else sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=30)
        if must_exist
        else sqlite3.connect(path, timeout=30)
    )
    db.row_factory = sqlite3.Row
    # This is connection-local; schema-check startup must retain referential integrity
    # even when it never invokes the migration runner.
    db.execute("PRAGMA foreign_keys=ON")
    return db


def columns(db, table):
    if getattr(db, "dialect", "sqlite") == "postgres":
        return [
            r[0]
            for r in db.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=? ORDER BY ordinal_position",
                (table,),
            )
        ]
    return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]


def serialize(db, key):
    """Short transaction lock for dedupe, migrations, and maintenance coordination."""
    if getattr(db, "dialect", "sqlite") == "postgres":
        number = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
        db.execute("SELECT pg_advisory_xact_lock(?)", (number,))
    else:
        db.execute("BEGIN IMMEDIATE")


@operation("backup.export")
def export_sqlite(root, destination):
    """Portable snapshot for either backend, using one consistent source transaction."""
    from .migrations import migrate

    with (
        closing(connect(root, readonly=True)) as source,
        closing(sqlite3.connect(destination)) as target,
    ):
        migrate(target)
        source.execute("BEGIN ISOLATION LEVEL REPEATABLE READ" if network_database() else "BEGIN")
        try:
            from .migrations import has_table

            if has_table(source, "reader_library"):
                from .auth import ensure_reader_schema

                ensure_reader_schema(target)
            tables = [
                r[0]
                for r in target.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            ]
            # Row-copy triggers invalidate revisions. Copy the source's revision
            # rows last, after those triggers have run, preserving the snapshot.
            tables.sort(key=lambda table: table == "catalogue_revisions")
            for table in tables:
                target.execute(f"DELETE FROM {table}")
                names = columns(target, table)
                for row in source.execute(f"SELECT {','.join(names)} FROM {table}"):
                    target.execute(
                        f"INSERT INTO {table}({','.join(names)}) VALUES({','.join('?' for _ in names)})",
                        tuple(row),
                    )
            target.commit()
        finally:
            source.rollback()
