#!/usr/bin/env python3
"""One manual pass of the 48-hour document clock. The running app already does this every 10 minutes
(app/services/service_closure.py), so no cron entry is needed."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SessionLocal  # noqa: E402
from app.services.service_closure import process_document_windows, process_installation_windows  # noqa: E402

if __name__ == "__main__":
    with SessionLocal() as db:
        print("service:", process_document_windows(db))
        print("installation:", process_installation_windows(db))
