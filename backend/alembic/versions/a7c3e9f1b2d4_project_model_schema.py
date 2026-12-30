"""Project model schema: work locations, construction types, categories, rules, sources."""
import sqlalchemy as sa
from alembic import op

revision = "a7c3e9f1b2d4"
down_revision = "ce912fa078b1"
branch_labels = None
depends_on = None


def upgrade():
    # Work locations
    op.create_table(
        "work_locations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("sites.id"), nullable=False),
        sa.Column("section_id", sa.Integer(), sa.ForeignKey("sections.id"), nullable=True),
        sa.Column("zone_id", sa.Integer(), sa.ForeignKey("zones.id"), nullable=True),
        sa.Column("parent_id", sa.Integer(), sa.ForeignKey("work_locations.id"), nullable=True),
        sa.Column("kind", sa.String(24), nullable=False, server_default="area"),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("code", sa.String(64), nullable=True),
        sa.Column("elevation_label", sa.String(64), nullable=True),
        sa.Column("elevation_m", sa.Float(), nullable=True),
        sa.Column("axes", sa.String(120), nullable=True),
        sa.Column("site_part", sa.String(120), nullable=True),
        sa.Column("system_label", sa.String(64), nullable=True),
        sa.Column("point_from", sa.String(120), nullable=True),
        sa.Column("point_to", sa.String(120), nullable=True),
        sa.Column("pk_from_m", sa.Float(), nullable=True),
        sa.Column("pk_to_m", sa.Float(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.CheckConstraint("kind IN ('zone', 'level', 'room', 'area', 'network_segment')", name="ck_work_locations_kind"),
        sa.Index("ix_work_locations_site_id", "site_id"),
        sa.Index("ix_work_locations_section_id", "section_id"),
        sa.Index("ix_work_locations_zone_id", "zone_id"),
        sa.Index("ix_work_locations_parent_id", "parent_id"),
    )
    
    # Construction types
    op.create_table(
        "construction_types",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("parent_id", sa.Integer(), sa.ForeignKey("construction_types.id"), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.UniqueConstraint("code", name="uq_construction_types_code"),
        sa.Index("ix_construction_types_parent_id", "parent_id"),
    )
    
    # Work type - construction type link
    op.create_table(
        "work_type_construction_types",
        sa.Column("work_type_id", sa.Integer(), nullable=False),
        sa.Column("construction_type_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["work_type_id"], ["work_types.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["construction_type_id"], ["construction_types.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("work_type_id", "construction_type_id"),
    )
    
    # RD work rules
    op.create_table(
        "rd_work_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("source_kind", sa.String(32), nullable=False),
        sa.Column("name_pattern", sa.String(255), nullable=True),
        sa.Column("concrete_class", sa.String(32), nullable=True),
        sa.Column("construction_type_id", sa.Integer(), sa.ForeignKey("construction_types.id"), nullable=True),
        sa.Column("work_type_id", sa.Integer(), nullable=False),
        sa.Column("quantity_factor", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("scope_mode", sa.String(16), nullable=False, server_default="auto"),
        sa.Column("auto_apply", sa.Boolean(), nullable=False, server_default="true"),
        sa.ForeignKeyConstraint(["work_type_id"], ["work_types.id"], ondelete="RESTRICT"),
        sa.Index("ix_rd_work_rules_work_type_id", "work_type_id"),
        sa.Index("ix_rd_work_rules_construction_type_id", "construction_type_id"),
    )
    
    # Quantity sources
    op.create_table(
        "quantity_sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("work_item_id", sa.Integer(), sa.ForeignKey("album_work_items.id", ondelete="CASCADE"), nullable=True),
        sa.Column("material_item_id", sa.Integer(), sa.ForeignKey("album_material_items.id", ondelete="CASCADE"), nullable=True),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("album_id", sa.Integer(), sa.ForeignKey("drawing_albums.id", ondelete="CASCADE"), nullable=True),
        sa.Column("rd_revision_id", sa.String(64), nullable=True),
        sa.Column("sheet_no", sa.Integer(), nullable=True),
        sa.Column("table_id", sa.String(64), nullable=True),
        sa.Column("source_row_id", sa.String(64), nullable=True),
        sa.Column("excel_row_id", sa.Integer(), sa.ForeignKey("excel_history_rows.id", ondelete="SET NULL"), nullable=True),
        sa.Column("rule_id", sa.Integer(), sa.ForeignKey("rd_work_rules.id", ondelete="SET NULL"), nullable=True),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("is_overlap", sa.Boolean(), nullable=False, server_default="false"),
        sa.CheckConstraint("(work_item_id IS NOT NULL) != (material_item_id IS NOT NULL)", name="ck_quantity_sources_one_source"),
        sa.Index("ix_quantity_sources_work_item_id", "work_item_id"),
        sa.Index("ix_quantity_sources_material_item_id", "material_item_id"),
        sa.Index("ix_quantity_sources_album_id", "album_id"),
        sa.Index("ix_quantity_sources_rule_id", "rule_id"),
    )
    
    # Construction sources
    op.create_table(
        "construction_sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("construction_id", sa.Integer(), nullable=False),
        sa.Column("album_id", sa.Integer(), sa.ForeignKey("drawing_albums.id", ondelete="CASCADE"), nullable=True),
        sa.Column("sheet_no", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("dedupe_key", sa.String(255), nullable=False),
        sa.ForeignKeyConstraint(["construction_id"], ["album_constructions.id"], ondelete="CASCADE"),
        sa.Index("ix_construction_sources_construction_id", "construction_id"),
        sa.Index("ix_construction_sources_album_id", "album_id"),
        sa.UniqueConstraint("dedupe_key", name="uq_construction_sources_dedupe_key"),
    )
    
    # Add columns to existing tables (batch mode works on SQLite and PostgreSQL)
    with op.batch_alter_table("album_constructions") as batch:
        batch.add_column(sa.Column("construction_type_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("family_key", sa.String(64), nullable=True))
        batch.add_column(sa.Column("location_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_album_constructions_location_id", "work_locations",
                                 ["location_id"], ["id"])
    op.create_index("ix_album_constructions_construction_type_id", "album_constructions", ["construction_type_id"])
    op.create_index("ix_album_constructions_family_key", "album_constructions", ["family_key"])

    with op.batch_alter_table("work_type_categories") as batch:
        batch.add_column(sa.Column("code", sa.String(32), nullable=True))
        batch.add_column(sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("requires_construction", sa.Boolean(), nullable=False, server_default="false"))
    op.create_index("ix_work_type_categories_code", "work_type_categories", ["code"])

    for table in ("album_work_items", "album_material_items"):
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("origin", sa.String(16), nullable=False, server_default="manual"))
            batch.add_column(sa.Column("manual_locked", sa.Boolean(), nullable=False, server_default="false"))
            batch.add_column(sa.Column("location_id", sa.Integer(), nullable=True))
            batch.create_foreign_key(f"fk_{table}_location_id", "work_locations", ["location_id"], ["id"])
        op.create_index(f"ix_{table}_location_id", table, ["location_id"])

    for table in ("work_facts", "work_plans", "shift_reports", "shift_work_items", "shift_material_items"):
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("location_id", sa.Integer(), nullable=True))
            batch.create_foreign_key(f"fk_{table}_location_id", "work_locations", ["location_id"], ["id"])
        op.create_index(f"ix_{table}_location_id", table, ["location_id"])

    with op.batch_alter_table("work_plans") as batch:
        batch.add_column(sa.Column("construction_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_work_plans_construction_id", "album_constructions",
                                 ["construction_id"], ["id"])
    op.create_index("ix_work_plans_construction_id", "work_plans", ["construction_id"])


def downgrade():
    op.drop_index("ix_work_plans_construction_id", "work_plans")
    op.drop_index("ix_work_plans_location_id", "work_plans")
    with op.batch_alter_table("work_plans") as batch:
        batch.drop_column("construction_id")
        batch.drop_column("location_id")

    for table in ("work_facts", "shift_reports", "shift_work_items", "shift_material_items"):
        op.drop_index(f"ix_{table}_location_id", table)
        with op.batch_alter_table(table) as batch:
            batch.drop_column("location_id")

    for table in ("album_work_items", "album_material_items"):
        op.drop_index(f"ix_{table}_location_id", table)
        with op.batch_alter_table(table) as batch:
            batch.drop_column("location_id")
            batch.drop_column("manual_locked")
            batch.drop_column("origin")

    op.drop_index("ix_work_type_categories_code", "work_type_categories")
    with op.batch_alter_table("work_type_categories") as batch:
        batch.drop_column("requires_construction")
        batch.drop_column("sort_order")
        batch.drop_column("code")

    op.drop_index("ix_album_constructions_family_key", "album_constructions")
    op.drop_index("ix_album_constructions_construction_type_id", "album_constructions")
    with op.batch_alter_table("album_constructions") as batch:
        batch.drop_column("location_id")
        batch.drop_column("family_key")
        batch.drop_column("construction_type_id")

    op.drop_table("construction_sources")
    op.drop_table("quantity_sources")
    op.drop_table("rd_work_rules")
    op.drop_table("work_type_construction_types")
    op.drop_table("construction_types")
    op.drop_table("work_locations")
