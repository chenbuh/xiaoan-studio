"""Optional S3-compatible RustFS object storage adapter."""
from __future__ import annotations
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

class S3MediaStore:
    """S3-compatible media mirror; local workspace remains the hot cache/fallback."""
    def __init__(self, client: Any = None) -> None:
        def setting(primary: str, legacy: str, default: str = "") -> str:
            return (os.environ.get(primary) or os.environ.get(legacy) or default).strip()
        self.endpoint = setting("XIAOAN_S3_ENDPOINT", "RUSTFS_S3_ENDPOINT")
        self.bucket = setting("XIAOAN_S3_BUCKET", "RUSTFS_S3_BUCKET")
        self.access_key = setting("XIAOAN_S3_ACCESS_KEY", "RUSTFS_ACCESS_KEY")
        self.secret_key = setting("XIAOAN_S3_SECRET_KEY", "RUSTFS_SECRET_KEY")
        self.region = setting("XIAOAN_S3_REGION", "RUSTFS_S3_REGION", "us-east-1")
        supplied = (self.endpoint, self.bucket, self.access_key, self.secret_key)
        if any(supplied) and not all(supplied):
            raise RuntimeError("RustFS config incomplete: set endpoint, bucket, access key and secret key together")
        self.enabled = all(supplied)
        self.client = client
        if self.enabled and self.client is None:
            from urllib.parse import urlparse
            parsed = urlparse(self.endpoint)
            if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
                raise RuntimeError("XIAOAN_S3_ENDPOINT must be an HTTP(S) S3 API endpoint without embedded credentials")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,62}", self.bucket):
                raise RuntimeError("XIAOAN_S3_BUCKET has an invalid bucket name")
            try:
                import boto3
                from botocore.config import Config
            except ImportError as exc:
                raise RuntimeError("RustFS is configured but boto3 is missing; install requirements-rustfs.txt") from exc
            self.client = boto3.client(
                "s3", endpoint_url=self.endpoint, region_name=self.region,
                aws_access_key_id=self.access_key, aws_secret_access_key=self.secret_key,
                config=Config(s3={"addressing_style": "path"}, connect_timeout=10, read_timeout=600, retries={"max_attempts": 3}),
            )

    @staticmethod
    def key(user_id: str, relative_path: str) -> str:
        uid = str(user_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid):
            raise ValueError("invalid media owner")
        if "\\" in str(relative_path):
            raise ValueError("invalid media object path")
        path = PurePosixPath(str(relative_path))
        if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
            raise ValueError("invalid media object path")
        return "/".join(("users", uid, *path.parts))

    def put_file(self, user_id: str, relative_path: str, path: Path, content_type: str = "application/octet-stream") -> str:
        if not self.enabled or not self.client:
            return ""
        key = self.key(user_id, relative_path)
        self.client.upload_file(str(path), self.bucket, key, ExtraArgs={"ContentType": content_type})
        return key

    def restore_file(self, user_id: str, relative_path: str, path: Path) -> bool:
        if not self.enabled or not self.client:
            return False
        from botocore.exceptions import ClientError
        key = self.key(user_id, relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".xiaoan-download")
        try:
            self.client.download_file(self.bucket, key, str(tmp))
            os.replace(tmp, path)
            return True
        except ClientError as exc:
            tmp.unlink(missing_ok=True)
            code = str((exc.response.get("Error") or {}).get("Code") or "")
            if code in {"NoSuchKey", "404", "NotFound"}:
                return False
            raise
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def delete(self, user_id: str, relative_path: str) -> None:
        if self.enabled and self.client:
            self.client.delete_object(Bucket=self.bucket, Key=self.key(user_id, relative_path))

    def move(self, user_id: str, old_relative: str, new_relative: str) -> None:
        if not self.enabled or not self.client:
            return
        old_key, new_key = self.key(user_id, old_relative), self.key(user_id, new_relative)
        self.client.copy_object(Bucket=self.bucket, Key=new_key, CopySource={"Bucket": self.bucket, "Key": old_key})
        self.client.delete_object(Bucket=self.bucket, Key=old_key)
