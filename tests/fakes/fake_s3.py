"""Dict-backed fake S3 client (R2Store's boto3 surface), with fake pre-signed URLs.

Every write through the client or a pre-signed PUT stamps the object's ``LastModified`` with
:attr:`FakeS3.now` (the real clock unless a test sets its own), and a HEAD answers it, as S3 and
R2 do, and so does a listing's entry. A blob set directly in :attr:`FakeS3.blobs` has none:
its HEAD and its listing entry carry no time."""

from __future__ import annotations

import hashlib
import io
import time
from email.utils import formatdate
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

FAKE_URL_HOST = "https://presigned.fake.test"


class FakeS3:
    def __init__(self, now: Callable[[], float] | None = None) -> None:
        # ``now`` is the *server clock* in epoch seconds, answered as the ``Date`` header of
        # every response (real R2 does). ``self.now`` below stays the LastModified datetime clock.
        self.clock: Callable[[], float] = now or time.time
        self.blobs: dict[str, bytes] = {}
        self.mtimes: dict[str, datetime] = {}
        self.now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def _wrote(self, key: str, data: bytes) -> None:
        self.blobs[key] = data
        self.mtimes[key] = self.now()

    @staticmethod
    def _etag(data: bytes) -> str:
        return f'"{hashlib.md5(data).hexdigest()}"'  # noqa: S324 — an ETag, not security

    def _meta(self, etag: str | None = None) -> dict:
        headers = {"date": formatdate(self.clock(), usegmt=True)}
        if etag is not None:
            headers["etag"] = etag
        return {"HTTPHeaders": headers}

    def put_object(self, Bucket: str, Key: str, Body: bytes) -> dict:
        data = Body if isinstance(Body, bytes) else Body.encode()
        self._wrote(Key, data)
        etag = self._etag(data)
        return {"ETag": etag, "ResponseMetadata": self._meta(etag)}

    def get_object(self, Bucket: str, Key: str, IfNoneMatch: str | None = None) -> dict:
        if Key not in self.blobs:
            raise self._missing()
        etag = self._etag(self.blobs[Key])
        if IfNoneMatch is not None and IfNoneMatch == etag:
            import botocore.exceptions

            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "304", "Message": "Not Modified"},
                 "ResponseMetadata": self._meta(etag)},
                "GetObject",
            )
        return {"Body": io.BytesIO(self.blobs[Key]), "ETag": etag,
                "ResponseMetadata": self._meta(etag)}

    def delete_object(self, Bucket: str, Key: str) -> None:
        self.blobs.pop(Key, None)
        self.mtimes.pop(Key, None)

    def head_object(self, Bucket: str, Key: str) -> dict:
        if Key not in self.blobs:
            raise self._missing()
        return {"LastModified": self.mtimes[Key]} if Key in self.mtimes else {}

    def list_objects_v2(self, Bucket: str, Prefix: str, **kw) -> dict:
        keys = sorted(k for k in self.blobs if k.startswith(Prefix))
        return {"Contents": [{"Key": k, **({"LastModified": self.mtimes[k]}
                                          if k in self.mtimes else {})} for k in keys],
                "IsTruncated": False}

    def upload_file(self, Filename: str, Bucket: str, Key: str) -> None:
        self._wrote(Key, Path(Filename).read_bytes())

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
        self._wrote(key, data)

    @staticmethod
    def _missing() -> Exception:
        import botocore.exceptions

        return botocore.exceptions.ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
