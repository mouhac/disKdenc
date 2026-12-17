//! Cœur métier de disKdenc (moteur de synchronisation sécurisé en Rust).

pub mod config;
pub mod device;
pub mod eject;
pub mod error;
pub mod executor;
pub mod fsutil;
pub mod matcher;
pub mod models;
pub mod planner;
pub mod scanner;
pub mod state;
pub mod sync;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
