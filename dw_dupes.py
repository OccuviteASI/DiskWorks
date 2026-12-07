"""Duplicate file finder (0.9.1, Space tab): files with identical contents under a folder or drive.

Three passes, each only over what the one before left: same size -> same first 64 KiB -> same
whole-file hash (BLAKE2b). Hard links to one file are one file, not duplicates. Runs in the window
process with the user's rights; folders it may not read are skipped. Deleting goes to the Recycle
Bin / Trash through dw_space.trash, and at least one copy of every group is always kept.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time

import dw_space

HEAD = 64 * 1024
SKIP_DIRS = {"$recycle.bin", "system volume information", ".git", "node_modules", ".trash", ".trashes"}


class Dupes:
    def __init__(self, app):
        self.app = app
        self.state: dict = {"running": False, "done": False}
        self.groups: list[dict] = []
        self.root: str | None = None
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def handle_get(self, h, path: str, q: dict) -> bool:
        if path == "/api/dupes":
            n = int(q.get("n", ["200"])[0])
            h._json({"state": self.state, "root": self.root, "groups": self.groups[:n], "total": len(self.groups),
                     "network": bool(self.root and dw_space.is_network(self.root))})
            return True
        return False

    def handle_post(self, h, path: str, body: dict) -> bool:
        if path == "/api/dupes/scan":
            h._json(self.scan(str(body.get("root") or ""), int(body.get("minSize") or 1024 * 1024)))
            return True
        if path == "/api/dupes/stop":
            self.stop.set()
            h._json({"ok": True})
            return True
        if path == "/api/dupes/delete":
            h._json(self.delete([str(p) for p in body.get("paths") or []], bool(body.get("permanent"))))
            return True
        return False

    def scan(self, root: str, min_size: int) -> dict:
        if self.thread and self.thread.is_alive():
            raise RuntimeError("A duplicate search is already running; stop it first.")
        if not root or not os.path.isdir(root):
            raise RuntimeError("Pick a drive or folder to search.")
        self.root = os.path.abspath(root)
        self.groups = []
        self.stop.clear()
        self.state = {"running": True, "done": False, "phase": "Listing files", "files": 0, "candidates": 0, "hashed": 0, "toHash": 0,
                      "bytes": 0, "error": None, "started": time.time(), "minSize": min_size}
        self.thread = threading.Thread(target=self._run, args=(self.root, max(1, min_size)), daemon=True, name="dupes")
        self.thread.start()
        return {"ok": True}

    def _run(self, root: str, min_size: int) -> None:
        st = self.state
        try:
            self.groups = find(root, min_size, st, self.stop)
            st.update({"phase": "Stopped" if self.stop.is_set() else "Done", "done": True,
                       "wasted": sum(g["size"] * (len(g["files"]) - 1) for g in self.groups)})
            self.app.info(f"Duplicate search in {root}: {len(self.groups)} groups, {st['wasted']:,} bytes could be freed")
        except Exception as e:
            st.update({"error": str(e), "done": True})
        finally:
            st["running"] = False

    def delete(self, paths: list[str], permanent: bool = False) -> dict:
        """Move the chosen copies to the Recycle Bin / Trash (on a network share, which has none: delete
        them for good, and only when asked to). Refuses to take every copy of a group."""
        network = bool(self.root and dw_space.is_network(self.root))
        if network and not permanent:
            raise RuntimeError("A network share has no Recycle Bin / Trash; the copies would be deleted for good. Confirm that first.")
        chosen = {os.path.normcase(os.path.abspath(p)) for p in paths}
        known = {os.path.normcase(f["path"]): g for g in self.groups for f in g["files"]}
        if not chosen or not chosen <= set(known):
            raise RuntimeError("Choose files from the list of duplicates.")
        for g in self.groups:
            if all(os.path.normcase(f["path"]) in chosen for f in g["files"]):
                raise RuntimeError(f"Keep at least one copy of {os.path.basename(g['files'][0]['path'])}.")
        freed, errors, done = 0, [], []
        for g in self.groups:
            for f in list(g["files"]):
                if os.path.normcase(f["path"]) not in chosen:
                    continue
                try:
                    st = os.stat(f["path"])
                    if st.st_size != g["size"] or st.st_mtime != f["mtime"]:
                        raise RuntimeError("it changed since the search")
                    if network:
                        os.remove(f["path"])
                    else:
                        dw_space.trash(f["path"])
                    freed += g["size"]
                    done.append(f["path"])
                    g["files"].remove(f)
                except Exception as e:
                    errors.append(f"{f['path']}: {e}")
        self.groups = [g for g in self.groups if len(g["files"]) > 1]
        self.app.info(f"Duplicates: {'deleted' if network else 'moved'} {len(done)} file(s) ({freed:,} bytes) {'for good (network share)' if network else 'to the Recycle Bin / Trash'}" + (f"; {len(errors)} failed" if errors else ""))
        return {"ok": not errors, "deleted": done, "freed": freed, "errors": errors}


def _hash(path: str, limit: int | None, stop) -> bytes | None:
    h = hashlib.blake2b(digest_size=20)
    try:
        with open(path, "rb") as f:
            if limit:
                h.update(f.read(limit))
            else:
                while True:
                    if stop.is_set():
                        return None
                    b = f.read(4 * 2**20)
                    if not b:
                        break
                    h.update(b)
    except OSError:
        return None
    return h.digest()


def find(root: str, min_size: int, st: dict, stop) -> list[dict]:
    by_size: dict[int, list] = {}
    seen_inodes = set()
    stack = [root]
    while stack and not stop.is_set():
        d = stack.pop()
        try:
            it = list(os.scandir(d))
        except OSError:
            continue
        for e in it:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name.lower() not in SKIP_DIRS:
                        stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    s = e.stat(follow_symlinks=False)
                    st["files"] += 1
                    if s.st_size < min_size:
                        continue
                    by_size.setdefault(s.st_size, []).append((e.path, s.st_mtime))
            except OSError:
                continue
    cands = {}
    for size, files in by_size.items():
        if len(files) < 2:
            continue
        # hard links: several names of one file are not duplicates. A folder listing does not say so on
        # Windows (no file id / link count there), so the candidates are looked at one by one.
        uniq = []
        for p, m in files:
            try:
                s = os.stat(p)
            except OSError:
                continue
            if s.st_ino and s.st_nlink > 1:
                key = (s.st_dev, s.st_ino)
                if key in seen_inodes:
                    continue
                seen_inodes.add(key)
            uniq.append((p, m))
        if len(uniq) > 1:
            cands[size] = uniq
    st.update({"phase": "Comparing", "candidates": sum(len(v) for v in cands.values())})
    # same first 64 KiB
    stage2: list[tuple[int, list]] = []
    for size, files in cands.items():
        if stop.is_set():
            break
        heads: dict[bytes, list] = {}
        for p, m in files:
            hd = _hash(p, HEAD, stop)
            if hd is not None:
                heads.setdefault(hd, []).append((p, m))
        stage2 += [(size, v) for v in heads.values() if len(v) > 1]
    st.update({"phase": "Reading the likely duplicates", "toHash": sum(sz * len(v) for sz, v in stage2)})
    groups = []
    for size, files in sorted(stage2, key=lambda x: -x[0] * (len(x[1]) - 1)):
        if stop.is_set():
            break
        full: dict[bytes, list] = {}
        for p, m in files:
            hd = _hash(p, None, stop) if size > HEAD else b"same"
            st["hashed"] += size
            if hd is not None:
                full.setdefault(hd, []).append((p, m))
        for v in full.values():
            if len(v) > 1:
                v.sort(key=lambda x: (x[1], len(x[0])))       # oldest first: the likely original
                groups.append({"size": size, "files": [{"path": p, "mtime": m} for p, m in v]})
    groups.sort(key=lambda g: -g["size"] * (len(g["files"]) - 1))
    return groups
