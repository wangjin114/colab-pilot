"""Cloud file browser, chunked streaming transfer, incremental project sync, Zip Slip defense, and artifact puller."""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import os
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urljoin

import pathspec
import requests

from colab_client import ColabManager, hardware_label
from executor import CloudExecutor
from settings import atomic_write_json, sync_manifest_path, runtime_lock

MAX_BROWSER_UPLOAD_BYTES = 20 * 1024 * 1024
CHUNK_BYTES = 4 * 1024 * 1024
STREAM_THRESHOLD_BYTES = 8 * 1024 * 1024
HASH_CHUNK_BYTES = 1 * 1024 * 1024
DOWNLOAD_STREAM_CHUNK_BYTES = 1 * 1024 * 1024

DEFAULT_IGNORE_PATTERNS = [
    ".git/",
    ".venv/",
    "venv/",
    "node_modules/",
    "__pycache__/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "*.pyc",
    "*.pyo",
    ".DS_Store",
]


def safe_extract_zip(zf: zipfile.ZipFile, dest_dir: Path) -> list[str]:
    """Validate every archive entry against Zip Slip before extracting into dest_dir."""
    base = dest_dir.resolve()
    members = zf.infolist()
    for info in members:
        name = info.filename
        norm_name = name.replace("\\", "/")
        if (
            not name
            or norm_name.startswith("/")
            or Path(name).is_absolute()
            or bool(Path(name).drive)
        ):
            raise ValueError(f"检测到不安全的压缩包路径穿越: {name}")
        target = (base / name).resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise ValueError(f"检测到不安全的压缩包路径穿越: {name}") from exc

    base.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    for info in members:
        zf.extract(info, path=base)
        if not info.is_dir():
            extracted.append(info.filename)
    return extracted


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(HASH_CHUNK_BYTES)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def collect_workspace_files(
    local_dir: Path,
    use_gitignore: bool = True,
    extra_excludes: Optional[list[str]] = None,
    max_file_mb: float = 250.0,
) -> tuple[list[Path], list[dict[str, str]]]:
    root = local_dir.expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"未找到本地目录：{root}")

    patterns = list(DEFAULT_IGNORE_PATTERNS) if use_gitignore else [".git/"]
    gi = root / ".gitignore"
    if use_gitignore and gi.is_file():
        for line in gi.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                patterns.append(line)
    if extra_excludes:
        patterns.extend(str(p).strip() for p in extra_excludes if str(p).strip())

    spec = pathspec.PathSpec.from_lines("gitignore", patterns)
    max_bytes = int(max_file_mb * 1024 * 1024)

    included: list[Path] = []
    skipped: list[dict[str, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            skipped.append({"path": rel, "reason": "跳过链接或目录外文件"})
            continue
        if spec.match_file(rel):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > max_bytes:
            skipped.append({"path": rel, "reason": f"超过 {max_file_mb:.0f} MB ({round(size / 1048576, 1)} MB)"})
            continue
        included.append(path)
    return included, skipped


def _contents_headers(token: str) -> dict[str, str]:
    return {
        "X-Colab-Runtime-Proxy-Token": token,
        "X-Colab-Client-Agent": "vscode",
        "Content-Type": "application/json",
    }


def _clean_remote_path(remote_path: str) -> str:
    p = (remote_path or "/content").strip().replace("\\", "/")
    if not p.startswith("/"):
        p = f"/content/{p.lstrip('./')}"
    return p.rstrip("/") or "/content"


class CloudFileSync:
    """Colab Contents REST API browser, chunked uploader, incremental project sync, and streaming downloader."""

    def __init__(self, manager: ColabManager, executor: CloudExecutor) -> None:
        self.manager = manager
        self.executor = executor

    def _put_bytes(self, url_base: str, token: str, remote_path: str, data: bytes) -> None:
        api_path = remote_path.lstrip("/")
        endpoint = urljoin(url_base.rstrip("/") + "/", f"api/contents/{quote(api_path, safe='/')}")
        payload = {
            "type": "file",
            "format": "base64",
            "content": base64.b64encode(data).decode("ascii"),
        }
        resp = requests.put(endpoint, headers=_contents_headers(token), json=payload, timeout=120.0)
        if not resp.ok:
            raise RuntimeError(f"上传至 {remote_path} 失败 (HTTP {resp.status_code}): {resp.text[:200]}")

    def _put_file_via_parts(
        self,
        url_base: str,
        token: str,
        local_file: Path,
        remote_path: str,
        session_name: str,
        account: str = "",
    ) -> int:
        uid = uuid.uuid4().hex[:8]
        part_paths: list[str] = []
        total_bytes = 0
        try:
            with local_file.open("rb") as fh:
                idx = 0
                while True:
                    chunk = fh.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    part_remote = f"/content/.cpilot_part_{uid}_{idx}"
                    self._put_bytes(url_base, token, part_remote, chunk)
                    part_paths.append(part_remote)
                    total_bytes += len(chunk)
                    idx += 1

            assemble_code = (
                "import os, shutil\n"
                f"parts = {part_paths!r}\n"
                f"dest = {remote_path!r}\n"
                "parent = os.path.dirname(dest) or '/content'\n"
                "os.makedirs(parent, exist_ok=True)\n"
                f"tmp_dest = dest + '.cpilot_tmp_{uid}'\n"
                "try:\n"
                "    with open(tmp_dest, 'wb') as out_f:\n"
                "        for p in parts:\n"
                "            with open(p, 'rb') as in_f:\n"
                "                shutil.copyfileobj(in_f, out_f, 1024 * 1024)\n"
                "    os.replace(tmp_dest, dest)\n"
                "finally:\n"
                "    if os.path.exists(tmp_dest):\n"
                "        try:\n"
                "            os.remove(tmp_dest)\n"
                "        except OSError:\n"
                "            pass\n"
                "    for p in parts:\n"
                "        if os.path.exists(p):\n"
                "            try:\n"
                "                os.remove(p)\n"
                "            except OSError:\n"
                "                pass\n"
            )
            ex = self.executor.run_code(
                code=assemble_code,
                session=session_name,
                auto_create=False,
                include_image_preview=False,
                account=account,
            )
            if not ex.get("ok"):
                raise RuntimeError(f"云端合并分片至 {remote_path} 失败：{ex.get('errors')}")
            return total_bytes
        except Exception:
            if part_paths and session_name:
                cleanup_code = (
                    "import os\n"
                    f"for p in {part_paths!r}:\n"
                    "    if os.path.exists(p):\n"
                    "        try:\n"
                    "            os.remove(p)\n"
                    "        except OSError:\n"
                    "            pass\n"
                )
                try:
                    self.executor.run_code(
                        code=cleanup_code,
                        session=session_name,
                        auto_create=False,
                        include_image_preview=False,
                        account=account,
                    )
                except Exception:
                    pass
            raise

    def _put_file_chunked(
        self,
        url_base: str,
        token: str,
        local_file: Path,
        remote_path: str,
        session_name: str = "",
        account: str = "",
    ) -> int:
        file_size = local_file.stat().st_size
        if file_size <= CHUNK_BYTES:
            data = local_file.read_bytes()
            self._put_bytes(url_base, token, remote_path, data)
            return len(data)

        api_path = remote_path.lstrip("/")
        endpoint = urljoin(url_base.rstrip("/") + "/", f"api/contents/{quote(api_path, safe='/')}")
        total_chunks = (file_size + CHUNK_BYTES - 1) // CHUNK_BYTES
        headers = _contents_headers(token)

        with local_file.open("rb") as fh:
            for idx in range(1, total_chunks + 1):
                chunk_data = fh.read(CHUNK_BYTES)
                chunk_num = -1 if idx == total_chunks else idx
                payload = {
                    "type": "file",
                    "format": "base64",
                    "content": base64.b64encode(chunk_data).decode("ascii"),
                    "chunk": chunk_num,
                }
                resp = requests.put(endpoint, headers=headers, json=payload, timeout=120.0)
                if not resp.ok:
                    if session_name:
                        return self._put_file_via_parts(
                            url_base=url_base,
                            token=token,
                            local_file=local_file,
                            remote_path=remote_path,
                            session_name=session_name,
                            account=account,
                        )
                    raise RuntimeError(
                        f"分块上传至 {remote_path} 失败 (chunk={chunk_num}, HTTP {resp.status_code}): {resp.text[:200]}"
                    )
        return file_size

    def _remote_hashes(self, session: str, account: str, directory: str, names: list[str]) -> dict[str, str]:
        """Read bounded batches in the selected kernel, without changing notebook globals."""
        hashes = {}
        for start in range(0, len(names), 64):
            batch = names[start:start + 64]
            script = f"""import hashlib, json, os
root = os.path.realpath({directory!r})
result = []
for name in {batch!r}:
    path = os.path.abspath(os.path.join(root, name))
    if os.path.commonpath([root, path]) != root or os.path.realpath(path) != path:
        raise ValueError('unsafe sync path')
    if not os.path.exists(path):
        result.append(None)
    else:
        h = hashlib.sha256()
        with open(path, 'rb') as src:
            for block in iter(lambda: src.read(1048576), b''):
                h.update(block)
        result.append(h.hexdigest())
print('__CP_HASH__' + json.dumps(result))"""
            ex = self.executor.run_code(code=f"exec({script!r}, {{}})", session=session, account=account,
                                        auto_create=False, include_image_preview=False)
            lines = str(ex.get("stdout") or "").splitlines()
            line = next((v for v in lines if v.startswith("__CP_HASH__")), "")
            if not ex.get("ok") or not line:
                raise RuntimeError("远端文件校验失败，已取消同步，请检查实例后重试")
            values = json.loads(line.removeprefix("__CP_HASH__"))
            if not isinstance(values, list) or len(values) != len(batch):
                raise ValueError("远端校验清单不完整")
            hashes.update((key, digest) for key, digest in zip(batch, values) if digest is not None)
        return hashes

    def _ensure_remote_dir(self, session_name: str, remote_dir: str, account: str = "") -> None:
        if remote_dir in {"", "/", "/content"}:
            return
        self.executor.run_code(
            code=f"import os; os.makedirs({remote_dir!r}, exist_ok=True)",
            session=session_name,
            auto_create=False,
            include_image_preview=False,
            account=account,
        )

    def _download_via_kernel_chunks(
        self,
        session_name: str,
        account_id: str,
        remote_path: str,
        local_dest: Path,
        expected_size: int = 0,
    ) -> int:
        written = 0
        offset = 0
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        with local_dest.open("wb") as fh:
            while True:
                code = (
                    "import base64\n"
                    f"with open({remote_path!r}, 'rb') as _f:\n"
                    f"    _f.seek({offset})\n"
                    f"    _b = _f.read({CHUNK_BYTES})\n"
                    "print('__CPILOT_CHUNK__' + base64.b64encode(_b).decode('ascii'))\n"
                )
                ex = self.executor.run_code(
                    code=code,
                    session=session_name,
                    auto_create=False,
                    include_image_preview=False,
                    account=account_id,
                    max_output_chars=None,
                )
                if not ex.get("ok"):
                    raise RuntimeError(f"分块拉取远端文件 {remote_path} 失败：{ex.get('errors')}")
                stdout = str(ex.get("stdout") or "")
                b64_line = None
                for line in stdout.splitlines():
                    if line.startswith("__CPILOT_CHUNK__"):
                        b64_line = line[len("__CPILOT_CHUNK__") :].strip()
                        break
                if b64_line is None:
                    raise RuntimeError(f"分块拉取远端文件 {remote_path} 返回格式异常")
                chunk = base64.b64decode(b64_line, validate=True)
                if not chunk:
                    break
                fh.write(chunk)
                written += len(chunk)
                offset += len(chunk)
                if len(chunk) < CHUNK_BYTES:
                    break
                if expected_size > 0 and offset >= expected_size:
                    break
        if expected_size and expected_size != written:
            raise ValueError(f"下载大小不符：预期 {expected_size} 字节，收到 {written} 字节")
        return written

    def _download_remote_file_to_path(
        self,
        s: Any,
        aid: str,
        remote_path: str,
        local_dest: Path,
        known_size: Optional[int] = None,
    ) -> int:
        api_path = remote_path.lstrip("/")
        quoted_path = quote(api_path, safe="/")
        contents_ep = urljoin(s.url.rstrip("/") + "/", f"api/contents/{quoted_path}")

        if known_size is None:
            meta_resp = requests.get(
                contents_ep,
                headers=_contents_headers(s.token),
                params={"content": "0"},
                timeout=60.0,
            )
            if not meta_resp.ok:
                raise RuntimeError(f"下载 {remote_path} 失败 (HTTP {meta_resp.status_code}): {meta_resp.text[:200]}")
            meta = meta_resp.json()
            raw_size = meta.get("size")
            if meta.get("content") is not None and (
                raw_size is None or int(raw_size) <= STREAM_THRESHOLD_BYTES
            ):
                fmt = meta.get("format")
                content = meta.get("content")
                raw_bytes = (
                    base64.b64decode(content or "")
                    if fmt == "base64"
                    else str(content or "").encode("utf-8")
                )
                local_dest.parent.mkdir(parents=True, exist_ok=True)
                local_dest.write_bytes(raw_bytes)
                return len(raw_bytes)
            known_size = int(raw_size) if isinstance(raw_size, (int, float)) else 0

        file_size = int(known_size) if isinstance(known_size, (int, float)) else 0
        if file_size <= STREAM_THRESHOLD_BYTES:
            resp = requests.get(
                contents_ep,
                headers=_contents_headers(s.token),
                params={"content": "1", "format": "base64"},
                timeout=120.0,
            )
            if not resp.ok:
                raise RuntimeError(f"下载 {remote_path} 失败 (HTTP {resp.status_code}): {resp.text[:200]}")
            data = resp.json()
            fmt = data.get("format")
            content = data.get("content")
            raw_bytes = (
                base64.b64decode(content or "")
                if fmt == "base64"
                else str(content or "").encode("utf-8")
            )
            local_dest.parent.mkdir(parents=True, exist_ok=True)
            local_dest.write_bytes(raw_bytes)
            return len(raw_bytes)

        # Large file (> STREAM_THRESHOLD_BYTES): try streaming raw bytes via /files/ endpoint first
        files_ep = urljoin(s.url.rstrip("/") + "/", f"files/{quoted_path}")
        try:
            with requests.get(
                files_ep,
                headers=_contents_headers(s.token),
                stream=True,
                timeout=180.0,
            ) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if resp.ok and "text/html" not in ctype:
                    local_dest.parent.mkdir(parents=True, exist_ok=True)
                    written = 0
                    with local_dest.open("wb") as fh:
                        for chunk in resp.iter_content(chunk_size=DOWNLOAD_STREAM_CHUNK_BYTES):
                            if chunk:
                                fh.write(chunk)
                                written += len(chunk)
                    if written == file_size:
                        return written
        except requests.RequestException:
            pass

        # Fallback: bounded 4 MB byte-slice reads via kernel
        return self._download_via_kernel_chunks(
            session_name=s.name,
            account_id=aid,
            remote_path=remote_path,
            local_dest=local_dest,
            expected_size=file_size,
        )

    def list_files(self, path: str = "/content", session: str = "", account: str = "") -> dict[str, Any]:
        s, aid = self.manager.resolve_existing_session(session=session, account=account)
        s, aid = self.manager.refresh_token_if_needed(s, account=aid)
        clean = _clean_remote_path(path)
        api_path = clean.lstrip("/")
        endpoint = urljoin(s.url.rstrip("/") + "/", f"api/contents/{quote(api_path, safe='/')}")
        resp = requests.get(endpoint, headers=_contents_headers(s.token), params={"content": "1"}, timeout=30.0)
        if not resp.ok:
            raise RuntimeError(f"读取目录 {clean} 失败 (HTTP {resp.status_code}): {resp.text[:200]}")
        data = resp.json()
        if self.manager.watchdog:
            self.manager.watchdog.mark_active(s.endpoint, aid)
        items = []
        for entry in data.get("content") or []:
            if isinstance(entry, dict):
                items.append(
                    {
                        "name": entry.get("name"),
                        "path": "/" + str(entry.get("path") or "").lstrip("/"),
                        "type": entry.get("type"),
                        "size": entry.get("size"),
                        "last_modified": entry.get("last_modified"),
                    }
                )
        items.sort(key=lambda x: (0 if x["type"] == "directory" else 1, str(x["name"] or "").lower()))
        return {"ok": True, "path": clean, "session": s.name, "endpoint": s.endpoint, "account_id": aid, "items": items}

    def upload_bytes(
        self,
        *,
        filename: str,
        data_b64: str,
        remote_dir: str = "/content",
        session: str = "",
        account: str = "",
    ) -> dict[str, Any]:
        clean_name = Path(filename or "upload.bin").name
        raw = base64.b64decode(data_b64 or "")
        if len(raw) > MAX_BROWSER_UPLOAD_BYTES:
            raise ValueError("网页直传单文件上限为 20 MB，大文件或文件夹请使用本机路径上传")
        s, aid = self.manager.resolve_existing_session(session=session, account=account)
        s, aid = self.manager.refresh_token_if_needed(s, account=aid)
        target_dir = _clean_remote_path(remote_dir)
        self._ensure_remote_dir(s.name, target_dir, account=aid)
        dest = f"{target_dir.rstrip('/')}/{clean_name}"
        self._put_bytes(s.url, s.token, dest, raw)
        if self.manager.watchdog:
            self.manager.watchdog.mark_active(s.endpoint, aid)
        return {
            "ok": True,
            "filename": clean_name,
            "remote_path": dest,
            "size_bytes": len(raw),
            "session": s.name,
            "account_id": aid,
        }

    def upload_file(
        self,
        *,
        local_path: str,
        remote_path: str = "",
        use_gitignore: bool = True,
        extra_excludes: Optional[list[str]] = None,
        max_file_mb: float = 250.0,
        incremental: bool = True,
        delete_extraneous: bool = False,
        session: str = "",
        accelerator: str = "",
        high_mem: bool = False,
        auto_create: bool = True,
        confirmed: bool = False,
        account: str = "",
    ) -> dict[str, Any]:
        src = Path(local_path).expanduser().resolve()
        if not src.exists():
            raise FileNotFoundError(f"未找到本地路径：{src}")

        resolve_kwargs: dict[str, Any] = {
            "session": session,
            "accelerator": accelerator,
            "high_mem": high_mem,
            "auto_create": auto_create,
            "account": account,
        }
        try:
            sig = inspect.signature(self.manager.resolve_or_create_session)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if "confirmed" in sig.parameters or has_var_kw:
                resolve_kwargs["confirmed"] = confirmed
        except (TypeError, ValueError):
            pass

        s, created, aid = self.manager.resolve_or_create_session(**resolve_kwargs)
        s, aid = self.manager.refresh_token_if_needed(s, account=aid)

        with runtime_lock(s.endpoint):
            if src.is_file():
                dest = _clean_remote_path(remote_path or f"/content/{src.name}")
                if remote_path and remote_path.endswith("/"):
                    dest = f"{_clean_remote_path(remote_path)}/{src.name}"
                parent_dir = str(Path(dest).parent).replace("\\", "/")
                self._ensure_remote_dir(s.name, parent_dir, account=aid)
                size_bytes = self._put_file_chunked(s.url, s.token, src, dest, session_name=s.name, account=aid)
                if self.manager.watchdog:
                    self.manager.watchdog.mark_active(s.endpoint, aid)
                return {
                    "ok": True,
                    "type": "file",
                    "session": s.name,
                    "endpoint": s.endpoint,
                    "hardware": hardware_label(s.accelerator),
                    "account_id": aid,
                    "auto_created": created,
                    "remote_path": dest,
                    "uploaded_files": 1,
                    "skipped_files": [],
                    "size_bytes": size_bytes,
                }

            files, skipped = collect_workspace_files(
                src,
                use_gitignore=use_gitignore,
                extra_excludes=extra_excludes,
                max_file_mb=max_file_mb,
            )
            dest_dir = _clean_remote_path(remote_path or f"/content/{src.name}")
            manifest_file = sync_manifest_path(aid, s.endpoint, dest_dir)

            prev_files: dict[str, dict[str, Any]] = {}
            if manifest_file.exists():
                try:
                    raw_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
                    if isinstance(raw_manifest, dict) and raw_manifest.get("local_dir") == str(src):
                        cand = raw_manifest.get("files") if isinstance(raw_manifest.get("files"), dict) else raw_manifest
                        if isinstance(cand, dict):
                            prev_files = {str(k): v for k, v in cand.items() if isinstance(v, dict)}
                except (OSError, json.JSONDecodeError):
                    prev_files = {}

            current_entries: dict[str, dict[str, Any]] = {}
            rel_map: list[tuple[Path, str]] = []
            for f in files:
                rel = f.relative_to(src).as_posix()
                st = f.stat()
                sha_hex = _sha256_file(f)
                current_entries[rel] = {
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "sha256": sha_hex,
                }
                rel_map.append((f, rel))

            to_delete: list[str] = []
            to_upload = list(rel_map)
            if incremental and prev_files:
                remote = self._remote_hashes(s.endpoint, aid, dest_dir, list(prev_files))
                # Never mistake an exclusion or oversized file for a local deletion.
                if delete_extraneous:
                    for rel, entry in prev_files.items():
                        path = src / rel
                        if (rel not in current_entries and not path.exists() and not path.is_symlink()
                                and path.resolve().is_relative_to(src) and remote.get(rel)
                                and remote[rel] == entry.get("sha256")):
                            to_delete.append(rel)
                conflicts = [rel for rel, entry in current_entries.items() if rel in remote
                             and remote[rel] not in (entry["sha256"], prev_files[rel].get("sha256"))]
                if conflicts:
                    raise RuntimeError("云端文件已修改，已暂停同步，请先下载或合并：" + "、".join(conflicts[:8]))
                to_upload = [(f, rel) for f, rel in rel_map if remote.get(rel) != current_entries[rel]["sha256"]]

            unchanged_count = len(files) - len(to_upload)
            manifest_payload = {
                "version": 1,
                "account_id": aid,
                "endpoint": s.endpoint,
                "remote_dir": dest_dir,
                "local_dir": str(src),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "files": current_entries,
            }

            if len(to_upload) == 0 and len(to_delete) == 0:
                atomic_write_json(manifest_file, manifest_payload)
                if self.manager.watchdog:
                    self.manager.watchdog.mark_active(s.endpoint, aid)
                return {
                    "ok": True,
                    "type": "directory",
                    "use_gitignore": use_gitignore,
                    "incremental": bool(incremental),
                    "session": s.name,
                    "endpoint": s.endpoint,
                    "hardware": hardware_label(s.accelerator),
                    "account_id": aid,
                    "auto_created": created,
                    "remote_path": dest_dir,
                    "uploaded_files": 0,
                    "unchanged_files": len(files),
                    "deleted_files": [],
                    "skipped_files": skipped[:20],
                    "skipped_count": len(skipped),
                    "size_bytes": 0,
                }

            archive_size = 0
            if to_upload:
                tmp_zip = f"/content/.cpilot_sync_{uuid.uuid4().hex[:8]}.zip"
                with tempfile.TemporaryDirectory() as tmpdir:
                    local_zip = Path(tmpdir) / "sync.zip"
                    with zipfile.ZipFile(local_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                        for f, rel in to_upload:
                            zf.write(f, arcname=rel)
                    archive_size = self._put_file_chunked(
                        s.url,
                        s.token,
                        local_zip,
                        tmp_zip,
                        session_name=s.name,
                        account=aid,
                    )

                extract_code = (
                    "import os, zipfile\n"
                    f"dest = os.path.realpath({dest_dir!r})\n"
                    "os.makedirs(dest, exist_ok=True)\n"
                    "try:\n"
                    f"    with zipfile.ZipFile({tmp_zip!r}, 'r') as zf:\n"
                    "        for info in zf.infolist():\n"
                    "            name = info.filename\n"
                    "            if not name or os.path.isabs(name):\n"
                    "                raise ValueError(f'检测到不安全的压缩包路径穿越: {name}')\n"
                    "            target = os.path.realpath(os.path.join(dest, name))\n"
                    "            if target != dest and not target.startswith(dest + os.sep):\n"
                    "                raise ValueError(f'检测到不安全的压缩包路径穿越: {name}')\n"
                    "        zf.extractall(dest)\n"
                    "finally:\n"
                    f"    if os.path.exists({tmp_zip!r}):\n"
                    f"        os.remove({tmp_zip!r})\n"
                )
                ex = self.executor.run_code(
                    code=extract_code,
                    session=s.name,
                    auto_create=False,
                    include_image_preview=False,
                    account=aid,
                )
                if not ex.get("ok"):
                    raise RuntimeError(f"云端解压目录失败：{ex.get('errors')}")

            if to_delete:
                delete_code = (
                    "import os\n"
                    f"dest = os.path.realpath({dest_dir!r})\n"
                    f"for rel in {to_delete!r}:\n"
                    "    target = os.path.realpath(os.path.join(dest, rel))\n"
                    "    if target.startswith(dest + os.sep) and os.path.isfile(target):\n"
                    "        os.remove(target)\n"
                )
                del_ex = self.executor.run_code(
                    code=delete_code,
                    session=s.name,
                    auto_create=False,
                    include_image_preview=False,
                    account=aid,
                )
                if not del_ex.get("ok"):
                    raise RuntimeError(f"清理云端多余文件失败：{del_ex.get('errors')}")

            atomic_write_json(manifest_file, manifest_payload)
            if self.manager.watchdog:
                self.manager.watchdog.mark_active(s.endpoint, aid)

            return {
                "ok": True,
                "type": "directory",
                "use_gitignore": use_gitignore,
                "incremental": bool(incremental),
                "session": s.name,
                "endpoint": s.endpoint,
                "hardware": hardware_label(s.accelerator),
                "account_id": aid,
                "auto_created": created,
                "remote_path": dest_dir,
                "uploaded_files": len(to_upload),
                "unchanged_files": unchanged_count,
                "deleted_files": to_delete,
                "skipped_files": skipped[:20],
                "skipped_count": len(skipped),
                "size_bytes": archive_size,
            }

    @staticmethod
    def _split_filename_stem_suffix(name: str) -> tuple[str, str]:
        p = Path(name)
        if name.startswith(".") and not p.suffix:
            return name, ""
        if name.lower().endswith(".tar.gz"):
            return name[:-7], ".tar.gz"
        return (p.stem or name), p.suffix

    @classmethod
    def _reserve_unique_file(cls, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        stem, suffix = cls._split_filename_stem_suffix(dest.name)
        for idx in range(0, 10000):
            cand = dest if idx == 0 else dest.with_name(f"{stem} ({idx}){suffix}")
            try:
                fd = os.open(str(cand), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                return cand
            except FileExistsError:
                continue
        raise RuntimeError(f"本地同名文件过多，无法自动重命名：{dest}")

    @staticmethod
    def _reserve_unique_dir(target_dir: Path) -> Path:
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        base = target_dir.name or "download"
        for idx in range(0, 10000):
            cand = target_dir if idx == 0 else target_dir.with_name(f"{base} ({idx})")
            try:
                cand.mkdir(parents=True, exist_ok=False)
                return cand
            except FileExistsError:
                continue
        raise RuntimeError(f"本地同名目录过多，无法自动重命名：{target_dir}")

    def download_file(
        self,
        remote_path: str,
        local_path: str = "",
        session: str = "",
        account: str = "",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        s, aid = self.manager.resolve_existing_session(session=session, account=account)
        s, aid = self.manager.refresh_token_if_needed(s, account=aid)
        with runtime_lock(s.endpoint):
            clean = _clean_remote_path(remote_path)
            api_path = clean.lstrip("/")
            endpoint = urljoin(s.url.rstrip("/") + "/", f"api/contents/{quote(api_path, safe='/')}")
            meta_resp = requests.get(
                endpoint,
                headers=_contents_headers(s.token),
                params={"content": "0"},
                timeout=60.0,
            )
            if not meta_resp.ok:
                raise RuntimeError(f"下载 {clean} 失败 (HTTP {meta_resp.status_code}): {meta_resp.text[:200]}")
            meta = meta_resp.json()

            default_downloads = Path.home() / "Downloads"
            raw_dest = (local_path or "").strip()
            dest = Path(raw_dest).expanduser().resolve() if raw_dest else (default_downloads / Path(clean).name)

            if meta.get("type") == "directory":
                if raw_dest and dest.exists() and dest.is_dir():
                    orig_dir = dest / Path(clean).name
                else:
                    orig_dir = dest
                target_dir = orig_dir
                tmp_zip = f"/content/.cpilot_dl_{uuid.uuid4().hex[:8]}.zip"
                zip_code = (
                    "import os, zipfile\n"
                    f"src = {clean!r}\n"
                    f"with zipfile.ZipFile({tmp_zip!r}, 'w', zipfile.ZIP_DEFLATED) as zf:\n"
                    "    for root, _, fnames in os.walk(src):\n"
                    "        for fn in fnames:\n"
                    "            full = os.path.join(root, fn)\n"
                    f"            if os.path.realpath(full) != {tmp_zip!r} and not os.path.islink(full):\n"
                    "                zf.write(full, os.path.relpath(full, src))\n"
                )
                try:
                    ex = self.executor.run_code(
                        code=zip_code,
                        session=s.name,
                        auto_create=False,
                        include_image_preview=False,
                        account=aid,
                    )
                    if not ex.get("ok"):
                        raise RuntimeError(f"打包远程目录失败：{ex.get('errors')}")
                    with tempfile.TemporaryDirectory() as tmpdir:
                        local_zip = Path(tmpdir) / "download.zip"
                        size_bytes = self._download_remote_file_to_path(s, aid, tmp_zip, local_zip)
                        if overwrite:
                            target_dir.mkdir(parents=True, exist_ok=True)
                        else:
                            target_dir = self._reserve_unique_dir(orig_dir)
                        with zipfile.ZipFile(local_zip, "r") as zf:
                            safe_extract_zip(zf, target_dir)
                finally:
                    try:
                        self.delete_file(tmp_zip, session=s.name, account=aid)
                    except Exception:
                        pass
                if self.manager.watchdog:
                    self.manager.watchdog.mark_active(s.endpoint, aid)
                return {
                    "ok": True,
                    "remote_path": clean,
                    "local_path": str(target_dir),
                    "renamed": target_dir != orig_dir,
                    "type": "directory",
                    "size_bytes": size_bytes,
                }

            if dest.exists() and dest.is_dir():
                dest = dest / Path(clean).name
            orig_dest = dest
            dest.parent.mkdir(parents=True, exist_ok=True)
            final_dest = orig_dest if overwrite else self._reserve_unique_file(orig_dest)
            committed = False

            raw_size = meta.get("size")
            try:
                with tempfile.TemporaryDirectory(dir=final_dest.parent) as tmpdir:
                    staged = Path(tmpdir) / "download.part"
                    if meta.get("content") is not None:
                        content = meta["content"]
                        data = base64.b64decode(content) if meta.get("format") == "base64" else str(content).encode()
                        size_bytes = staged.write_bytes(data)
                    else:
                        size_bytes = self._download_remote_file_to_path(s, aid, clean, staged, known_size=int(raw_size or 0))
                    if raw_size is not None and int(raw_size) != size_bytes:
                        raise ValueError(f"下载大小不符：预期 {raw_size} 字节，收到 {size_bytes} 字节")
                    staged.replace(final_dest)
                    committed = True
            finally:
                if not overwrite and not committed and final_dest.exists():
                    try:
                        final_dest.unlink()
                    except OSError:
                        pass

            if self.manager.watchdog:
                self.manager.watchdog.mark_active(s.endpoint, aid)
            return {
                "ok": True,
                "remote_path": clean,
                "local_path": str(final_dest),
                "renamed": final_dest != orig_dest,
                "type": "file",
                "size_bytes": size_bytes,
            }

    def pull_artifacts(
        self,
        patterns: list[str],
        local_dir: str = "",
        session: str = "",
        account: str = "",
    ) -> dict[str, Any]:
        s, aid = self.manager.resolve_existing_session(session=session, account=account)
        target_root = (
            Path(local_dir).expanduser().resolve()
            if (local_dir or "").strip()
            else (Path.home() / "Downloads")
        )
        target_root.mkdir(parents=True, exist_ok=True)
        prefix = datetime.now().strftime("ColabPilot-%Y%m%d-%H%M%S-")
        target_root = Path(tempfile.mkdtemp(prefix=prefix, dir=target_root))

        cleaned_patterns = [_clean_remote_path(str(p)) for p in (patterns or []) if str(p or "").strip()]
        glob_patterns = [p for p in cleaned_patterns if any(ch in p for ch in "*?[")]

        expanded_map: dict[str, list[str]] = {}
        errors: list[dict[str, str]] = []

        if glob_patterns:
            expand_code = (
                "import glob, json\n"
                f"pats = {glob_patterns!r}\n"
                "out = {p: sorted(glob.glob(p, recursive=True)) for p in pats}\n"
                "print('__CPILOT_GLOB__' + json.dumps(out, ensure_ascii=False))\n"
            )
            ex = self.executor.run_code(
                code=expand_code,
                session=s.name,
                auto_create=False,
                include_image_preview=False,
                account=aid,
            )
            if not ex.get("ok"):
                errors.append({"pattern": ",".join(glob_patterns), "error": f"远端路径通配展开失败：{ex.get('errors')}"})
            else:
                stdout = str(ex.get("stdout") or "")
                parsed = None
                for line in stdout.splitlines():
                    if line.startswith("__CPILOT_GLOB__"):
                        try:
                            parsed = json.loads(line[len("__CPILOT_GLOB__") :])
                        except json.JSONDecodeError:
                            parsed = None
                        break
                if isinstance(parsed, dict):
                    expanded_map = {
                        str(k): [str(item) for item in (v or [])]
                        for k, v in parsed.items()
                        if isinstance(v, list)
                    }
                else:
                    errors.append({"pattern": ",".join(glob_patterns), "error": "远端路径通配展开返回格式异常"})

        remote_targets: list[str] = []
        seen_remote: set[str] = set()
        for pat in cleaned_patterns:
            if pat in glob_patterns:
                if not expanded_map.get(pat):
                    errors.append({"pattern": pat, "error": "没有匹配的产物"})
                for matched in expanded_map.get(pat, []):
                    if matched not in seen_remote:
                        seen_remote.add(matched)
                        remote_targets.append(matched)
            else:
                if pat not in seen_remote:
                    seen_remote.add(pat)
                    remote_targets.append(pat)

        downloaded_items: list[dict[str, Any]] = []
        destinations: set[Path] = set()
        for rpath in remote_targets:
            try:
                name = Path(rpath).name
                dest = target_root / name
                if (not name or name in {".", ".."} or ":" in name or name != name.rstrip(". ")
                        or dest.resolve().parent != target_root):
                    raise ValueError("产物路径超出目标目录")
                if dest in destinations:
                    raise ValueError(f"同名产物冲突：{name}")
                destinations.add(dest)
                res = self.download_file(
                    remote_path=rpath,
                    local_path=str(target_root),
                    session=s.name,
                    account=aid,
                )
                if res.get("type") == "file":
                    saved_file = Path(str(res.get("local_path") or dest))
                    directory, _, filename = rpath.rpartition("/")
                    digest = self._remote_hashes(s.endpoint, aid, directory or "/", [filename]).get(filename)
                    if not digest or digest != _sha256_file(saved_file):
                        raise ValueError(f"文件校验失败，请重新下载：{name}")
                    res["sha256"] = digest
                downloaded_items.append(res)
            except Exception as exc:
                errors.append({"remote_path": rpath, "error": str(exc)})

        return {
            "ok": len(errors) == 0,
            "files": downloaded_items,
            "errors": errors,
            "session": s.name,
            "account_id": aid,
            "local_dir": str(target_root),
        }

    def delete_file(self, remote_path: str, session: str = "", account: str = "") -> dict[str, Any]:
        s, aid = self.manager.resolve_existing_session(session=session, account=account)
        s, aid = self.manager.refresh_token_if_needed(s, account=aid)
        clean = _clean_remote_path(remote_path)
        if clean in {"/", "/content"}:
            raise ValueError("禁止删除根目录 / 或 /content")
        api_path = clean.lstrip("/")
        endpoint = urljoin(s.url.rstrip("/") + "/", f"api/contents/{quote(api_path, safe='/')}")
        resp = requests.delete(endpoint, headers=_contents_headers(s.token), timeout=30.0)
        if not resp.ok:
            # Fallback via python shutil.rmtree for non-empty directories
            rm_res = self.executor.run_code(
                code=f"import os, shutil; p={clean!r}; shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)",
                session=s.name,
                auto_create=False,
                include_image_preview=False,
                account=aid,
            )
            if not rm_res.get("ok"):
                raise RuntimeError(f"删除 {clean} 失败 (HTTP {resp.status_code})")
        if self.manager.watchdog:
            self.manager.watchdog.mark_active(s.endpoint, aid)
        return {"ok": True, "deleted": clean, "session": s.name, "account_id": aid}
