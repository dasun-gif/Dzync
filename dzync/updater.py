"""DZync self-updater: checks GitHub Releases, downloads the right DMG and swaps the app.

Uses the system `curl` (macOS trust store) so no extra certificate bundle is needed.
The swap happens in a tiny shell script that waits for DZync to quit, copies the new
DZync.app over the old one (keeping a backup until the copy succeeds), and relaunches.
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from typing import Callable, Optional

from . import __version__

REPO = "dasun-gif/Dzync"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
CURL = "/usr/bin/curl" if os.path.exists("/usr/bin/curl") else "curl"


def parse_version(v: str) -> tuple:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - min(3, len(nums)))


def is_newer(latest: str, current: str = __version__) -> bool:
    return parse_version(latest) > parse_version(current)


def mac_arch() -> str:
    """arm64 on Apple Silicon, even when this copy runs under Rosetta."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"],
                                 capture_output=True, text=True, timeout=3).stdout.strip()
            if out == "1":
                return "arm64"
        except Exception:
            pass
    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "x86_64"


def fetch_latest(timeout: int = 15) -> Optional[dict]:
    """Return {'version', 'notes', 'url', 'size', 'name', 'page'} or None if unavailable."""
    p = subprocess.run([CURL, "-fsSL", "--max-time", str(timeout), "-H",
                        "Accept: application/vnd.github+json", API],
                       capture_output=True, text=True)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("Couldn't reach GitHub to check for updates.")
    rel = json.loads(p.stdout)
    version = rel.get("tag_name", "").lstrip("v")
    arch = mac_arch()
    asset = next((a for a in rel.get("assets", []) if a["name"].endswith(f"-{arch}.dmg")), None)
    return {
        "version": version,
        "notes": rel.get("body", "") or "",
        "page": rel.get("html_url", RELEASES_PAGE),
        "url": asset["browser_download_url"] if asset else "",
        "size": int(asset["size"]) if asset else 0,
        "name": asset["name"] if asset else "",
    }


def download(info: dict, progress: Callable[[int, int, str], None],
             cancelled: Callable[[], bool]) -> str:
    """Download the DMG to a temp folder, reporting progress. Returns its path."""
    folder = tempfile.mkdtemp(prefix="dzync_update_")
    dest = os.path.join(folder, info["name"] or "DZync.dmg")
    proc = subprocess.Popen([CURL, "-fsSL", "--retry", "3", "-o", dest, info["url"]],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    total = max(1, info.get("size", 0))
    while proc.poll() is None:
        if cancelled():
            proc.kill()
            raise RuntimeError("Update cancelled.")
        done = os.path.getsize(dest) if os.path.exists(dest) else 0
        progress(min(done, total), total, f"Downloading DZync {info['version']}… "
                                          f"{done / 1048576:.0f} of {total / 1048576:.0f} MB")
        time.sleep(0.2)
    if proc.returncode != 0:
        err = proc.stderr.read().decode(errors="ignore").strip() if proc.stderr else ""
        raise RuntimeError(f"Download failed. {err[:200]}")
    if info.get("size") and os.path.getsize(dest) != info["size"]:
        raise RuntimeError("Download was incomplete. Please try again.")
    return dest


def installed_app_path() -> Optional[str]:
    """Path of the running DZync.app bundle, or None when running from source."""
    if not getattr(sys, "frozen", False) or sys.platform != "darwin":
        return None
    exe = os.path.realpath(sys.executable)          # …/DZync.app/Contents/MacOS/DZync
    app = os.path.dirname(os.path.dirname(os.path.dirname(exe)))
    return app if app.endswith(".app") else None


def can_self_install() -> bool:
    app = installed_app_path()
    return bool(app) and os.access(os.path.dirname(app), os.W_OK)


INSTALL_SCRIPT = r'''#!/bin/bash
# DZync updater: wait for the app to quit, swap in the new version, relaunch.
PID="$1"; DMG="$2"; DEST="$3"; LOG="$4"
exec >>"$LOG" 2>&1
echo "== $(date) updating $DEST from $DMG"
for i in $(seq 1 150); do kill -0 "$PID" 2>/dev/null || break; sleep 0.2; done
MNT="$(mktemp -d /tmp/dzync_mnt.XXXXXX)"
if ! hdiutil attach -nobrowse -noverify -noautoopen -mountpoint "$MNT" "$DMG"; then
  echo "mount failed"; open "$DMG"; exit 1
fi
NEW="$MNT/DZync.app"
if [ ! -d "$NEW" ]; then echo "no app in dmg"; hdiutil detach "$MNT" -quiet; open "$DMG"; exit 1; fi
rm -rf "$DEST.updating-old"
if mv "$DEST" "$DEST.updating-old" && ditto "$NEW" "$DEST"; then
  rm -rf "$DEST.updating-old"
  echo "installed"
else
  echo "copy failed, restoring"
  rm -rf "$DEST"; mv "$DEST.updating-old" "$DEST"
fi
hdiutil detach "$MNT" -quiet || hdiutil detach "$MNT" -force -quiet
rmdir "$MNT" 2>/dev/null
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null
rm -f "$DMG"
open "$DEST"
'''


def start_install(dmg: str) -> None:
    """Launch the swap script detached; the caller must quit the app right after."""
    app = installed_app_path()
    if not app:
        raise RuntimeError("Self-install only works in the installed DZync.app.")
    script = os.path.join(tempfile.gettempdir(), "dzync_install_update.sh")
    with open(script, "w") as f:
        f.write(INSTALL_SCRIPT)
    os.chmod(script, 0o755)
    log = os.path.expanduser("~/Library/Logs/DZync-update.log")
    os.makedirs(os.path.dirname(log), exist_ok=True)
    subprocess.Popen(["/bin/bash", script, str(os.getpid()), dmg, app, log],
                     start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_dmg(dmg: str) -> None:
    """Fallback: show the downloaded DMG so the user can drag the app themselves."""
    subprocess.run(["open", dmg])
