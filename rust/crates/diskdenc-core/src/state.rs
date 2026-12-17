//! Mémoire SQLite (etat.db) : 100 % compatible avec le schéma existant, en mode WAL + diff incrémental.

use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::time::Duration;

use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};

use crate::error::Result;
use crate::executor::ExecutionReport;
use crate::models::{BaseRecord, FileEntry};

const SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS base (
    pair_id   TEXT NOT NULL,
    key       TEXT NOT NULL,
    pc_path   TEXT NOT NULL,
    pc_size   INTEGER NOT NULL,
    pc_mtime  INTEGER NOT NULL,
    dev_path  TEXT NOT NULL,
    dev_size  INTEGER NOT NULL,
    dev_mtime INTEGER NOT NULL,
    PRIMARY KEY (pair_id, key)
);
CREATE TABLE IF NOT EXISTS history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id      TEXT NOT NULL,
    device_id    TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT NOT NULL,
    to_device    INTEGER NOT NULL,
    to_pc        INTEGER NOT NULL,
    moved        INTEGER NOT NULL,
    trashed      INTEGER NOT NULL,
    bytes_copied INTEGER NOT NULL,
    errors       INTEGER NOT NULL,
    status       TEXT NOT NULL
);
"#;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HistoryEntry {
    pub id: i64,
    pub pair_id: String,
    pub device_id: String,
    pub started_at: String,
    pub finished_at: String,
    pub to_device: i64,
    pub to_pc: i64,
    pub moved: i64,
    pub trashed: i64,
    pub bytes_copied: i64,
    pub errors: i64,
    pub status: String,
}

pub struct StateStore {
    conn: Connection,
}

impl StateStore {
    pub fn open(path: &Path) -> Result<Self> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let conn = Connection::open(path)?;
        conn.busy_timeout(Duration::from_secs(30))?;
        let _ = conn.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;");
        conn.execute_batch(SCHEMA)?;
        Ok(Self { conn })
    }

    pub fn load_base(&self, pair_id: &str) -> Result<HashMap<String, BaseRecord>> {
        let mut stmt = self.conn.prepare(
            "SELECT key, pc_path, pc_size, pc_mtime, dev_path, dev_size, dev_mtime \
             FROM base WHERE pair_id = ?1",
        )?;
        let rows = stmt.query_map(params![pair_id], |row| {
            Ok((
                row.get::<_, String>(0)?,
                BaseRecord {
                    pc: FileEntry::new(
                        row.get::<_, String>(1)?,
                        row.get::<_, i64>(2)?.max(0) as u64,
                        row.get::<_, i64>(3)?,
                    ),
                    dev: FileEntry::new(
                        row.get::<_, String>(4)?,
                        row.get::<_, i64>(5)?.max(0) as u64,
                        row.get::<_, i64>(6)?,
                    ),
                },
            ))
        })?;
        let mut map = HashMap::new();
        for r in rows {
            let (k, v) = r?;
            map.insert(k, v);
        }
        Ok(map)
    }

    pub fn save_base(&mut self, pair_id: &str, base: &HashMap<String, BaseRecord>) -> Result<()> {
        let current = self.load_base(pair_id)?;
        let removed: Vec<&String> = current.keys().filter(|k| !base.contains_key(*k)).collect();
        let upserted: Vec<(&String, &BaseRecord)> = base
            .iter()
            .filter(|(k, v)| current.get(*k) != Some(*v))
            .collect();
        if removed.is_empty() && upserted.is_empty() {
            return Ok(());
        }
        let tx = self.conn.transaction()?;
        {
            if !removed.is_empty() {
                let mut del =
                    tx.prepare("DELETE FROM base WHERE pair_id = ?1 AND key = ?2")?;
                for key in removed {
                    del.execute(params![pair_id, key])?;
                }
            }
            if !upserted.is_empty() {
                let mut ins = tx.prepare(
                    "INSERT OR REPLACE INTO base VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
                )?;
                for (key, r) in upserted {
                    ins.execute(params![
                        pair_id,
                        key,
                        &r.pc.path,
                        r.pc.size as i64,
                        r.pc.mtime_ns,
                        &r.dev.path,
                        r.dev.size as i64,
                        r.dev.mtime_ns,
                    ])?;
                }
            }
        }
        tx.commit()?;
        Ok(())
    }

    pub fn forget_pair(&self, pair_id: &str) -> Result<()> {
        self.conn
            .execute("DELETE FROM base WHERE pair_id = ?1", params![pair_id])?;
        Ok(())
    }

    pub fn add_history(
        &self,
        pair_id: &str,
        device_id: &str,
        started_at: &str,
        finished_at: &str,
        report: &ExecutionReport,
    ) -> Result<()> {
        self.conn.execute(
            "INSERT INTO history (pair_id, device_id, started_at, finished_at, to_device, \
             to_pc, moved, trashed, bytes_copied, errors, status) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)",
            params![
                pair_id,
                device_id,
                started_at,
                finished_at,
                report.copied_to_device as i64,
                report.copied_to_pc as i64,
                report.moved as i64,
                report.trashed as i64,
                report.bytes_copied as i64,
                report.errors.len() as i64,
                report.status(),
            ],
        )?;
        Ok(())
    }

    pub fn last_sync(&self, device_id: &str) -> Result<Option<String>> {
        let mut stmt = self.conn.prepare(
            "SELECT finished_at FROM history WHERE device_id = ?1 ORDER BY id DESC LIMIT 1",
        )?;
        let mut rows = stmt.query(params![device_id])?;
        if let Some(row) = rows.next()? {
            Ok(Some(row.get(0)?))
        } else {
            Ok(None)
        }
    }

    pub fn history(&self, limit: usize) -> Result<Vec<HistoryEntry>> {
        let mut stmt = self.conn.prepare(
            "SELECT id, pair_id, device_id, started_at, finished_at, to_device, to_pc, \
             moved, trashed, bytes_copied, errors, status \
             FROM history ORDER BY id DESC LIMIT ?1",
        )?;
        let rows = stmt.query_map(params![limit as i64], |row| {
            Ok(HistoryEntry {
                id: row.get(0)?,
                pair_id: row.get(1)?,
                device_id: row.get(2)?,
                started_at: row.get(3)?,
                finished_at: row.get(4)?,
                to_device: row.get(5)?,
                to_pc: row.get(6)?,
                moved: row.get(7)?,
                trashed: row.get(8)?,
                bytes_copied: row.get(9)?,
                errors: row.get(10)?,
                status: row.get(11)?,
            })
        })?;
        let mut out = Vec::new();
        for r in rows {
            out.push(r?);
        }
        Ok(out)
    }
}
