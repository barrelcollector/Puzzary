"""Encrypted logical backups and clean-instance restoration."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import DateTime, JSON, LargeBinary, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.backup_archive import BackupError, CHUNK, MAX_ARCHIVE, MAX_CONTENT, passphrase_bytes, private_file, seal, unseal
from app.database import Base
from app.models import AppSetting, PermissionAudit, User
from app.version import __version__


logger = logging.getLogger(__name__)
FORMAT = "puzzary.server.backup.v1"
SETTINGS_KEY = "server_backup_schedule"
RESULT_KEY = "server_backup_result"
NAME_PATTERN = re.compile(r"(?:manual|scheduled|recovery)-\d{8}T\d{6}Z-[a-f0-9]{12}\.pzyb")
STAGE_PATTERN = re.compile(r"[a-f0-9]{32}")
PHOTO_PATTERN = re.compile(r"uploads/([1-9]\d{0,18})\.(png|jpg|jpeg|webp)")
PHOTO_LIMIT = 10 * CHUNK
ROW_LIMIT = 48 * CHUNK
TRANSIENT_TABLES = {
    "demo_sessions", "demo_start_windows",
    "password_recovery_tokens", "native_auth_challenges", "oidc_auth_attempts", "push_deliveries", "push_subscriptions",
}
OWN_SETTINGS = {SETTINGS_KEY, RESULT_KEY}
CLEAN_TABLES = {"puzzles", "published_issues", "puzzle_series", "puzzle_collections", "account_groups", "content_items"}


class Entry(BaseModel, extra="forbid"):
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size: int = Field(ge=0, le=MAX_CONTENT)
    count: int | None = Field(default=None, ge=0)


class Manifest(BaseModel, extra="forbid"):
    format: str
    version: str
    revision: str
    created_at: datetime
    source_url: str
    key_salt: str = Field(pattern=r"^[a-f0-9]{32}$")
    key_check: str = Field(pattern=r"^[a-f0-9]{64}$")
    packages: dict[str, str]
    members: dict[str, Entry]


def backup_root(uploads: Path) -> Path:
    root = uploads.resolve().parent / "server-backups"
    root.mkdir(mode=0o700, exist_ok=True, parents=True)
    if os.name != "nt":
        root.chmod(0o700)
    return root


@contextmanager
def operation(root: Path):
    """Serialize scheduled, manual, and restore operations on the same data volume."""
    with (root / ".lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise BackupError("Another backup or restore is in progress. Try again shortly.") from error
        else:
            import fcntl
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise BackupError("Another backup or restore is in progress. Try again shortly.") from error
        yield


def archive_name(kind):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{kind}-{stamp}-{uuid4().hex[:12]}.pzyb"


def archives(root):
    return sorted((path for path in root.glob("*.pzyb") if NAME_PATTERN.fullmatch(path.name) and
                   path.is_file() and not path.is_symlink()), key=lambda path: path.stat().st_mtime, reverse=True)


def named_archive(root, name):
    path = root / name
    if not NAME_PATTERN.fullmatch(name) or path.is_symlink() or not path.is_file():
        raise BackupError("Backup file not found.")
    return path


def staged_archive(root, identifier):
    path = root / f".preview-{identifier}"
    if not STAGE_PATTERN.fullmatch(identifier) or path.is_symlink() or not path.is_file():
        raise BackupError("The restore preview expired. Upload the backup again.")
    return path


def stage(root, upload):
    filename = root / f".preview-{uuid4().hex}"
    expire_previews(root)
    try:
        with private_file(filename) as output:
            size = 0
            while chunk := upload.read(CHUNK):
                size += len(chunk)
                if size > MAX_ARCHIVE:
                    raise BackupError("The uploaded file is larger than 512 MiB.")
                output.write(chunk)
        return filename
    except Exception:
        filename.unlink(missing_ok=True)
        raise


def expire_previews(root):
    cutoff = datetime.now(timezone.utc).timestamp() - 1800
    for path in root.glob(".preview-*"):
        if STAGE_PATTERN.fullmatch(path.name.removeprefix(".preview-")):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                pass


def current_revision(conn):
    return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def table_files():
    return {f"records/{table.name}.jsonl": table for table in Base.metadata.sorted_tables}


def key_check(secret, salt):
    return hmac.new(secret.encode("utf-8"), b"puzzary.backup.key.v1\0" + bytes.fromhex(salt), hashlib.sha256).hexdigest()


def file_digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def export_value(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, memoryview)):
        return base64.b64encode(value).decode("ascii")
    return value


def restore_values(row, table):
    if not isinstance(row, dict) or row.keys() != set(table.columns.keys()):
        raise BackupError(f"The {table.name} records do not match this version's schema.")
    for column in table.columns:
        value = row[column.name]
        if value is None:
            if not column.nullable and not isinstance(column.type, JSON):
                raise BackupError(f"The backup contains an incomplete {table.name} record.")
            continue
        if isinstance(column.type, DateTime):
            date = datetime.fromisoformat(value)
            row[column.name] = date.replace(tzinfo=timezone.utc) if column.type.timezone and date.tzinfo is None else date
        elif isinstance(column.type, LargeBinary):
            row[column.name] = base64.b64decode(value, validate=True)
    return row


class MemberWriter:
    def __init__(self, output, maximum):
        self.output = output
        self.digest = hashlib.sha256()
        self.size = 0
        self.maximum = maximum

    def write(self, data):
        self.size += len(data)
        if self.size > self.maximum:
            raise BackupError("The backup exceeds its supported size. Use a host-side backup.")
        self.digest.update(data)
        self.output.write(data)

    def entry(self, count=None):
        return Entry(size=self.size, sha256=self.digest.hexdigest(), count=count)


def archive_photo(zipper, uploads, row, remaining):
    source = Path(row["file_path"]).resolve()
    if not source.is_relative_to(uploads.resolve()) or not source.is_file():
        raise BackupError("A photo referenced by the database is missing. Retry after checking application storage.")
    name = f"uploads/{row['id']}{source.suffix.lower()}"
    if not PHOTO_PATTERN.fullmatch(name):
        raise BackupError("An uploaded photo uses an unsupported stored filename.")
    try:
        with source.open("rb") as original, zipper.open(name, "w") as destination:
            writer = MemberWriter(destination, min(PHOTO_LIMIT, remaining))
            while data := original.read(CHUNK):
                writer.write(data)
    except FileNotFoundError as error:
        raise BackupError("An upload changed during the backup. Retry to capture a consistent snapshot.") from error
    row["file_path"] = name
    return name, writer.entry()


@contextmanager
def snapshot(engine):
    with engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            if conn.dialect.name == "sqlite":
                conn.exec_driver_sql("BEGIN")
            else:
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            yield conn


def create_backup(engine, root, uploads, passphrase, secret, source_url, packages, kind="manual"):
    """The caller holds the volume lock. Files become visible only after encryption finishes."""
    passphrase_bytes(passphrase)
    name = archive_name(kind)
    with tempfile.TemporaryDirectory(dir=root) as folder, tempfile.TemporaryFile(dir=root) as plain:
        encrypted = Path(folder) / "encrypted"
        with ZipFile(plain, "w", compression=ZIP_DEFLATED, compresslevel=3) as zipper, snapshot(engine) as conn:
            revision = current_revision(conn)
            members = {}
            total = 0
            # ZIP members cannot be open for writing concurrently. Copy referenced photos first.
            for row in conn.execute(select(Base.metadata.tables["puzzle_photos"])).mappings():
                photo = dict(row)
                photo_name, member = archive_photo(zipper, uploads, photo, MAX_CONTENT - total)
                members[photo_name] = member
                total += member.size
            photo_names = {int(PHOTO_PATTERN.fullmatch(name)[1]): name for name in members}
            for member_name, table in table_files().items():
                with zipper.open(member_name, "w", force_zip64=True) as entry:
                    writer = MemberWriter(entry, MAX_CONTENT - total)
                    count = 0
                    if table.name not in TRANSIENT_TABLES:
                        for raw in conn.execute(select(table).execution_options(yield_per=200)).mappings():
                            row = dict(raw)
                            if table.name == "app_settings" and row["key"] in OWN_SETTINGS:
                                continue
                            if table.name == "puzzle_photos":
                                row["file_path"] = photo_names[row["id"]]
                            line = (json.dumps({key: export_value(value) for key, value in row.items()},
                                               ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
                            if len(line) > ROW_LIMIT:
                                raise BackupError("A database record exceeds the portable backup size limit.")
                            writer.write(line)
                            count += 1
                    members[member_name] = writer.entry(count)
                    total += writer.size
            salt = secrets.token_hex(16)
            manifest = Manifest(format=FORMAT, version=__version__, revision=revision, created_at=datetime.now(timezone.utc),
                                source_url=source_url, key_salt=salt, key_check=key_check(secret, salt), packages=packages, members=members)
            zipper.writestr("manifest.json", manifest.model_dump_json())
        seal(plain, encrypted, passphrase)
        os.replace(encrypted, root / name)
    return root / name


def read_records(zipper, name, table):
    with zipper.open(name) as source:
        while line := source.readline(ROW_LIMIT + 1):
            if len(line) > ROW_LIMIT:
                raise BackupError(f"A record in {table.name} is too large.")
            yield restore_values(json.loads(line), table)


@contextmanager
def open_backup(path, passphrase, root, secret, revision, packages):
    with unseal(path, passphrase, root) as plain:
        try:
            with ZipFile(plain) as zipper:
                infos = zipper.infolist()
                names = {entry.filename for entry in infos}
                if (len(names) != len(infos) or "manifest.json" not in names
                        or sum(info.file_size for info in infos) > MAX_CONTENT
                        or zipper.getinfo("manifest.json").file_size > 16 * CHUNK):
                    raise BackupError("The backup has an invalid or oversized manifest.")
                manifest = Manifest.model_validate_json(zipper.read("manifest.json"))
                if manifest.format != FORMAT or manifest.revision != revision:
                    raise BackupError("The target schema does not match this backup. Restore with the source Puzzary version, then upgrade.")
                if not hmac.compare_digest(manifest.key_check, key_check(secret, manifest.key_salt)):
                    raise BackupError("The target SESSION_SECRET differs from the source. Configure the same secret before restoring.")
                if missing := [f"{slug} {version}" for slug, version in manifest.packages.items() if packages.get(slug) != version]:
                    raise BackupError("Install matching plugin releases and restart Puzzary before restoring: " + ", ".join(missing[:20]))
                tables = table_files()
                if set(manifest.members) != names - {"manifest.json"} or not tables.keys() <= manifest.members.keys():
                    raise BackupError("The manifest does not match the files in this backup.")
                referenced = set()
                for name, member in manifest.members.items():
                    info = zipper.getinfo(name)
                    if name not in tables and not PHOTO_PATTERN.fullmatch(name):
                        raise BackupError("The backup contains an unsupported file path.")
                    if member.size != info.file_size or (name not in tables and member.size > PHOTO_LIMIT):
                        raise BackupError("A backup file does not match its declared size.")
                    with zipper.open(name) as content:
                        if hashlib.file_digest(content, "sha256").hexdigest() != member.sha256:
                            raise BackupError("A backup file failed its integrity check.")
                    if name in tables:
                        count = 0
                        for row in read_records(zipper, name, tables[name]):
                            if name == "records/puzzle_photos.jsonl":
                                photo = PHOTO_PATTERN.fullmatch(row["file_path"])
                                if not photo or int(photo[1]) != row["id"]:
                                    raise BackupError("A photo record has an invalid backup reference.")
                                referenced.add(row["file_path"])
                            count += 1
                        if count != member.count or (tables[name].name in TRANSIENT_TABLES and count):
                            raise BackupError("The manifest record counts do not match the archive.")
                if referenced != set(manifest.members) - set(tables):
                    raise BackupError("The backup photo index does not match the uploaded files.")
                yield manifest, zipper
        except (BadZipFile, ValidationError, ValueError, TypeError, OverflowError) as error:
            if isinstance(error, BackupError):
                raise
            raise BackupError("The decrypted backup contains invalid records or metadata.") from error


def target_conflicts(conn):
    tables = Base.metadata.tables
    counts = {name: conn.scalar(select(func.count()).select_from(tables[name]))
              for name in sorted(CLEAN_TABLES & tables.keys())}
    counts["users"] = conn.scalar(select(func.count()).select_from(tables["users"]))
    return {name: count for name, count in counts.items() if count > (1 if name == "users" else 0)}


def preview(engine, path, passphrase, root, secret, packages):
    with engine.connect() as conn:
        revision, conflicts = current_revision(conn), target_conflicts(conn)
    with open_backup(path, passphrase, root, secret, revision, packages) as (manifest, _):
        return {
            "source_url": manifest.source_url, "version": manifest.version, "revision": manifest.revision,
            "created_at": manifest.created_at.isoformat(), "conflicts": conflicts,
            "records": {Path(name).stem: member.count for name, member in manifest.members.items() if member.count},
            "photos": sum(name.startswith("uploads/") for name in manifest.members),
        }


def migrated_record(table, row, upload_dir, source_url, target_url, target_sessions):
    if table.name == "puzzle_photos":
        row["file_path"] = str(upload_dir / Path(row["file_path"]).name)
    elif table.name == "users":
        active_versions = {row["session_version"], target_sessions.get(row["id"])}
        version = secrets.randbelow(2**30) + 2
        while version in active_versions:
            version = secrets.randbelow(2**30) + 2
        row["session_version"] = version
        for column in ("reset_token_hash", "reset_token_expires_at", "email_verification_token_hash",
                       "email_verification_expires_at", "email_verification_sent_at"):
            row[column] = None
    elif table.name == "puzzle_guest_sessions":
        row["token_hash"] = secrets.token_hex(32)
    elif table.name == "group_members":
        row["guest_token_hash"] = None
        row["seen_at"] = None
        row["focus"] = ""
        row["presence"] = None
    elif table.name == "app_settings":
        if row["key"] == "public_base_url":
            row["value"] = target_url
        if row["key"] == "oidc_login_mode" and source_url != target_url:
            row["value"] = "local"
    return row


def reset_sequence(conn, table):
    keys = list(table.primary_key)
    if len(keys) != 1 or keys[0].autoincrement is False:
        return
    key = keys[0]
    sequence = conn.scalar(text("SELECT pg_get_serial_sequence(:table, :column)"), {"table": table.name, "column": key.name})
    if sequence:
        maximum = conn.scalar(select(func.max(key))) or 0
        # PostgreSQL quotes the identifier returned by pg_get_serial_sequence.
        conn.exec_driver_sql(f"ALTER SEQUENCE {sequence} RESTART WITH {max(1, maximum + 1)}")


def apply_restore(engine, root, uploads, path, passphrase, secret, target_url, packages, operator_id):
    """Restore into a clean target. Data and audit history commit in one transaction."""
    with engine.connect() as connection:
        revision = current_revision(connection)
        if target_conflicts(connection):
            raise BackupError("This instance already has user data. Use a clean instance for restore.")
    identifier = uuid4().hex
    destination = uploads.resolve() / f".restore-{identifier}"
    committed = False
    try:
        with open_backup(path, passphrase, root, secret, revision, packages) as (manifest, zipper):
            recovery = create_backup(engine, root, uploads, passphrase, secret, target_url, packages, "recovery")
            uploads.mkdir(parents=True, exist_ok=True)
            photos = [name for name in manifest.members if PHOTO_PATTERN.fullmatch(name)]
            if photos:
                destination.mkdir(mode=0o700)
                for name in photos:
                    with zipper.open(name) as source, private_file(destination / Path(name).name) as output:
                        shutil.copyfileobj(source, output, CHUNK)
                        output.flush()
                        os.fsync(output.fileno())
                if os.name != "nt":
                    for directory in (destination, uploads.resolve()):
                        descriptor = os.open(directory, os.O_RDONLY)
                        try:
                            os.fsync(descriptor)
                        finally:
                            os.close(descriptor)
            tables = table_files()
            with engine.connect() as conn:
                postgres = conn.dialect.name == "postgresql"
                if not postgres:
                    conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                    conn.commit()
                with conn.begin():
                    if postgres:
                        names = ", ".join(conn.dialect.identifier_preparer.quote(table.name) for table in tables.values())
                        conn.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
                        conn.exec_driver_sql(f"LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE")
                    else:
                        conn.exec_driver_sql("BEGIN IMMEDIATE")
                    if target_conflicts(conn) or current_revision(conn) != revision:
                        raise BackupError("The target changed after the preview. Restore was canceled.")
                    target_sessions = dict(conn.execute(select(User.id, User.session_version)).all())
                    for table in reversed(list(tables.values())):
                        conn.execute(table.delete())
                    for name, table in tables.items():
                        batch = []
                        for row in read_records(zipper, name, table):
                            batch.append(migrated_record(
                                table, row, destination, manifest.source_url, target_url, target_sessions,
                            ))
                            if len(batch) == 100:
                                conn.execute(table.insert(), batch)
                                batch.clear()
                        if batch:
                            conn.execute(table.insert(), batch)
                        if postgres:
                            reset_sequence(conn, table)
                    settings_table = AppSetting.__table__
                    if conn.scalar(select(settings_table.c.key).where(settings_table.c.key == "public_base_url")) is None:
                        conn.execute(settings_table.insert().values(key="public_base_url", value=target_url))
                    with Session(bind=conn) as db:
                        admins = db.scalars(select(User).where(User.is_active.is_(True), User.password_hash.is_not(None)))
                        admin = next((user for user in admins if user.can("settings.manage") and user.can("roles.manage")), None)
                        if admin is None:
                            raise BackupError("Restore requires a password-enabled administrator in the backup.")
                        admin_id = admin.id
                    conn.execute(PermissionAudit.__table__.insert().values(
                        actor_id=admin_id, subject_type="server_backup", subject_id=identifier, action="backup.restored",
                        before={"target_operator_id": operator_id, "recovery": recovery.name},
                        after={"source_version": manifest.version, "photos": len(photos)},
                    ))
                committed = True
        return recovery.name
    finally:
        if not committed and destination.is_dir():
            # A disconnected client can miss the commit acknowledgement. Only discard files
            # after confirming that no restored row points to this directory.
            try:
                with engine.connect() as conn:
                    path_column = Base.metadata.tables["puzzle_photos"].c.file_path
                    referenced = conn.scalar(select(path_column).where(
                        path_column.startswith(str(destination) + os.sep, autoescape=True),
                    ).limit(1))
                if referenced is None:
                    shutil.rmtree(destination)
            except (OSError, SQLAlchemyError):
                logger.warning("Could not verify removal of restore staging directory %s.", identifier)
