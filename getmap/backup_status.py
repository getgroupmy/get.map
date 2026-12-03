"""The nightly NAS backup's last result, as written by deploy/macmini/backup.sh."""
import json
from datetime import datetime, timezone

from getmap import config


def backup_status(path=None, now=None):
    """{"state": "ok" | "late" | "failed" | "never", "at", "age_hours", "file", "bytes", "message", "dir"}."""
    path = path or config.BACKUP_STATUS_FILE
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        return {"state": "never", "message": "no backup has run yet (deploy/macmini/backup.sh)"}
    except (OSError, ValueError) as e:
        return {"state": "failed", "message": f"can't read {path}: {e}"}
    now = now or datetime.now(timezone.utc)
    try:
        at = datetime.fromisoformat(str(st.get("at", "")).replace("Z", "+00:00"))
        age = round((now - at).total_seconds() / 3600, 1)
    except ValueError:
        age = None
    out = {"at": st.get("at"), "age_hours": age, "file": st.get("file") or None,
           "bytes": st.get("bytes") or 0, "message": st.get("message"), "dir": st.get("dir")}
    if st.get("result") != "ok":
        out["state"] = "failed"
    elif age is None or age > config.BACKUP_STALE_HOURS:
        out["state"] = "late"
    else:
        out["state"] = "ok"
    return out
