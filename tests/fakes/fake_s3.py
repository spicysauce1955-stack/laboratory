"""Dict-backed fake S3 client (R2Store's boto3 surface), with fake pre-signed URLs."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

FAKE_URL_HOST = "https://presigned.fake.test"


class FakeS3:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def put_object(self, Bucket: str, Key: str, Body: bytes) -> None:
        self.blobs[Key] = Body if isinstance(Body, bytes) else Body.encode()

    def get_object(self, Bucket: str, Key: str) -> dict:
        if Key not in self.blobs:
            raise self._missing()
        return {"Body": io.BytesIO(self.blobs[Key])}

    def delete_object(self, Bucket: str, Key: str) -> None:
        self.blobs.pop(Key, None)

    def head_object(self, Bucket: str, Key: str) -> dict:
        if Key not in self.blobs:
            raise self._missing()
        return {}

    def list_objects_v2(self, Bucket: str, Prefix: str, **kw) -> dict:
        keys = sorted(k for k in self.blobs if k.startswith(Prefix))
        return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}

    def upload_file(self, Filename: str, Bucket: str, Key: str) -> None:
        self.blobs[Key] = Path(Filename).read_bytes()

    def download_file(self, Bucket: str, Key: str, Filename: str) -> None:
        Path(Filename).write_bytes(self.blobs[Key])

    # -- pre-signed URLs: deterministic, and "fetchable" against self.blobs ----------

    def generate_presigned_url(
        self, ClientMethod: str, Params: dict[str, Any], ExpiresIn: int = 3600
    ) -> str:
        return (
            f"{FAKE_URL_HOST}/{Params['Bucket']}/{Params['Key']}"
            f"?method={ClientMethod}&expires={ExpiresIn}&sig=fake"
        )

    @staticmethod
    def _key_of(url: str) -> tuple[str, str]:
        u = urlparse(url)
        q = parse_qs(u.query)
        return u.path.lstrip("/").split("/", 1)[1], q["method"][0]

    def fetch_url(self, url: str) -> bytes:
        key, method = self._key_of(url)
        assert method == "get_object", f"GET on a {method} URL"
        if key not in self.blobs:
            raise self._missing()
        return self.blobs[key]

    def put_url(self, url: str, data: bytes) -> None:
        key, method = self._key_of(url)
        assert method == "put_object", f"PUT on a {method} URL"
        self.blobs[key] = data

    @staticmethod
    def _missing() -> Exception:
        import botocore.exceptions

        return botocore.exceptions.ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
