"""Pont vers le backend natif Rust (`_diskdenc_rust`), avec repli transparent sur Python si absent."""
from __future__ import annotations

try:
    from . import _diskdenc_rust as RUST  # type: ignore[attr-defined]
    RUST_AVAILABLE = True
except ImportError:
    RUST = None
    RUST_AVAILABLE = False


def backend_info() -> str:
    if RUST_AVAILABLE:
        return RUST.backend_info()
    return "Python (moteur de repli)"
