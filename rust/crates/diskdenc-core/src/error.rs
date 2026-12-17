use thiserror::Error;

use crate::models::Side;

#[derive(Debug, Error)]
pub enum DiskdencError {
    #[error("{0}")]
    Sync(String),

    #[error("Pas assez de place sur {} : il faut {} Mo, il reste {} Mo.",
        if *.side == Side::Device { "l'appareil" } else { "le PC" },
        .needed / (1024 * 1024),
        .free / (1024 * 1024)
    )]
    NotEnoughSpace { side: Side, needed: u64, free: u64 },

    #[error("modifié entre-temps : rien n'a été écrasé, il sera reproposé à la prochaine analyse")]
    ChangedSinceAnalysis,

    #[error("opération interrompue")]
    Interrupted,

    #[error("{0}")]
    Validation(String),

    #[error("erreur SQLite : {0}")]
    Sqlite(#[from] rusqlite::Error),

    #[error("erreur JSON : {0}")]
    Json(#[from] serde_json::Error),

    #[error("erreur d'entrée/sortie : {0}")]
    Io(#[from] std::io::Error),
}

pub type Result<T> = std::result::Result<T, DiskdencError>;
