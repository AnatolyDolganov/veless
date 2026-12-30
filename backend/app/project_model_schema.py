"""Auto-update schema for project model (locations, construction types, etc)."""
import sqlalchemy as sa


def _create_work_locations(ops):
    """Create work_locations table."""
    ops.create_table(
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


def _create_construction_types(ops):
    """Create construction_types table."""
    ops.create_table(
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


def _create_work_type_construction_types(ops):
    """Create work_type_construction_types table."""
    ops.create_table(
        "work_type_construction_types",
        sa.Column("work_type_id", sa.Integer(), nullable=False),
        sa.Column("construction_type_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["work_type_id"], ["work_types.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["construction_type_id"], ["construction_types.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("work_type_id", "construction_type_id"),
    )


def _create_rd_work_rules(ops):
    """Create rd_work_rules table."""
    ops.create_table(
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


def _create_quantity_sources(ops):
    """Create quantity_sources table."""
    ops.create_table(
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
        sa.Column("dedupe_key", sa.String(255), nullable=True),
        sa.CheckConstraint("(work_item_id IS NOT NULL) != (material_item_id IS NOT NULL)", name="ck_quantity_sources_one_source"),
        sa.Index("ix_quantity_sources_work_item_id", "work_item_id"),
        sa.Index("ix_quantity_sources_material_item_id", "material_item_id"),
        sa.Index("ix_quantity_sources_album_id", "album_id"),
        sa.Index("ix_quantity_sources_rule_id", "rule_id"),
        sa.Index("uq_quantity_sources_dedupe_key", "dedupe_key", unique=True),
    )


def _create_construction_sources(ops):
    """Create construction_sources table."""
    ops.create_table(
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


def upgrade_project_model_schema(ops):
    """Add project model tables and columns (idempotent)."""
    conn = ops.get_bind()
    inspector = sa.inspect(conn)

    def table_exists(name):
        return name in inspector.get_table_names()

    creators = {
        "work_locations": _create_work_locations,
        "construction_types": _create_construction_types,
        "work_type_construction_types": _create_work_type_construction_types,
        "rd_work_rules": _create_rd_work_rules,
        "quantity_sources": _create_quantity_sources,
        "construction_sources": _create_construction_sources,
    }
    for table_name, creator in creators.items():
        if not table_exists(table_name):
            creator(ops)
    if table_exists("quantity_sources"):
        cols = {c["name"] for c in sa.inspect(ops.get_bind()).get_columns("quantity_sources")}
        if "dedupe_key" not in cols:
            ops.add_column("quantity_sources", sa.Column("dedupe_key", sa.String(255), nullable=True))
        idx = {i["name"] for i in sa.inspect(ops.get_bind()).get_indexes("quantity_sources")}
        if "uq_quantity_sources_dedupe_key" not in idx:
            ops.create_index("uq_quantity_sources_dedupe_key", "quantity_sources", ["dedupe_key"], unique=True)

    def add_column(table, name, column, *, ref_table=None, index_name=None):
        if table not in inspector.get_table_names():
            return
        columns = {c["name"] for c in inspector.get_columns(table)}
        if name in columns:
            return
        with ops.batch_alter_table(table) as batch:
            batch.add_column(column)
            if ref_table:
                batch.create_foreign_key(f"fk_{table}_{name}", ref_table, [name], ["id"])
        if index_name:
            ops.create_index(index_name, table, [name])

    add_column("album_constructions", "construction_type_id",
               sa.Column("construction_type_id", sa.Integer(), nullable=True),
               index_name="ix_album_constructions_construction_type_id")
    add_column("album_constructions", "family_key",
               sa.Column("family_key", sa.String(64), nullable=True),
               index_name="ix_album_constructions_family_key")
    add_column("album_constructions", "location_id",
               sa.Column("location_id", sa.Integer(), nullable=True),
               ref_table="work_locations")

    add_column("work_type_categories", "code",
               sa.Column("code", sa.String(32), nullable=True),
               index_name="ix_work_type_categories_code")
    add_column("work_type_categories", "sort_order",
               sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"))
    add_column("work_type_categories", "requires_construction",
               sa.Column("requires_construction", sa.Boolean(), nullable=False, server_default="false"))

    for table in ("album_work_items", "album_material_items"):
        add_column(table, "origin",
                   sa.Column("origin", sa.String(16), nullable=False, server_default="manual"))
        add_column(table, "manual_locked",
                   sa.Column("manual_locked", sa.Boolean(), nullable=False, server_default="false"))
        add_column(table, "location_id",
                   sa.Column("location_id", sa.Integer(), nullable=True),
                   ref_table="work_locations", index_name=f"ix_{table}_location_id")

    for table in ("work_facts", "work_plans", "shift_reports", "shift_work_items", "shift_material_items"):
        add_column(table, "location_id",
                   sa.Column("location_id", sa.Integer(), nullable=True),
                   ref_table="work_locations", index_name=f"ix_{table}_location_id")

    add_column("work_plans", "construction_id",
               sa.Column("construction_id", sa.Integer(), nullable=True),
               ref_table="album_constructions", index_name="ix_work_plans_construction_id")
