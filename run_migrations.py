"""
run_migrations.py
-----------------
Idempotent schema repair for the ResearchNest SQLite database.

`db.create_all()` never alters existing tables, so columns added to models.py
after the DB was created are missing and every query on that table fails
(e.g. "no such column: questions.has_table").  This module patches the
schema in place.  It is called automatically on app start-up, and can also be
run by hand:

    python run_migrations.py
"""

import os
import sqlite3

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       'instance', 'researchnest.db')

# (table, column, SQL type + default) — added with ALTER TABLE if missing
_ADD_COLUMNS = [
    ('questions', 'question_number', 'VARCHAR(10)'),
    ('questions', 'has_table', 'BOOLEAN DEFAULT 0'),
    ('questions', 'section', 'VARCHAR(255)'),
    ('questions', 'figure_text', 'TEXT'),
    ('questions', 'topic_confidence', 'FLOAT DEFAULT 0.0'),
    ('questions', 'unit_confidence', 'FLOAT DEFAULT 0.0'),
    ('question_documents', 'extraction_progress', 'INTEGER DEFAULT 0'),
    ('question_documents', 'extraction_message', 'VARCHAR(255)'),
    ('question_documents', 'total_pages', 'INTEGER DEFAULT 0'),
    ('question_documents', 'processed_pages', 'INTEGER DEFAULT 0'),
    ('question_documents', 'extraction_started_at', 'DATETIME'),
    # school roles & permissions
    ('users', 'role', "VARCHAR(20) NOT NULL DEFAULT 'student'"),
    ('users', 'status', "VARCHAR(20) NOT NULL DEFAULT 'active'"),
    ('users', 'admission_no', 'VARCHAR(40)'),
    ('users', 'must_change_password', 'BOOLEAN DEFAULT 0'),
    ('users', 'failed_logins', 'INTEGER DEFAULT 0'),
    ('users', 'locked_until', 'DATETIME'),
    ('users', 'last_login_at', 'DATETIME'),
    ('questions', 'visibility', "VARCHAR(20) NOT NULL DEFAULT 'exam'"),
    ('question_documents', 'library_visible', 'BOOLEAN DEFAULT 0'),
    ('generated_question_papers', 'kind', "VARCHAR(20) NOT NULL DEFAULT 'exam'"),
    ('generated_question_papers', 'question_ids', 'TEXT'),
]


def _columns(cur, table):
    cur.execute(f"PRAGMA table_info({table})")
    return {row[1]: row for row in cur.fetchall()}


def _table_exists(cur, table):
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cur.fetchone() is not None


def _make_document_id_nullable(cur):
    """SQLite can't DROP NOT NULL, so rebuild the table keeping every column."""
    cols = _columns(cur, 'questions')
    # PRAGMA row: (cid, name, type, notnull, dflt_value, pk)
    if not cols.get('document_id') or not cols['document_id'][3]:
        return False

    defs = []
    for _cid, name, ctype, notnull, default, pk in sorted(cols.values()):
        d = f'"{name}" {ctype or ""}'
        if pk:
            d += ' PRIMARY KEY'
        elif notnull and name != 'document_id':
            d += ' NOT NULL'
        if default is not None:
            d += f' DEFAULT {default}'
        defs.append(d)
    defs += [
        'FOREIGN KEY(unit_id) REFERENCES units (id)',
        'FOREIGN KEY(topic_id) REFERENCES topics (id)',
        'FOREIGN KEY(document_id) REFERENCES question_documents (id)',
    ]
    names = ', '.join(f'"{n}"' for n in [c[1] for c in sorted(cols.values())])
    cur.executescript(f"""
        PRAGMA foreign_keys = OFF;
        CREATE TABLE questions_new ({', '.join(defs)});
        INSERT INTO questions_new ({names}) SELECT {names} FROM questions;
        DROP TABLE questions;
        ALTER TABLE questions_new RENAME TO questions;
        PRAGMA foreign_keys = ON;
    """)
    return True


def migrate(db_path=DB_PATH, verbose=True):
    log = print if verbose else (lambda *a, **k: None)
    if not os.path.exists(db_path):
        log(f"Database not found at {db_path} — nothing to migrate.")
        return 0

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    changes = 0

    added = set()
    for table, column, ddl in _ADD_COLUMNS:
        if _table_exists(cur, table) and column not in _columns(cur, table):
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            log(f"Added {table}.{column}")
            added.add((table, column))
            changes += 1

    if ('users', 'role') in added:
        # existing accounts: admins stay admins, everyone else becomes a teacher
        cur.execute("UPDATE users SET role = CASE WHEN is_admin = 1 THEN 'admin' ELSE 'teacher' END")
        log(f"Assigned roles to {cur.rowcount} existing user(s)")

    if _table_exists(cur, 'questions') and _make_document_id_nullable(cur):
        log("Rebuilt questions table with nullable document_id")
        changes += 1

    if _table_exists(cur, 'question_documents'):
        cur.execute("UPDATE question_documents SET status='approved' "
                    "WHERE status IS NULL OR status='pending'")
        if cur.rowcount:
            log(f"Set {cur.rowcount} question_documents to status='approved'")
            changes += 1

    conn.commit()
    conn.close()
    log(f"Migration complete — {changes} change(s) applied.")
    return changes


if __name__ == '__main__':
    migrate()
