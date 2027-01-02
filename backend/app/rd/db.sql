PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS rd_document (
    id INTEGER PRIMARY KEY, cipher_norm TEXT NOT NULL UNIQUE, cipher_raw TEXT NOT NULL,
    object_name TEXT, section TEXT, elevation TEXT, zero_abs TEXT, designer_org TEXT
);
CREATE TABLE IF NOT EXISTS rd_revision (
    id INTEGER PRIMARY KEY, document_id INTEGER REFERENCES rd_document(id) ON DELETE CASCADE,
    revision TEXT, issued_date TEXT, filename TEXT NOT NULL, file_sha256 TEXT NOT NULL,
    reparse_of INTEGER CHECK(reparse_of IS NULL OR reparse_of <> id),
    pages INTEGER, pages_done INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','parsing','review','committed','failed')),
    uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, parsed_at TEXT, committed_at TEXT, failure TEXT,
    ai_note TEXT, purpose TEXT NOT NULL DEFAULT 'import',
    analysis_json TEXT, analysis_data_hash TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_rd_revision_original_pdf ON rd_revision(file_sha256, purpose)
    WHERE reparse_of IS NULL;
CREATE INDEX IF NOT EXISTS ix_rd_revision_pdf ON rd_revision(file_sha256);
CREATE UNIQUE INDEX IF NOT EXISTS ix_rd_revision_open_draft ON rd_revision(reparse_of)
    WHERE reparse_of IS NOT NULL AND status <> 'committed';
CREATE INDEX IF NOT EXISTS ix_rd_revision_queue ON rd_revision(status, id);
CREATE INDEX IF NOT EXISTS ix_rd_revision_document ON rd_revision(document_id, id);
CREATE TABLE IF NOT EXISTS rd_reparse_job (
    revision_id INTEGER PRIMARY KEY REFERENCES rd_revision(id) ON DELETE CASCADE,
    actor_id INTEGER NOT NULL,
    requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS rd_id_floor (
    table_name TEXT PRIMARY KEY,
    last_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rd_sheet (
    id INTEGER PRIMARY KEY, revision_id INTEGER NOT NULL REFERENCES rd_revision(id) ON DELETE CASCADE,
    sheet_no INTEGER NOT NULL, page_index INTEGER NOT NULL, width_pt REAL, height_pt REAL,
    title TEXT, format_label TEXT, stamp_json TEXT NOT NULL, notes_json TEXT NOT NULL,
    accepted INTEGER NOT NULL DEFAULT 0, UNIQUE(revision_id, sheet_no)
);
CREATE TABLE IF NOT EXISTS rd_table (
    id INTEGER PRIMARY KEY, sheet_id INTEGER NOT NULL REFERENCES rd_sheet(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, title_raw TEXT NOT NULL, title_elevation TEXT, bbox TEXT, ord INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rd_item (
    id INTEGER PRIMARY KEY, table_id INTEGER NOT NULL REFERENCES rd_table(id) ON DELETE CASCADE,
    row_no INTEGER NOT NULL, grp TEXT NOT NULL, pos TEXT NOT NULL, diameter_mm INTEGER, length_mm INTEGER,
    element_mark TEXT, name TEXT NOT NULL, note TEXT, payload_json TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'rule', verified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_item_pos ON rd_item(pos, diameter_mm);
CREATE UNIQUE INDEX IF NOT EXISTS ux_item_natural
    ON rd_item(table_id, grp, pos, COALESCE(diameter_mm,-1), COALESCE(length_mm,-1), row_no);
CREATE TABLE IF NOT EXISTS rd_vrs (
    id INTEGER PRIMARY KEY, sheet_id INTEGER NOT NULL REFERENCES rd_sheet(id) ON DELETE CASCADE,
    table_id INTEGER NOT NULL REFERENCES rd_table(id) ON DELETE CASCADE,
    scope TEXT NOT NULL, element_mark TEXT NOT NULL, diameter_mm INTEGER, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rd_detail (
    id INTEGER PRIMARY KEY, sheet_id INTEGER NOT NULL REFERENCES rd_sheet(id) ON DELETE CASCADE,
    table_id INTEGER NOT NULL REFERENCES rd_table(id) ON DELETE CASCADE,
    pos TEXT NOT NULL, variant_idx INTEGER NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rd_sketch_image (
    id INTEGER PRIMARY KEY,
    sheet_id INTEGER NOT NULL REFERENCES rd_sheet(id) ON DELETE CASCADE,
    bbox TEXT NOT NULL, webp BLOB NOT NULL,
    UNIQUE(sheet_id, bbox)
);
CREATE TABLE IF NOT EXISTS rd_detail_image (
    detail_id INTEGER PRIMARY KEY REFERENCES rd_detail(id) ON DELETE CASCADE,
    image_id INTEGER NOT NULL REFERENCES rd_sketch_image(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS rd_placement (
    id INTEGER PRIMARY KEY, sheet_id INTEGER NOT NULL REFERENCES rd_sheet(id) ON DELETE CASCADE,
    pos TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rd_issue (
    id INTEGER PRIMARY KEY, revision_id INTEGER NOT NULL REFERENCES rd_revision(id) ON DELETE CASCADE,
    sheet_no INTEGER, pos TEXT, code TEXT NOT NULL, severity TEXT NOT NULL,
    message TEXT NOT NULL, payload_json TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0,
    generated INTEGER NOT NULL DEFAULT 0, resolution_note TEXT
);
CREATE INDEX IF NOT EXISTS ix_rd_open_issue ON rd_issue(revision_id, resolved, severity);
CREATE TABLE IF NOT EXISTS rd_link (
    id INTEGER PRIMARY KEY, revision_id INTEGER NOT NULL REFERENCES rd_revision(id) ON DELETE CASCADE,
    target_cipher_norm TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'reference',
    UNIQUE(revision_id, target_cipher_norm, kind)
);
CREATE TABLE IF NOT EXISTS rd_audit (
    id INTEGER PRIMARY KEY, revision_id INTEGER NOT NULL REFERENCES rd_revision(id),
    actor_id INTEGER NOT NULL, action TEXT NOT NULL, entity_id INTEGER NOT NULL,
    before_json TEXT, after_json TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS rd_deleted_revision (
    revision_id INTEGER PRIMARY KEY,
    filename TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    cipher_norm TEXT,
    revision TEXT,
    deleted_by INTEGER NOT NULL,
    deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    audit_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rd_published_revision (
    revision_id INTEGER PRIMARY KEY REFERENCES rd_revision(id),
    actor_id INTEGER NOT NULL, committed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS rd_archived_revision (
    revision_id INTEGER PRIMARY KEY REFERENCES rd_revision(id) ON DELETE CASCADE,
    actor_id INTEGER NOT NULL,
    archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE VIRTUAL TABLE IF NOT EXISTS rd_fts USING fts5(name, note, content='rd_item', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS rd_item_ai AFTER INSERT ON rd_item BEGIN
    INSERT INTO rd_fts(rowid, name, note) VALUES (new.id, new.name, new.note);
END;
CREATE TRIGGER IF NOT EXISTS rd_item_ad AFTER DELETE ON rd_item BEGIN
    INSERT INTO rd_fts(rd_fts, rowid, name, note) VALUES ('delete', old.id, old.name, old.note);
END;
CREATE TRIGGER IF NOT EXISTS rd_item_au AFTER UPDATE OF name, note ON rd_item BEGIN
    INSERT INTO rd_fts(rd_fts, rowid, name, note) VALUES ('delete', old.id, old.name, old.note);
    INSERT INTO rd_fts(rowid, name, note) VALUES (new.id, new.name, new.note);
END;
CREATE TABLE IF NOT EXISTS rd_upload (
    token TEXT PRIMARY KEY, actor_id INTEGER NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL,
    received INTEGER NOT NULL DEFAULT 0, revision_id INTEGER REFERENCES rd_revision(id),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS rd_comparison (
    revision_id INTEGER PRIMARY KEY REFERENCES rd_revision(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK(status IN ('queued','parsing','ready','failed')),
    report_json TEXT,
    failure TEXT
);

CREATE TABLE IF NOT EXISTS rd_ai_bridge_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 0,
    url TEXT NOT NULL DEFAULT '',
    token TEXT NOT NULL DEFAULT '',
    timeout_seconds INTEGER NOT NULL DEFAULT 1500,
    proposal_timeout_seconds INTEGER NOT NULL DEFAULT 900
);

CREATE TABLE IF NOT EXISTS rd_ai_ssh_settings (
    id INTEGER PRIMARY KEY CHECK(id=1),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    address TEXT,
    port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
    username TEXT NOT NULL,
    host_key TEXT NOT NULL,
    timeout_seconds INTEGER NOT NULL CHECK(timeout_seconds BETWEEN 10 AND 600)
);
