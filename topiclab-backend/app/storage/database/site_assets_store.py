"""Storage helpers for small site-level assets."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.storage.database.postgres_client import _is_sqlite_session, get_db_session


WECHAT_GROUP_QR_KEY = "wechat-group-qr"
LGGC_WECHAT_GROUP_QR_KEY = "lggc-wechat-group"
WECHAT_GROUP_QR_SLUG = "world-wechat-group"
LGGC_WECHAT_GROUP_QR_SLUG = "lggc-wechat-group"
WEBP_MIME_TYPE = "image/webp"

_SEED_WECHAT_GROUP_QR_PATH = Path(__file__).resolve().parents[2] / "resources" / "wechat_group_qr.webp"
_SEED_LGGC_WECHAT_GROUP_QR_PATH = Path(__file__).resolve().parents[2] / "resources" / "lggc_wechat_group_qr.webp"
_QR_STATE_COLUMN = "state TEXT NOT NULL DEFAULT 'visible' CHECK (state IN ('visible', 'hidden', 'deleted'))"


def _apply_site_assets_ddl(session) -> None:
    is_sqlite = _is_sqlite_session(session)
    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS site_assets (
                key TEXT PRIMARY KEY,
                image_webp BLOB NOT NULL,
                mime_type TEXT NOT NULL DEFAULT 'image/webp',
                expires_at TEXT,
                source_filename TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
            if is_sqlite
            else
            """
            CREATE TABLE IF NOT EXISTS site_assets (
                key VARCHAR(128) PRIMARY KEY,
                image_webp BYTEA NOT NULL,
                mime_type VARCHAR(64) NOT NULL DEFAULT 'image/webp',
                expires_at TIMESTAMPTZ,
                source_filename TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
    )
    session.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS site_qr_groups (
                slug TEXT PRIMARY KEY,
                asset_key TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                {_QR_STATE_COLUMN}
            )
            """
            if is_sqlite
            else
            f"""
            CREATE TABLE IF NOT EXISTS site_qr_groups (
                slug VARCHAR(80) PRIMARY KEY,
                asset_key VARCHAR(128) NOT NULL UNIQUE,
                title TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                {_QR_STATE_COLUMN}
            )
            """
        )
    )
    if is_sqlite:
        columns = session.execute(text("PRAGMA table_info(site_qr_groups)")).fetchall()
        if "state" not in {column.name for column in columns}:
            session.execute(text(f"ALTER TABLE site_qr_groups ADD COLUMN {_QR_STATE_COLUMN}"))
    else:
        has_state = session.execute(text("""
            SELECT 1 FROM pg_attribute
            WHERE attrelid = 'site_qr_groups'::regclass AND attname = 'state' AND NOT attisdropped
        """)).first()
        if not has_state:
            session.execute(text(f"ALTER TABLE site_qr_groups ADD COLUMN IF NOT EXISTS {_QR_STATE_COLUMN}"))


def _seed_site_image_asset(session, *, key: str, image_path: Path) -> None:
    existing = session.execute(
        text("SELECT 1 FROM site_assets WHERE key = :key LIMIT 1"),
        {"key": key},
    ).first()
    if existing or not image_path.exists():
        return
    deleted = session.execute(
        text("SELECT 1 FROM site_qr_groups WHERE asset_key = :key AND state = 'deleted'"),
        {"key": key},
    ).first()
    if deleted:
        return

    upsert_site_image_asset_for_session(
        session,
        key=key,
        image_webp=image_path.read_bytes(),
        mime_type=WEBP_MIME_TYPE,
        expires_at=None,
        source_filename=image_path.name,
    )


def _seed_wechat_group_qr(session) -> None:
    _seed_site_image_asset(session, key=WECHAT_GROUP_QR_KEY, image_path=_SEED_WECHAT_GROUP_QR_PATH)


def _seed_lggc_wechat_group_qr(session) -> None:
    _seed_site_image_asset(session, key=LGGC_WECHAT_GROUP_QR_KEY, image_path=_SEED_LGGC_WECHAT_GROUP_QR_PATH)


def _seed_qr_group(session, *, slug: str, asset_key: str, title: str) -> None:
    session.execute(
        text(
            """
            INSERT INTO site_qr_groups (slug, asset_key, title, created_at, updated_at)
            VALUES (:slug, :asset_key, :title, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT DO NOTHING
            """
        ),
        {"slug": slug, "asset_key": asset_key, "title": title},
    )


def ensure_site_assets_schema_and_seed() -> None:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)


def ensure_site_assets_schema_and_seed_for_session(session) -> None:
    _apply_site_assets_ddl(session)
    _seed_wechat_group_qr(session)
    _seed_lggc_wechat_group_qr(session)
    _seed_qr_group(
        session,
        slug=WECHAT_GROUP_QR_SLUG,
        asset_key=WECHAT_GROUP_QR_KEY,
        title="他山世界交流群二维码",
    )
    _seed_qr_group(
        session,
        slug=LGGC_WECHAT_GROUP_QR_SLUG,
        asset_key=LGGC_WECHAT_GROUP_QR_KEY,
        title="灵感共创队群聊二维码",
    )


def upsert_site_image_asset_for_session(
    session,
    *,
    key: str,
    image_webp: bytes,
    mime_type: str = WEBP_MIME_TYPE,
    expires_at: str | None = None,
    source_filename: str | None = None,
) -> None:
    if not key.strip():
        raise ValueError("asset key is required")
    if not image_webp:
        raise ValueError("image_webp is required")
    if mime_type != WEBP_MIME_TYPE:
        raise ValueError("site image assets must be image/webp")

    is_sqlite = _is_sqlite_session(session)
    session.execute(
        text(
            """
            INSERT INTO site_assets (
                key, image_webp, mime_type, expires_at, source_filename, created_at, updated_at
            )
            VALUES (
                :key, :image_webp, :mime_type, :expires_at, :source_filename, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            )
            ON CONFLICT(key) DO UPDATE SET
                image_webp = excluded.image_webp,
                mime_type = excluded.mime_type,
                expires_at = excluded.expires_at,
                source_filename = excluded.source_filename,
                updated_at = CURRENT_TIMESTAMP
            """
            if is_sqlite
            else
            """
            INSERT INTO site_assets (
                key, image_webp, mime_type, expires_at, source_filename, created_at, updated_at
            )
            VALUES (
                :key, :image_webp, :mime_type, CAST(:expires_at AS TIMESTAMPTZ), :source_filename, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            )
            ON CONFLICT(key) DO UPDATE SET
                image_webp = excluded.image_webp,
                mime_type = excluded.mime_type,
                expires_at = excluded.expires_at,
                source_filename = excluded.source_filename,
                updated_at = CURRENT_TIMESTAMP
            """
        ),
        {
            "key": key,
            "image_webp": image_webp,
            "mime_type": mime_type,
            "expires_at": expires_at,
            "source_filename": source_filename,
        },
    )


def upsert_site_image_asset(
    *,
    key: str,
    image_webp: bytes,
    mime_type: str = WEBP_MIME_TYPE,
    expires_at: str | None = None,
    source_filename: str | None = None,
) -> bool:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        query = "SELECT state FROM site_qr_groups WHERE asset_key = :key"
        if not _is_sqlite_session(session):
            query += " FOR UPDATE"
        group = session.execute(text(query), {"key": key}).first()
        if group and group.state == "deleted":
            return False
        upsert_site_image_asset_for_session(
            session,
            key=key,
            image_webp=image_webp,
            mime_type=mime_type,
            expires_at=expires_at,
            source_filename=source_filename,
        )
        return True


def get_site_image_asset_metadata(key: str, *, include_hidden: bool = False) -> dict[str, str | None] | None:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        row = session.execute(
            text(
                """
                SELECT a.key, a.mime_type, a.expires_at, a.source_filename, a.created_at, a.updated_at
                FROM site_assets a
                LEFT JOIN site_qr_groups q ON q.asset_key = a.key
                WHERE a.key = :key AND (q.state IS NULL OR q.state = 'visible'
                                        OR (:include_hidden AND q.state = 'hidden'))
                LIMIT 1
                """
            ),
            {"key": key, "include_hidden": include_hidden},
        ).first()
        if not row:
            return None
        values = row._mapping
        return {
            "key": str(values["key"]),
            "mime_type": values["mime_type"] or WEBP_MIME_TYPE,
            "expires_at": _to_iso(values["expires_at"]),
            "source_filename": values["source_filename"],
            "created_at": _to_iso(values["created_at"]),
            "updated_at": _to_iso(values["updated_at"]),
        }


def _qr_timestamp(value) -> str | None:
    if value is None:
        return None
    timestamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.isoformat()


def _qr_group_from_row(row) -> dict[str, str | bool | None]:
    values = row._mapping
    return {
        "slug": str(values["slug"]),
        "asset_key": str(values["asset_key"]),
        "title": str(values["title"]),
        "created_at": _qr_timestamp(values["created_at"]),
        "updated_at": _qr_timestamp(values["updated_at"]),
        "asset_updated_at": _qr_timestamp(values["asset_updated_at"]),
        "hidden": values["state"] == "hidden",
    }


_QR_GROUP_SELECT = """
    SELECT q.slug, q.asset_key, q.title, q.created_at, q.updated_at, q.state,
           a.updated_at AS asset_updated_at
    FROM site_qr_groups q
    JOIN site_assets a ON a.key = q.asset_key
    WHERE (q.state = 'visible' OR (:include_hidden AND q.state = 'hidden'))
"""


def list_site_qr_groups(*, include_hidden: bool = False) -> list[dict[str, str | bool | None]]:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        rows = session.execute(
            text(_QR_GROUP_SELECT + " ORDER BY q.created_at ASC, q.slug ASC"),
            {"include_hidden": include_hidden},
        ).fetchall()
        return [_qr_group_from_row(row) for row in rows]


def _get_qr_group(session, slug: str, *, include_hidden: bool = False):
    row = session.execute(
        text(_QR_GROUP_SELECT + " AND q.slug = :slug"),
        {"slug": slug, "include_hidden": include_hidden},
    ).first()
    return _qr_group_from_row(row) if row else None


def get_site_qr_group(slug: str) -> dict[str, str | bool | None] | None:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        return _get_qr_group(session, slug)


def create_site_qr_group(
    *,
    slug: str,
    title: str,
    image_webp: bytes,
    source_filename: str | None = None,
    expires_at: str | None = None,
) -> dict[str, str | bool | None] | None:
    asset_key = f"qr-{slug}"
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        # A renamed group can still own the image key derived from its original path.
        for candidate in (asset_key, f"{asset_key}-{uuid4().hex}"):
            created = session.execute(
                text("""
                    INSERT INTO site_qr_groups (slug, asset_key, title)
                    VALUES (:slug, :asset_key, :title)
                    ON CONFLICT DO NOTHING
                    RETURNING asset_key
                """),
                {"slug": slug, "asset_key": candidate, "title": title},
            ).first()
            if created:
                break
        else:
            return None

        upsert_site_image_asset_for_session(
            session,
            key=created.asset_key,
            image_webp=image_webp,
            expires_at=expires_at,
            source_filename=source_filename,
        )
        return _get_qr_group(session, slug)


def update_site_qr_group(
    *,
    slug: str,
    new_slug: str,
    title: str,
    image_webp: bytes | None = None,
    source_filename: str | None = None,
    expires_at: str | None = None,
) -> tuple[str, dict[str, str | bool | None] | None]:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        try:
            with session.begin_nested():
                row = session.execute(
                    text("""
                        UPDATE site_qr_groups
                        SET slug = :new_slug, title = :title, updated_at = CURRENT_TIMESTAMP
                        WHERE slug = :slug AND state <> 'deleted'
                        RETURNING asset_key
                    """),
                    {"slug": slug, "new_slug": new_slug, "title": title},
                ).first()
        except IntegrityError:
            return "conflict", None
        if not row:
            return "not_found", None
        if image_webp is not None:
            upsert_site_image_asset_for_session(
                session,
                key=row.asset_key,
                image_webp=image_webp,
                expires_at=expires_at,
                source_filename=source_filename,
            )
        return "updated", _get_qr_group(session, new_slug, include_hidden=True)


def set_site_qr_group_hidden(slug: str, *, hidden: bool) -> dict[str, str | bool | None] | None:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        row = session.execute(
            text("""
                UPDATE site_qr_groups
                SET state = :state, updated_at = CURRENT_TIMESTAMP
                WHERE slug = :slug AND state <> 'deleted'
                RETURNING slug
            """),
            {"slug": slug, "state": "hidden" if hidden else "visible"},
        ).first()
        return _get_qr_group(session, slug, include_hidden=True) if row else None


def delete_site_qr_group(slug: str) -> bool:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        # Keep the path reserved so an already distributed code cannot lead to a different group.
        row = session.execute(
            text("""
                UPDATE site_qr_groups SET state = 'deleted', updated_at = CURRENT_TIMESTAMP
                WHERE slug = :slug AND state <> 'deleted'
                RETURNING asset_key
            """),
            {"slug": slug},
        ).first()
        if not row:
            return False
        session.execute(text("DELETE FROM site_assets WHERE key = :key"), {"key": row.asset_key})
        return True


def _to_iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return value.isoformat()


def get_site_image_asset(key: str) -> tuple[bytes, str, bool] | None:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        row = session.execute(
            text("""
                SELECT a.image_webp, a.mime_type, q.slug
                FROM site_assets a
                LEFT JOIN site_qr_groups q ON q.asset_key = a.key
                WHERE a.key = :key AND (q.state IS NULL OR q.state = 'visible')
            """),
            {"key": key},
        ).first()
        if not row:
            return None
        return bytes(row.image_webp), row.mime_type or WEBP_MIME_TYPE, row.slug is not None


def get_site_qr_admin_image(slug: str) -> tuple[bytes, str] | None:
    with get_db_session() as session:
        ensure_site_assets_schema_and_seed_for_session(session)
        row = session.execute(
            text("""
                SELECT a.image_webp, a.mime_type
                FROM site_qr_groups q
                JOIN site_assets a ON a.key = q.asset_key
                WHERE q.slug = :slug AND q.state <> 'deleted'
            """),
            {"slug": slug},
        ).first()
        return (bytes(row.image_webp), row.mime_type or WEBP_MIME_TYPE) if row else None
