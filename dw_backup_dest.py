"""Backup destinations: one small interface over a folder (any local folder, another drive, a
mapped drive, a \\\\server\\share path on Windows, a OneDrive / Dropbox / Google Drive sync
folder), an SMB share (smbprotocol), an SFTP server (paramiko) and S3-compatible storage
(AWS S3, Backblaze B2, Wasabi, Cloudflare R2, MinIO; signed with AWS Signature V4 here, no SDK).

Every destination stores plain files under a root, addressed by '/'-separated relative paths:
    put(rel, data)  write atomically where the protocol allows (temporary name, then rename)
    get(rel)        bytes, FileNotFoundError when missing
    exists(rel), delete(rel), walk(prefix) -> [rel, ...] (files only, recursive)
    space()         (free, total) or None, describe(), close()
They are used from several upload threads at once.

Saved passwords / keys go through protect() / unprotect(): Windows DPAPI (tied to the user's
account), elsewhere the job file is only readable by the user (0600).
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import hmac
import json
import os
import posixpath
import secrets
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

IS_WIN = os.name == "nt"
KINDS = ("folder", "smb", "sftp", "s3")


# -- saved secrets ---------------------------------------------------------------------------
def protect(text: str) -> str:
    if not text:
        return ""
    raw = text.encode("utf-8")
    if IS_WIN:
        try:
            return "dpapi:" + base64.b64encode(_dpapi(raw, True)).decode("ascii")
        except OSError:
            pass
    return "b64:" + base64.b64encode(raw).decode("ascii")


def unprotect(blob: str) -> str:
    if not blob:
        return ""
    kind, _, data = blob.partition(":")
    raw = base64.b64decode(data)
    if kind == "dpapi":
        return _dpapi(raw, False).decode("utf-8")
    if kind == "b64":
        return raw.decode("utf-8")
    raise ValueError("unknown secret format")


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = BLOB()
    crypt32 = ctypes.windll.crypt32
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out))   # CRYPTPROTECT_UI_FORBIDDEN
    if not ok:
        raise OSError("Windows could not " + ("protect" if encrypt else "read") + " the saved password.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


# -- factory ---------------------------------------------------------------------------------
def open_dest(cfg: dict, secret: str = "", state_dir: str | None = None) -> "Dest":
    kind = cfg.get("kind") or "folder"
    if kind == "folder":
        return FolderDest(cfg)
    if kind == "smb":
        return SmbDest(cfg, secret)
    if kind == "sftp":
        return SftpDest(cfg, secret, state_dir)
    if kind == "s3":
        return S3Dest(cfg, secret)
    raise ValueError(f"Unknown destination type {kind!r}.")


def describe(cfg: dict) -> str:
    kind = cfg.get("kind") or "folder"
    if kind == "folder":
        return cfg.get("path") or "(no folder)"
    if kind == "smb":
        return "\\\\" + (cfg.get("server") or "?") + "\\" + (cfg.get("share") or "?") + (("\\" + cfg["path"].strip("/\\").replace("/", "\\")) if cfg.get("path", "").strip("/\\") else "")
    if kind == "sftp":
        return f"sftp://{cfg.get('user') + '@' if cfg.get('user') else ''}{cfg.get('host') or '?'}{':' + str(cfg['port']) if cfg.get('port') and int(cfg['port']) != 22 else ''}/{(cfg.get('path') or '').lstrip('/')}"
    if kind == "s3":
        host = urllib.parse.urlparse(_endpoint(cfg)).hostname or "?"
        return f"s3://{cfg.get('bucket') or '?'}/{(cfg.get('prefix') or '').strip('/')} ({host})"
    return kind


def _clean_rel(rel: str) -> str:
    rel = rel.replace("\\", "/").strip("/")
    if not rel or any(p in ("..", ".") for p in rel.split("/")):
        raise ValueError(f"bad path {rel!r}")
    return rel


class Dest:
    kind = "?"
    remote = True

    def put(self, rel: str, data: bytes) -> None: raise NotImplementedError
    def get(self, rel: str) -> bytes: raise NotImplementedError
    def exists(self, rel: str) -> bool: raise NotImplementedError
    def delete(self, rel: str) -> None: raise NotImplementedError
    def walk(self, prefix: str) -> list[str]: raise NotImplementedError
    def listdirs(self, rel: str = "") -> list[str]: return []     # sub-folder names (Open a backup)
    def usage(self, prefix: str) -> int: raise NotImplementedError   # bytes stored under prefix
    def all_files(self) -> list[str]: raise NotImplementedError     # every file under the root
    def remove_root(self) -> None: pass                             # the (now empty) folders, best effort
    def space(self): return None
    def close(self) -> None: pass

    def check(self) -> dict:
        """Connect, write, read back and remove a small file (Test connection)."""
        name = f"diskworks-test-{secrets.token_hex(4)}.tmp"
        self.put(name, b"DiskWorks test")
        try:
            if self.get(name) != b"DiskWorks test":
                raise RuntimeError("The destination returned different data than was written.")
        finally:
            try:
                self.delete(name)
            except OSError:
                pass
        return {"ok": True, "space": self.space()}


# -- a folder -----------------------------------------------------------------------------------
class FolderDest(Dest):
    kind = "folder"
    remote = False

    def __init__(self, cfg: dict):
        self.root = os.path.abspath(os.path.expanduser(str(cfg.get("path") or "")))
        if not cfg.get("path"):
            raise RuntimeError("Choose a destination folder.")

    def _p(self, rel: str) -> str:
        return os.path.join(self.root, *_clean_rel(rel).split("/"))

    def available(self) -> bool:
        return os.path.isdir(self.root) or os.path.isdir(os.path.dirname(self.root))

    def put(self, rel, data):
        p = self._p(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + f".{secrets.token_hex(3)}.part"
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(8):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                # Windows: an antivirus scanner or a reader has the target open for a moment
                if rel.startswith("objects/") and os.path.isfile(p):
                    os.remove(tmp)          # same name = same contents: the chunk is already there
                    return
                if attempt == 7:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    raise
                import time
                time.sleep(0.25 * (attempt + 1))

    def get(self, rel):
        with open(self._p(rel), "rb") as f:
            return f.read()

    def exists(self, rel):
        return os.path.isfile(self._p(rel))

    def delete(self, rel):
        try:
            os.remove(self._p(rel))
        except FileNotFoundError:
            pass

    def walk(self, prefix):
        base = self._p(prefix)
        out = []
        for dp, _dn, fn in os.walk(base):
            for n in fn:
                if n.endswith(".part"):
                    continue
                full = os.path.join(dp, n)
                out.append(os.path.relpath(full, self.root).replace(os.sep, "/"))
        return out

    def listdirs(self, rel=""):
        base = self._p(rel) if rel else self.root
        try:
            return sorted(e.name for e in os.scandir(base) if e.is_dir())
        except OSError:
            return []

    def all_files(self):
        out = []
        for dp, _dn, fn in os.walk(self.root):
            for n in fn:
                out.append(os.path.relpath(os.path.join(dp, n), self.root).replace(os.sep, "/"))
        return out

    def remove_root(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def usage(self, prefix):
        total = 0
        for dp, _dn, fn in os.walk(self._p(prefix)):
            for n in fn:
                try:
                    total += os.path.getsize(os.path.join(dp, n))
                except OSError:
                    pass
        return total

    def space(self):
        import shutil
        p = self.root
        while p and not os.path.exists(p):
            np = os.path.dirname(p)
            if np == p:
                return None
            p = np
        try:
            u = shutil.disk_usage(p)
            return {"free": u.free, "total": u.total}
        except OSError:
            return None


# -- SMB ----------------------------------------------------------------------------------------
class SmbDest(Dest):
    kind = "smb"

    def __init__(self, cfg: dict, secret: str):
        try:
            import smbclient
        except ImportError:
            raise RuntimeError("This build has no SMB support (smbprotocol is missing).")
        self.smb = smbclient
        self.io = threading.Lock()     # smbprotocol runs out of credits with several large transfers at once
        self.server = str(cfg.get("server") or "").strip().strip("\\/")
        self.share = str(cfg.get("share") or "").strip().strip("\\/")
        if not self.server or not self.share:
            raise RuntimeError("Enter the server and the share name.")
        self.base = "\\\\" + self.server + "\\" + self.share
        sub = str(cfg.get("path") or "").strip("/\\").replace("/", "\\")
        if sub:
            self.base += "\\" + sub
        user = str(cfg.get("user") or "")
        if cfg.get("domain") and "\\" not in user and "@" not in user:
            user = f"{cfg['domain']}\\{user}"
        try:
            smbclient.register_session(self.server, username=user or None, password=secret or None,
                                       port=int(cfg.get("port") or 445), connection_timeout=30)
        except Exception as e:
            raise RuntimeError(f"Could not connect to {self.server}: {_smb_msg(e)}") from e
        try:
            smbclient.makedirs(self.base, exist_ok=True)
        except Exception as e:
            raise RuntimeError(f"Could not open {self.base}: {_smb_msg(e)}") from e

    def _p(self, rel):
        return self.base + "\\" + _clean_rel(rel).replace("/", "\\")

    def put(self, rel, data):
        p = self._p(rel)
        d = p.rsplit("\\", 1)[0]
        try:
            self.smb.makedirs(d, exist_ok=True)
        except Exception:
            pass
        tmp = p + f".{secrets.token_hex(3)}.part"
        with self.io:
            with self.smb.open_file(tmp, mode="wb") as f:
                f.write(data)
            self.smb.replace(tmp, p)

    def get(self, rel):
        try:
            with self.io, self.smb.open_file(self._p(rel), mode="rb") as f:
                return f.read()
        except Exception as e:
            if _smb_missing(e):
                raise FileNotFoundError(rel) from e
            raise

    def exists(self, rel):
        try:
            self.smb.stat(self._p(rel))
            return True
        except Exception as e:
            if _smb_missing(e):
                return False
            raise

    def delete(self, rel):
        try:
            self.smb.remove(self._p(rel))
        except Exception as e:
            if not _smb_missing(e):
                raise

    def walk(self, prefix):
        base = self._p(prefix)
        out = []
        try:
            for dp, _dn, fn in self.smb.walk(base):
                for n in fn:
                    if n.endswith(".part"):
                        continue
                    full = dp + "\\" + n
                    out.append(full[len(self.base) + 1:].replace("\\", "/"))
        except Exception as e:
            if not _smb_missing(e):
                raise
        return out

    def listdirs(self, rel=""):
        base = self._p(rel) if rel else self.base
        try:
            return sorted(e.name for e in self.smb.scandir(base) if e.is_dir())
        except Exception:
            return []

    def all_files(self):
        out = []
        for dp, _dn, fn in self.smb.walk(self.base):
            for n in fn:
                out.append((dp + "\\" + n)[len(self.base) + 1:].replace("\\", "/"))
        return out

    def remove_root(self):
        try:
            dirs = [dp for dp, _dn, _fn in self.smb.walk(self.base, topdown=False)]
            for d in dirs:
                try:
                    self.smb.rmdir(d)
                except Exception:
                    pass
        except Exception:
            pass

    def usage(self, prefix):
        total, stack = 0, [self._p(prefix)]
        while stack:
            d = stack.pop()
            try:
                for e in self.smb.scandir(d):
                    if e.is_dir():
                        stack.append(d + "\\" + e.name)
                    else:
                        total += e.stat().st_size
            except Exception as ex:
                if not _smb_missing(ex):
                    raise
        return total

    def space(self):
        try:
            st = self.smb.stat_volume(self.base)
            return {"free": st.caller_available_size, "total": st.total_size}
        except Exception:
            return None


def _smb_missing(e: Exception) -> bool:
    if isinstance(e, FileNotFoundError):
        return True
    s = str(e)
    return "STATUS_OBJECT_NAME_NOT_FOUND" in s or "STATUS_OBJECT_PATH_NOT_FOUND" in s or "No such file" in s


def _smb_msg(e: Exception) -> str:
    s = str(e)
    if "STATUS_LOGON_FAILURE" in s:
        return "the user name or password is wrong."
    if "STATUS_BAD_NETWORK_NAME" in s:
        return "there is no share with that name."
    if "STATUS_ACCESS_DENIED" in s:
        return "access denied."
    return s


# -- SFTP ---------------------------------------------------------------------------------------
class SftpDest(Dest):
    """SFTP with trust-on-first-use host keys: the first connection records the server's key
    (Test connection shows its fingerprint); a different key later is refused."""
    kind = "sftp"

    def __init__(self, cfg: dict, secret: str, state_dir: str | None):
        try:
            import paramiko
        except ImportError:
            raise RuntimeError("This build has no SFTP support (paramiko is missing).")
        self.pm = paramiko
        self.host = str(cfg.get("host") or "").strip()
        if not self.host:
            raise RuntimeError("Enter the server name.")
        self.port = int(cfg.get("port") or 22)
        self.user = str(cfg.get("user") or "")
        raw = str(cfg.get("path") or "").strip()
        self.root = (raw.rstrip("/") or "/") if raw.startswith("/") else raw.strip("/")    # "" = the login folder
        self.known_file = os.path.join(state_dir, "backup-hostkeys.json") if state_dir else None
        self.local = threading.local()
        self.lock = threading.Lock()
        sock = None
        try:
            import socket
            sock = socket.create_connection((self.host, self.port), timeout=30)
            t = paramiko.Transport(sock)
            t.start_client(timeout=30)
        except Exception as e:
            if sock:
                sock.close()
            raise RuntimeError(f"Could not connect to {self.host}:{self.port}: {e}") from e
        self.transport = t
        key = t.get_remote_server_key()
        self.fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
        self._check_host_key(key.get_name())
        try:
            if cfg.get("keyFile"):
                pkey = _load_key(paramiko, os.path.expanduser(str(cfg["keyFile"])), secret or None)
                t.auth_publickey(self.user, pkey)
            else:
                t.auth_password(self.user, secret)
        except paramiko.AuthenticationException as e:
            t.close()
            raise RuntimeError("The server refused the user name / password (or key).") from e
        except Exception as e:
            t.close()
            raise RuntimeError(f"Could not sign in: {e}") from e
        self._mkdirs(self.root or ".")

    def _check_host_key(self, kind: str) -> None:
        if not self.known_file:
            return
        try:
            with open(self.known_file, encoding="utf-8") as f:
                known = json.load(f)
        except (OSError, ValueError):
            known = {}
        name = f"[{self.host}]:{self.port}"
        rec = known.get(name)
        if rec and rec.get("fingerprint") != self.fingerprint:
            self.transport.close()
            raise RuntimeError(f"The server's identity changed (now {self.fingerprint}, recorded {rec.get('fingerprint')}). "
                               "If the server was reinstalled, use Forget server key in the destination settings; otherwise "
                               "someone may be intercepting the connection.")
        if not rec:
            known[name] = {"fingerprint": self.fingerprint, "type": kind, "added": _dt.datetime.now().isoformat(timespec="seconds")}
            try:
                with open(self.known_file, "w", encoding="utf-8") as f:
                    json.dump(known, f, indent=1)
            except OSError:
                pass

    def sftp(self):
        c = getattr(self.local, "c", None)
        if c is None:
            c = self.pm.SFTPClient.from_transport(self.transport)
            c.get_channel().settimeout(120)
            self.local.c = c
        return c

    def _p(self, rel):
        r = _clean_rel(rel)
        return posixpath.join(self.root, r) if self.root else r

    def _mkdirs(self, d: str) -> None:
        s = self.sftp()
        parts = [p for p in d.split("/") if p not in ("", ".")]
        cur = "/" if d.startswith("/") else ""
        for p in parts:
            cur = posixpath.join(cur, p) if cur else p
            try:
                s.stat(cur)
            except FileNotFoundError:
                try:
                    s.mkdir(cur)
                except OSError:
                    s.stat(cur)

    def put(self, rel, data):
        p = self._p(rel)
        s = self.sftp()
        tmp = p + f".{secrets.token_hex(3)}.part"
        try:
            f = s.open(tmp, "wb")
        except FileNotFoundError:
            self._mkdirs(posixpath.dirname(p))
            f = s.open(tmp, "wb")
        with f:
            f.set_pipelined(True)
            f.write(data)
        try:
            s.posix_rename(tmp, p)
        except OSError:
            try:
                s.remove(p)
            except OSError:
                pass
            s.rename(tmp, p)

    def get(self, rel):
        with self.sftp().open(self._p(rel), "rb") as f:
            f.prefetch()
            return f.read()

    def exists(self, rel):
        try:
            self.sftp().stat(self._p(rel))
            return True
        except FileNotFoundError:
            return False

    def delete(self, rel):
        try:
            self.sftp().remove(self._p(rel))
        except FileNotFoundError:
            pass

    def walk(self, prefix):
        import stat as st
        s = self.sftp()
        base = self._p(prefix)
        out, stack = [], [base]
        while stack:
            d = stack.pop()
            try:
                items = s.listdir_attr(d)
            except FileNotFoundError:
                continue
            for a in items:
                full = posixpath.join(d, a.filename)
                if st.S_ISDIR(a.st_mode or 0):
                    stack.append(full)
                elif not a.filename.endswith(".part"):
                    out.append(posixpath.relpath(full, self.root) if self.root else full)
        return out

    def _tree(self):
        import stat as st
        s = self.sftp()
        files, dirs, stack = [], [], [self.root or "."]
        while stack:
            d = stack.pop()
            dirs.append(d)
            try:
                items = s.listdir_attr(d)
            except FileNotFoundError:
                continue
            for a in items:
                full = posixpath.join(d, a.filename)
                (stack if st.S_ISDIR(a.st_mode or 0) else files).append(full)
        return files, dirs

    def all_files(self):
        files, _ = self._tree()
        return [posixpath.relpath(f, self.root or ".") for f in files]

    def remove_root(self):
        _, dirs = self._tree()
        for d in sorted(dirs, key=len, reverse=True):
            try:
                self.sftp().rmdir(d)
            except OSError:
                pass

    def usage(self, prefix):
        import stat as st
        s = self.sftp()
        total, stack = 0, [self._p(prefix)]
        while stack:
            d = stack.pop()
            try:
                items = s.listdir_attr(d)
            except FileNotFoundError:
                continue
            for a in items:
                if st.S_ISDIR(a.st_mode or 0):
                    stack.append(posixpath.join(d, a.filename))
                else:
                    total += a.st_size or 0
        return total

    def listdirs(self, rel=""):
        import stat as st
        base = self._p(rel) if rel else (self.root or ".")
        try:
            return sorted(a.filename for a in self.sftp().listdir_attr(base) if st.S_ISDIR(a.st_mode or 0))
        except OSError:
            return []

    def space(self):
        try:
            # OpenSSH's statvfs extension
            r = self.sftp()._request(self.pm.sftp.CMD_EXTENDED, "statvfs@openssh.com", self.root or ".")
            msg = r[1]
            bsize, frsize, blocks, bfree, bavail = (msg.get_int64() for _ in range(5))
            return {"free": bavail * frsize, "total": blocks * frsize}
        except Exception:
            return None

    def close(self):
        try:
            self.transport.close()
        except Exception:
            pass


def _load_key(paramiko, path: str, passphrase: str | None):
    errs = []
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return cls.from_private_key_file(path, password=passphrase)
        except paramiko.PasswordRequiredException:
            raise RuntimeError("The key file is protected by a passphrase; enter it as the password.")
        except Exception as e:
            errs.append(str(e))
    raise RuntimeError(f"Could not read the key file {path}.")


def forget_host_key(state_dir: str, host: str, port: int) -> bool:
    p = os.path.join(state_dir, "backup-hostkeys.json")
    try:
        with open(p, encoding="utf-8") as f:
            known = json.load(f)
    except (OSError, ValueError):
        return False
    if known.pop(f"[{host}]:{int(port or 22)}", None) is None:
        return False
    with open(p, "w", encoding="utf-8") as f:
        json.dump(known, f, indent=1)
    return True


# -- S3-compatible ----------------------------------------------------------------------------------
S3_PROVIDERS = {          # endpoint templates the UI offers ({region}, {account} filled in by the user)
    "aws": "https://s3.{region}.amazonaws.com",
    "b2": "https://s3.{region}.backblazeb2.com",
    "wasabi": "https://s3.{region}.wasabisys.com",
    "r2": "https://{account}.r2.cloudflarestorage.com",
}


def _endpoint(cfg: dict) -> str:
    ep = str(cfg.get("endpoint") or "").strip()
    if not ep:
        ep = "https://s3.{region}.amazonaws.com".format(region=cfg.get("region") or "us-east-1")
    if "://" not in ep:
        ep = "https://" + ep
    return ep.rstrip("/")


def sigv4_headers(method: str, url: str, region: str, access: str, secret: str, payload_hash: str,
                  headers: dict | None = None, now: _dt.datetime | None = None, service: str = "s3") -> dict:
    """AWS Signature Version 4 for one request; returns the headers to send (Host is set by the caller's
    HTTP library from the URL, but it is signed here)."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    u = urllib.parse.urlsplit(url)
    host = u.hostname + (f":{u.port}" if u.port else "")
    hdrs = {k.lower(): str(v).strip() for k, v in (headers or {}).items()}
    hdrs["host"] = host
    hdrs["x-amz-date"] = amz_date
    hdrs["x-amz-content-sha256"] = payload_hash
    q = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
    canon_q = "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(q))
    names = sorted(hdrs)
    canon_h = "".join(f"{n}:{hdrs[n]}\n" for n in names)
    signed = ";".join(names)
    path = u.path or "/"
    canon_req = "\n".join([method, path, canon_q, canon_h, signed, payload_hash])
    scope = f"{day}/{region}/{service}/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canon_req.encode()).hexdigest()])
    k = hmac.new(("AWS4" + secret).encode(), day.encode(), hashlib.sha256).digest()
    for part in (region, service, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    out = {n: hdrs[n] for n in names if n != "host"}
    out["authorization"] = f"AWS4-HMAC-SHA256 Credential={access}/{scope}, SignedHeaders={signed}, Signature={sig}"
    return out


def _q(s: str) -> str:
    return urllib.parse.quote(s, safe="-_.~")


class S3Dest(Dest):
    kind = "s3"

    def __init__(self, cfg: dict, secret: str):
        self.endpoint = _endpoint(cfg)
        self.region = str(cfg.get("region") or "us-east-1")
        self.bucket = str(cfg.get("bucket") or "").strip()
        self.prefix = str(cfg.get("prefix") or "").strip("/")
        self.access = str(cfg.get("accessKey") or "").strip()
        self.secret = secret
        if not self.bucket:
            raise RuntimeError("Enter the bucket name.")
        if not self.access or not self.secret:
            raise RuntimeError("Enter the access key and the secret key.")
        host = urllib.parse.urlsplit(self.endpoint).hostname or ""
        style = cfg.get("style") or "auto"
        self.virtual = style == "virtual" or (style == "auto" and host.endswith("amazonaws.com"))
        self.opener = urllib.request.build_opener()

    def _url(self, key: str = "", query: str = "") -> str:
        u = urllib.parse.urlsplit(self.endpoint)
        path_key = "/" + _q_path(key) if key else ""
        if self.virtual:
            base = f"{u.scheme}://{self.bucket}.{u.netloc}"
            path = path_key or "/"
        else:
            base = f"{u.scheme}://{u.netloc}"
            path = f"/{self.bucket}{path_key}"
            if not key:
                path += "/"
        return base + path + (("?" + query) if query else "")

    def _key(self, rel: str) -> str:
        r = _clean_rel(rel)
        return f"{self.prefix}/{r}" if self.prefix else r

    def _req(self, method: str, url: str, data: bytes | None = None, extra: dict | None = None):
        body = data or b""
        ph = hashlib.sha256(body).hexdigest()
        hdrs = dict(extra or {})
        if method in ("PUT", "POST"):
            hdrs["content-length"] = str(len(body))
            hdrs["content-type"] = "application/octet-stream"    # urllib would send a form type
        signed = sigv4_headers(method, url, self.region, self.access, self.secret, ph, hdrs)
        req = urllib.request.Request(url, data=body if method in ("PUT", "POST") else None, method=method, headers=signed)
        last = None
        for attempt in range(4):
            try:
                with self.opener.open(req, timeout=120) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                payload = e.read()
                if e.code in (500, 502, 503, 504) and attempt < 3:
                    last = e
                    import time
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return e.code, payload
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = e
                if attempt < 3:
                    import time
                    time.sleep(1.5 * (attempt + 1))
                    continue
        raise RuntimeError(f"Could not reach {urllib.parse.urlsplit(url).hostname}: {getattr(last, 'reason', last)}")

    @staticmethod
    def _err(code: int, body: bytes) -> str:
        try:
            root = ET.fromstring(body)
            c = root.findtext("Code") or ""
            m = root.findtext("Message") or ""
            if c in ("InvalidAccessKeyId", "SignatureDoesNotMatch"):
                return f"the access key or secret key is wrong ({c})."
            if c == "NoSuchBucket":
                return "there is no bucket with that name."
            if c == "AccessDenied":
                return "access denied (check the key's permissions on this bucket)."
            return f"{c}: {m}".strip(": ") or f"HTTP {code}"
        except ET.ParseError:
            return f"HTTP {code}"

    def put(self, rel, data):
        code, body = self._req("PUT", self._url(self._key(rel)), data)
        if code not in (200, 201):
            raise RuntimeError("Upload failed: " + self._err(code, body))

    def get(self, rel):
        code, body = self._req("GET", self._url(self._key(rel)))
        if code == 404:
            raise FileNotFoundError(rel)
        if code != 200:
            raise RuntimeError("Download failed: " + self._err(code, body))
        return body

    def exists(self, rel):
        code, body = self._req("HEAD", self._url(self._key(rel)))
        if code == 404:
            return False
        if code != 200:
            raise RuntimeError("Check failed: " + self._err(code, body))
        return True

    def delete(self, rel):
        code, body = self._req("DELETE", self._url(self._key(rel)))
        if code not in (200, 204, 404):
            raise RuntimeError("Delete failed: " + self._err(code, body))

    def walk(self, prefix):
        return [k for k, _ in self._list(prefix)]

    def usage(self, prefix):
        return sum(n for _, n in self._list(prefix))

    def all_files(self):
        return [k for k, _ in self._list(None)]

    def _list(self, prefix):
        pre = (self._key(prefix) + "/") if prefix is not None else (self.prefix + "/" if self.prefix else "")
        out, token = [], None
        ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
        while True:
            params = [("list-type", "2"), ("prefix", pre), ("max-keys", "1000")]
            if token:
                params.append(("continuation-token", token))
            query = "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(params))
            code, body = self._req("GET", self._url("", query))
            if code != 200:
                raise RuntimeError("Listing failed: " + self._err(code, body))
            root = ET.fromstring(body)
            for c in root.iter(ns + "Contents"):
                k = c.findtext(ns + "Key") or ""
                rel = k[len(self.prefix) + 1:] if self.prefix else k
                out.append((rel, int(c.findtext(ns + "Size") or 0)))
            if (root.findtext(ns + "IsTruncated") or "false") == "true":
                token = root.findtext(ns + "NextContinuationToken")
                if not token:
                    break
            else:
                break
        return out


def _s3_listdirs(self, rel=""):
    pre = self._key(rel) + "/" if rel else (self.prefix + "/" if self.prefix else "")
    ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
    params = [("delimiter", "/"), ("list-type", "2"), ("max-keys", "1000"), ("prefix", pre)]
    query = "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(params))
    code, body = self._req("GET", self._url("", query))
    if code != 200:
        raise RuntimeError("Listing failed: " + self._err(code, body))
    root = ET.fromstring(body)
    return sorted((c.findtext(ns + "Prefix") or "")[len(pre):].strip("/") for c in root.iter(ns + "CommonPrefixes"))


S3Dest.listdirs = _s3_listdirs


def sub(cfg: dict, folder: str) -> dict:
    """The same destination one folder deeper (where a job's backup store lives)."""
    c = dict(cfg)
    kind = c.get("kind") or "folder"
    if kind == "folder":
        c["path"] = os.path.join(str(c.get("path") or ""), folder)
    elif kind == "s3":
        c["prefix"] = "/".join(p for p in (str(c.get("prefix") or "").strip("/"), folder) if p)
    else:
        base = str(c.get("path") or "")
        c["path"] = (base.rstrip("/\\") + "/" + folder) if base.strip("/\\") else (("/" if base.startswith("/") else "") + folder)
    return c


def _q_path(key: str) -> str:
    return urllib.parse.quote(key, safe="-_.~/")
