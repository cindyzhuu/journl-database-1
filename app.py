import os
from datetime import datetime
from typing import List, Optional

from flask import Flask, jsonify, request, abort
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, event, CheckConstraint, UniqueConstraint, Table, Column, Integer, ForeignKey
from sqlalchemy.orm import relationship, Mapped, mapped_column
import click

# -----------------------------------------------------------------------------
# Config
# -----------------------------------------------------------------------------

DB_PATH = os.environ.get("JOURNAL_DB_PATH", "journal.db")

def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{DB_PATH}"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    return app

app = create_app()
db = SQLAlchemy(app)

# -----------------------------------------------------------------------------
# Models
# -----------------------------------------------------------------------------

# Many-to-many association table between Entry and Tag
entry_tags = Table(
    "entry_tags",
    db.metadata,
    Column("entry_id", Integer, ForeignKey("entries.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
    UniqueConstraint("entry_id", "tag_id", name="uq_entry_tag"),
)

class Entry(db.Model):
    __tablename__ = "entries"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(db.String(200), default="", nullable=False)
    content: Mapped[str] = mapped_column(db.Text, default="", nullable=False)

    # media_type is a simple enumerated text column
    media_type: Mapped[str] = mapped_column(
        db.String(32), default="text", nullable=False
    )  # allowed: text, voice, annotated_link, image, video, other

    is_draft: Mapped[bool] = mapped_column(db.Boolean, default=False, nullable=False)
    is_pinned: Mapped[bool] = mapped_column(db.Boolean, default=False, nullable=False)
    is_starred: Mapped[bool] = mapped_column(db.Boolean, default=False, nullable=False)

    created_at: Mapped[datetime] = mapped_column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    tags: Mapped[List["Tag"]] = relationship(
        "Tag", secondary=entry_tags, back_populates="entries", lazy="joined"
    )
    attachments: Mapped[List["MediaAttachment"]] = relationship(
        "MediaAttachment", back_populates="entry", cascade="all, delete-orphan", lazy="joined"
    )

    __table_args__ = (
        CheckConstraint(
            "media_type IN ('text','voice','annotated_link','image','video','other')",
            name="ck_entries_media_type",
        ),
    )

class Tag(db.Model):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(db.String(64), unique=True, nullable=False, index=True)

    entries: Mapped[List[Entry]] = relationship(
        "Entry", secondary=entry_tags, back_populates="tags"
    )

class MediaAttachment(db.Model):
    __tablename__ = "media_attachments"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(
        ForeignKey("entries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(db.String(2048), nullable=False)
    # optional: a per-attachment kind; you can also leave it null and rely on Entry.media_type
    kind: Mapped[Optional[str]] = mapped_column(db.String(32), nullable=True)  # e.g., "audio","image","link"
    description: Mapped[Optional[str]] = mapped_column(db.String(255), nullable=True)

    created_at: Mapped[datetime] = mapped_column(db.DateTime, default=datetime.utcnow, nullable=False)

    entry: Mapped[Entry] = relationship("Entry", back_populates="attachments")

# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def serialize_entry(e: Entry):
    return {
        "id": e.id,
        "title": e.title,
        "content": e.content,
        "media_type": e.media_type,
        "is_draft": e.is_draft,
        "is_pinned": e.is_pinned,
        "is_starred": e.is_starred,
        "tags": [t.name for t in e.tags],
        "attachments": [
            {"id": a.id, "url": a.url, "kind": a.kind, "description": a.description, "created_at": a.created_at.isoformat() + "Z"}
            for a in e.attachments
        ],
        "created_at": e.created_at.isoformat() + "Z",
        "updated_at": e.updated_at.isoformat() + "Z",
    }

def get_or_create_tags(tag_names: List[str]) -> List[Tag]:
    resolved = []
    for name in sorted(set([t.strip() for t in tag_names if t and t.strip()])):
        existing = Tag.query.filter_by(name=name).one_or_none()
        if existing:
            resolved.append(existing)
        else:
            new_t = Tag(name=name)
            db.session.add(new_t)
            resolved.append(new_t)
    return resolved

# -----------------------------------------------------------------------------
# REST API (optional—but handy)
# -----------------------------------------------------------------------------

@app.route("/health", methods=["GET"])
def health():
    return {"ok": True}

@app.route("/entries", methods=["GET"])
def list_entries():
    """
    Query params:
      q: substring in title/content
      tag: comma-separated tag filter (AND across multiple tags)
      starred, pinned, draft: bool filters
      media_type: filter by media_type
      limit, offset: pagination
      sort: created_at|updated_at (default=created_at)
      order: asc|desc (default=desc)
    """
    q = request.args.get("q", type=str)
    tag_filter = request.args.get("tag", type=str)
    starred = request.args.get("starred", type=str)
    pinned = request.args.get("pinned", type=str)
    draft = request.args.get("draft", type=str)
    media_type = request.args.get("media_type", type=str)
    limit = request.args.get("limit", default=50, type=int)
    offset = request.args.get("offset", default=0, type=int)
    sort = request.args.get("sort", default="created_at", type=str)
    order = request.args.get("order", default="desc", type=str)

    query = Entry.query

    if q:
        like = f"%{q}%"
        query = query.filter((Entry.title.ilike(like)) | (Entry.content.ilike(like)))

    if media_type:
        query = query.filter(Entry.media_type == media_type)

    def _b(s):  # parse "true"/"false"
        return s is not None and s.lower() in {"1", "true", "yes", "y"}

    if starred is not None:
        query = query.filter(Entry.is_starred == _b(starred))
    if pinned is not None:
        query = query.filter(Entry.is_pinned == _b(pinned))
    if draft is not None:
        query = query.filter(Entry.is_draft == _b(draft))

    if tag_filter:
        tags = [t.strip() for t in tag_filter.split(",") if t.strip()]
        for t in tags:  # AND semantics
            query = query.filter(Entry.tags.any(Tag.name == t))

    # sort & order
    sort_col = Entry.created_at if sort == "created_at" else Entry.updated_at
    if order.lower() == "asc":
        query = query.order_by(sort_col.asc())
    else:
        query = query.order_by(sort_col.desc())

    total = query.count()
    entries = query.offset(offset).limit(limit).all()
    return jsonify({"total": total, "items": [serialize_entry(e) for e in entries]})

@app.route("/entries/<int:entry_id>", methods=["GET"])
def get_entry(entry_id):
    e = Entry.query.get_or_404(entry_id)
    return jsonify(serialize_entry(e))

@app.route("/entries", methods=["POST"])
def create_entry():
    data = request.get_json(force=True, silent=False) or {}
    title = data.get("title", "").strip()
    content = data.get("content", "")
    media_type = data.get("media_type", "text")
    is_draft = bool(data.get("is_draft", False))
    is_pinned = bool(data.get("is_pinned", False))
    is_starred = bool(data.get("is_starred", False))
    tags = data.get("tags", []) or []

    if not title and not content:
        abort(400, description="Provide at least a title or content.")

    e = Entry(
        title=title or "(untitled)",
        content=content,
        media_type=media_type,
        is_draft=is_draft,
        is_pinned=is_pinned,
        is_starred=is_starred,
    )
    e.tags = get_or_create_tags(tags)

    db.session.add(e)
    db.session.commit()
    return jsonify(serialize_entry(e)), 201

@app.route("/entries/<int:entry_id>", methods=["PATCH", "PUT"])
def update_entry(entry_id):
    e = Entry.query.get_or_404(entry_id)
    data = request.get_json(force=True, silent=False) or {}

    for key in ("title", "content", "media_type"):
        if key in data:
            setattr(e, key, data[key])

    for key in ("is_draft", "is_pinned", "is_starred"):
        if key in data:
            setattr(e, key, bool(data[key]))

    if "tags" in data and isinstance(data["tags"], list):
        e.tags = get_or_create_tags(data["tags"])

    db.session.commit()
    return jsonify(serialize_entry(e))

@app.route("/entries/<int:entry_id>", methods=["DELETE"])
def delete_entry(entry_id):
    e = Entry.query.get_or_404(entry_id)
    db.session.delete(e)
    db.session.commit()
    return "", 204

# --- Tags ---

@app.route("/tags", methods=["GET"])
def list_tags():
    tags = Tag.query.order_by(Tag.name.asc()).all()
    return jsonify([{"id": t.id, "name": t.name} for t in tags])

@app.route("/tags", methods=["POST"])
def create_tag():
    data = request.get_json(force=True, silent=False) or {}
    name = (data.get("name") or "").strip()
    if not name:
        abort(400, description="Tag name required.")
    existing = Tag.query.filter_by(name=name).one_or_none()
    if existing:
        return jsonify({"id": existing.id, "name": existing.name}), 200
    t = Tag(name=name)
    db.session.add(t)
    db.session.commit()
    return jsonify({"id": t.id, "name": t.name}), 201

@app.route("/entries/<int:entry_id>/tags", methods=["POST"])
def tag_entry(entry_id):
    e = Entry.query.get_or_404(entry_id)
    data = request.get_json(force=True, silent=False) or {}
    tags = data.get("tags", [])
    e.tags = list(set(e.tags + get_or_create_tags(tags)))
    db.session.commit()
    return jsonify(serialize_entry(e))

@app.route("/entries/<int:entry_id>/tags", methods=["DELETE"])
def untag_entry(entry_id):
    e = Entry.query.get_or_404(entry_id)
    data = request.get_json(force=True, silent=False) or {}
    names = set([n.strip() for n in data.get("tags", []) if n and n.strip()])
    e.tags = [t for t in e.tags if t.name not in names]
    db.session.commit()
    return jsonify(serialize_entry(e))

# --- Media Attachments ---

@app.route("/entries/<int:entry_id>/attachments", methods=["GET"])
def list_attachments(entry_id):
    e = Entry.query.get_or_404(entry_id)
    return jsonify([{"id": a.id, "url": a.url, "kind": a.kind, "description": a.description,
                    "created_at": a.created_at.isoformat() + "Z"} for a in e.attachments])

@app.route("/entries/<int:entry_id>/attachments", methods=["POST"])
def add_attachment(entry_id):
    e = Entry.query.get_or_404(entry_id)
    data = request.get_json(force=True, silent=False) or {}
    url = (data.get("url") or "").strip()
    if not url:
        abort(400, description="Attachment url required.")
    kind = data.get("kind")
    description = data.get("description")
    a = MediaAttachment(entry=e, url=url, kind=kind, description=description)
    db.session.add(a)
    db.session.commit()
    return jsonify({"id": a.id, "url": a.url, "kind": a.kind, "description": a.description,
                    "created_at": a.created_at.isoformat() + "Z"}), 201

@app.route("/attachments/<int:attachment_id>", methods=["DELETE"])
def delete_attachment(attachment_id):
    a = MediaAttachment.query.get_or_404(attachment_id)
    db.session.delete(a)
    db.session.commit()
    return "", 204

# -----------------------------------------------------------------------------
# CLI Commands (use `flask --app app.py <command>`)
# -----------------------------------------------------------------------------

@app.cli.command("init-db")
def init_db():
    """Create tables if they don't exist."""
    db.create_all()
    click.echo(f"Initialized database at {DB_PATH}")

@app.cli.command("drop-db")
@click.confirmation_option(prompt="This will DROP all tables. Continue?")
def drop_db():
    """Drop all tables."""
    db.drop_all()
    click.echo("Dropped all tables.")

@app.cli.command("add-entry")
@click.option("--title", prompt=True)
@click.option("--content", prompt=True)
@click.option("--media-type", default="text", show_default=True,
              type=click.Choice(["text","voice","annotated_link","image","video","other"]))
@click.option("--tag", "tags", multiple=True, help="Repeat for multiple tags, e.g., --tag work --tag ideas")
@click.option("--draft/--no-draft", default=False, show_default=True)
@click.option("--pinned/--no-pinned", default=False, show_default=True)
@click.option("--starred/--no-starred", default=False, show_default=True)
def cli_add_entry(title, content, media_type, tags, draft, pinned, starred):
    """Create a new entry."""
    e = Entry(
        title=title or "(untitled)", content=content, media_type=media_type,
        is_draft=draft, is_pinned=pinned, is_starred=starred
    )
    e.tags = get_or_create_tags(list(tags))
    db.session.add(e)
    db.session.commit()
    click.echo(f"Created entry #{e.id}")

@app.cli.command("list-entries")
@click.option("--q", default=None, help="Search substring")
@click.option("--tag", "tag_filters", multiple=True)
@click.option("--media-type", default=None)
@click.option("--starred", is_flag=True, default=False)
@click.option("--pinned", is_flag=True, default=False)
@click.option("--draft", is_flag=True, default=False)
@click.option("--limit", default=50)
@click.option("--offset", default=0)
@click.option("--sort", default="created_at", type=click.Choice(["created_at","updated_at"]))
@click.option("--order", default="desc", type=click.Choice(["asc","desc"]))
def cli_list_entries(q, tag_filters, media_type, starred, pinned, draft, limit, offset, sort, order):
    """List entries with optional filters."""
    query = Entry.query
    if q:
        like = f"%{q}%"
        query = query.filter((Entry.title.ilike(like)) | (Entry.content.ilike(like)))
    if media_type:
        query = query.filter(Entry.media_type == media_type)
    if starred:
        query = query.filter(Entry.is_starred.is_(True))
    if pinned:
        query = query.filter(Entry.is_pinned.is_(True))
    if draft:
        query = query.filter(Entry.is_draft.is_(True))
    for t in tag_filters:
        query = query.filter(Entry.tags.any(Tag.name == t))
    sort_col = Entry.created_at if sort == "created_at" else Entry.updated_at
    query = query.order_by(getattr(sort_col, order)())
    entries = query.offset(offset).limit(limit).all()
    for e in entries:
        click.echo(f"[#{e.id}] {e.title}  (media_type={e.media_type}, draft={e.is_draft}, pinned={e.is_pinned}, starred={e.is_starred})")
        if e.tags:
            click.echo("   tags: " + ", ".join(t.name for t in e.tags))
        if e.attachments:
            click.echo("   attachments:")
            for a in e.attachments:
                click.echo(f"     - ({a.id}) {a.url}  kind={a.kind or '-'}  desc={a.description or '-'}")

@app.cli.command("edit-entry")
@click.argument("entry_id", type=int)
@click.option("--title", default=None)
@click.option("--content", default=None)
@click.option("--media-type", default=None, type=click.Choice(["text","voice","annotated_link","image","video","other"]))
@click.option("--set-draft/--unset-draft", default=None)
@click.option("--set-pinned/--unset-pinned", default=None)
@click.option("--set-starred/--unset-starred", default=None)
@click.option("--replace-tags", "replace_tags", multiple=True, help="If provided, REPLACES all tags with these.")
def cli_edit_entry(entry_id, title, content, media_type, set_draft, set_pinned, set_starred, replace_tags):
    """Edit an entry."""
    e = Entry.query.get(entry_id)
    if not e:
        raise click.ClickException(f"No entry #{entry_id}")
    if title is not None:
        e.title = title
    if content is not None:
        e.content = content
    if media_type is not None:
        e.media_type = media_type
    if set_draft is not None:
        e.is_draft = set_draft
    if set_pinned is not None:
        e.is_pinned = set_pinned
    if set_starred is not None:
        e.is_starred = set_starred
    if replace_tags:
        e.tags = get_or_create_tags(list(replace_tags))
    db.session.commit()
    click.echo(f"Updated entry #{entry_id}")

@app.cli.command("delete-entry")
@click.argument("entry_id", type=int)
def cli_delete_entry(entry_id):
    """Delete an entry."""
    e = Entry.query.get(entry_id)
    if not e:
        raise click.ClickException(f"No entry #{entry_id}")
    db.session.delete(e)
    db.session.commit()
    click.echo(f"Deleted entry #{entry_id}")

@app.cli.command("add-tag")
@click.option("--name", prompt=True)
def cli_add_tag(name):
    """Create a tag (idempotent)."""
    name = (name or "").strip()
    if not name:
        raise click.ClickException("Tag name required.")
    existing = Tag.query.filter_by(name=name).one_or_none()
    if existing:
        click.echo(f"Tag already exists: {existing.name} (#{existing.id})")
        return
    t = Tag(name=name)
    db.session.add(t)
    db.session.commit()
    click.echo(f"Created tag #{t.id}: {t.name}")

@app.cli.command("tag-entry")
@click.argument("entry_id", type=int)
@click.option("--tag", "tags", multiple=True, required=True)
def cli_tag_entry(entry_id, tags):
    """Attach tags to an entry."""
    e = Entry.query.get(entry_id)
    if not e:
        raise click.ClickException(f"No entry #{entry_id}")
    e.tags = list(set(e.tags + get_or_create_tags(list(tags))))
    db.session.commit()
    click.echo(f"Tagged entry #{entry_id}: {', '.join(t.name for t in e.tags)}")

@app.cli.command("untag-entry")
@click.argument("entry_id", type=int)
@click.option("--tag", "tags", multiple=True, required=True)
def cli_untag_entry(entry_id, tags):
    """Remove tags from an entry."""
    e = Entry.query.get(entry_id)
    if not e:
        raise click.ClickException(f"No entry #{entry_id}")
    names = set(t.strip() for t in tags if t.strip())
    e.tags = [t for t in e.tags if t.name not in names]
    db.session.commit()
    click.echo(f"Updated tags for entry #{entry_id}: {', '.join(t.name for t in e.tags) if e.tags else '(none)'}")

@app.cli.command("add-attachment")
@click.argument("entry_id", type=int)
@click.option("--url", prompt=True)
@click.option("--kind", default=None)
@click.option("--description", default=None)
def cli_add_attachment(entry_id, url, kind, description):
    """Attach a media link to an entry."""
    e = Entry.query.get(entry_id)
    if not e:
        raise click.ClickException(f"No entry #{entry_id}")
    a = MediaAttachment(entry=e, url=url.strip(), kind=kind, description=description)
    db.session.add(a)
    db.session.commit()
    click.echo(f"Added attachment #{a.id} to entry #{entry_id}")

@app.cli.command("del-attachment")
@click.argument("attachment_id", type=int)
def cli_del_attachment(attachment_id):
    """Delete an attachment by id."""
    a = MediaAttachment.query.get(attachment_id)
    if not a:
        raise click.ClickException(f"No attachment #{attachment_id}")
    db.session.delete(a)
    db.session.commit()
    click.echo(f"Deleted attachment #{attachment_id}")

# -----------------------------------------------------------------------------
# Entry point (optional dev server)
# -----------------------------------------------------------------------------

if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(debug=True)
