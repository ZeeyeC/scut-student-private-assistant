"""Add virtual folders and optional folder membership to saved sources."""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE folders (
            id TEXT PRIMARY KEY NOT NULL,
            owner_id TEXT NOT NULL,
            name TEXT NOT NULL,
            parent_id TEXT,
            scope_type TEXT NOT NULL DEFAULT 'general'
                CHECK (scope_type IN ('course', 'project', 'general')),
            revision INTEGER NOT NULL DEFAULT 1,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            UNIQUE (owner_id, id),
            FOREIGN KEY (owner_id, parent_id)
                REFERENCES folders(owner_id, id) ON DELETE CASCADE
        )
    """)
    op.execute("CREATE INDEX ix_folders_owner_parent ON folders(owner_id, parent_id)")
    op.execute(
        "ALTER TABLE resources ADD COLUMN folder_id TEXT REFERENCES folders(id) ON DELETE SET NULL"
    )
    op.create_index("ix_resources_folder_id", "resources", ["folder_id"])


def downgrade():
    op.drop_index("ix_resources_folder_id", table_name="resources")
    op.execute("ALTER TABLE resources DROP COLUMN folder_id")
    op.drop_table("folders")
