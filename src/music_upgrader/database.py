"""Ordered atomic migrations; unsupported versions never downgrade."""
from pathlib import Path
import sqlite3

SCHEMA_VERSION = 14


def migrate(db):
    root = Path(__file__).resolve().parents[2] / 'migrations'
    db.execute('BEGIN IMMEDIATE')
    try:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if not 0 <= version <= SCHEMA_VERSION:
            raise RuntimeError('Unsupported database schema version')
        for number in range(version + 1, SCHEMA_VERSION + 1):
            files = list(root.glob(f'{number:03}-*.sql'))
            if len(files) != 1:
                raise RuntimeError('Migration file missing or ambiguous')
            statement = ''
            for line in files[0].read_text().splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ''
            if statement.strip():
                raise RuntimeError('Incomplete migration statement')
            if db.execute('PRAGMA user_version').fetchone()[0] != number:
                raise RuntimeError('Migration version mismatch')
        if db.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('Database foreign key check failed')
        db.commit()
    except BaseException:
        db.rollback()
        raise
