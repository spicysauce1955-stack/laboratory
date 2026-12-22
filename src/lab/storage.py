"""Durable artifact storage on Cloudflare R2 (S3-compatible) — the canonical store so artifacts
survive instance teardown (research/15, FR-E).

Optional: enabled only when ``LAB_R2_ENDPOINT`` is set and credentials are available (the
``~/.cloudflare/r2.credentials`` AWS-format file, or AWS_* env vars). When disabled, the lab falls
back to local-only artifacts. Config (env):

    LAB_R2_ENDPOINT   https://<account>.r2.cloudflarestorage.com   (required to enable)
    LAB_R2_BUCKET     bucket name (default "lab-artifacts")
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Literal

R2_CREDENTIALS_FILE = Path.home() / ".cloudflare" / "r2.credentials"
DEFAULT_BUCKET = "lab-artifacts"


def _error_code(e: BaseException) -> str | None:
    """The S3 error code a boto exception carries, or None. Never raises.

    getattr's default only applies when the attribute is *missing* — a `.response` (or nested
    "Error") that is present-but-None (some non-ClientError boto/network exceptions, or a non-AWS
    S3-compatible error body) would otherwise crash the caller's handler with AttributeError
    instead of its own re-raise (2026-09-05 `queue list` incident). `.response` itself can be
    present-but-not-a-dict (a bare string), and so can `Error` — both read as "no recognized
    error code" rather than crashing on `.get()`.
    """
    response = getattr(e, "response", None) or {}
    error = response.get("Error") if isinstance(response, dict) else None
    error = error or {}
    code = error.get("Code") if isinstance(error, dict) else None
    return str(code) if code is not None else None


def _utc(at: datetime) -> datetime:
    """``at`` in UTC; a naive time (some S3 clones) is taken as UTC."""
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)


def r2_enabled() -> bool:
    """True if R2 is configured (endpoint + some credential source)."""
    if not os.environ.get("LAB_R2_ENDPOINT"):
        return False
    return bool(os.environ.get("AWS_ACCESS_KEY_ID")) or R2_CREDENTIALS_FILE.exists()


class ObjectTooLarge(ValueError):
    """An object larger than the caller allowed (:meth:`R2Store.get_to_file`,
    :meth:`R2Store.get_bytes`)."""


@dataclass(frozen=True)
class CondRead:
    """The outcome of a conditional read (:meth:`R2Store.get_if_changed`). ``server_time`` is the
    response's ``Date`` header, UTC-aware, or None when absent or unparsable."""

    status: Literal["missing", "unchanged", "changed"]
    data: bytes | None
    etag: str | None
    server_time: datetime | None


def _response_date(response: Any) -> datetime | None:
    """The ``Date`` header of a boto response (or a ClientError's ``response``), UTC-aware.
    Never raises: a missing or unparsable header is None."""
    try:
        meta = response.get("ResponseMetadata") or {}
        headers = meta.get("HTTPHeaders") or {}
        raw = headers.get("date")
        if not raw:
            return None
        return _utc(parsedate_to_datetime(str(raw)))
    except Exception:  # noqa: BLE001 — a clock hint must never fail the read it rides on
        return None


class R2Store:
    def __init__(
        self,
        endpoint: str,
        bucket: str = DEFAULT_BUCKET,
        client: Any | None = None,
        *,
        config: Any | None = None,
    ) -> None:
        """``config``: a ``botocore.config.Config`` for the client built here (timeouts,
        retries); ignored when ``client`` is given."""
        self.bucket = bucket
        if client is not None:
            self._s3 = client
            return
        import boto3  # type: ignore[import-untyped]

        # Let boto3 read the R2 creds file unless AWS creds are already in the env.
        if not os.environ.get("AWS_ACCESS_KEY_ID") and R2_CREDENTIALS_FILE.exists():
            os.environ.setdefault("AWS_SHARED_CREDENTIALS_FILE", str(R2_CREDENTIALS_FILE))
        self._s3 = boto3.client("s3", endpoint_url=endpoint, region_name="auto", config=config)

    @classmethod
    def from_env(cls, *, config: Any | None = None) -> R2Store | None:
        endpoint = os.environ.get("LAB_R2_ENDPOINT")
        if not endpoint:
            return None
        if config is None:
            return cls(endpoint, os.environ.get("LAB_R2_BUCKET", DEFAULT_BUCKET))
        return cls(endpoint, os.environ.get("LAB_R2_BUCKET", DEFAULT_BUCKET), config=config)

    def uri(self, prefix: str) -> str:
        return f"r2://{self.bucket}/{prefix}"

    def upload_dir(self, local_dir: Path, prefix: str) -> int:
        """Upload every regular file under ``local_dir`` to ``<bucket>/<prefix>/...``; returns
        the count.

        Symlinks are never followed — neither a linked file nor a linked directory. The dir this
        uploads is a job's output, rsynced down from a rented box we do not control, and
        ``rsync -a`` reproduces links verbatim: a hostile host that plants
        ``results.csv -> ~/.ssh/sky-key`` would otherwise get the *supervisor's* private key
        uploaded to R2 and from there into ``lab export`` bundles. The type check is ``lstat``,
        so a FIFO or device node is skipped too. (Checked by path, then uploaded by path: this
        runs after the final rsync, when nothing else writes the dir, so there is no window.)
        """
        local_dir = Path(local_dir)
        files: list[Path] = []
        for root, dirs, names in os.walk(local_dir, followlinks=False):
            # os.walk lists a linked dir under `dirs` but, with followlinks=False, never enters it.
            dirs.sort()
            for name in names:
                f = Path(root) / name
                try:
                    if stat.S_ISREG(f.lstat().st_mode):
                        files.append(f)
                except OSError:
                    continue
        count = 0
        for f in sorted(files):
            key = f"{prefix}/{f.relative_to(local_dir).as_posix()}"
            self._s3.upload_file(str(f), self.bucket, key)
            count += 1
        return count

    def download_dir(self, prefix: str, local_dir: Path) -> int:
        """Download ``<bucket>/<prefix>/...`` into ``local_dir``; returns the count."""
        local_dir = Path(local_dir)
        local_dir.mkdir(parents=True, exist_ok=True)
        count = 0
        token: str | None = None
        while True:
            kwargs = {"Bucket": self.bucket, "Prefix": f"{prefix}/"}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self._s3.list_objects_v2(**kwargs)
            for obj in resp.get("Contents", []):
                rel = obj["Key"][len(prefix) + 1 :]
                if not rel:
                    continue
                dest = local_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                self._s3.download_file(self.bucket, obj["Key"], str(dest))
                count += 1
            if resp.get("IsTruncated"):
                token = resp.get("NextContinuationToken")
            else:
                return count

    # -- generic single-object ops -----------------------------------------------

    def put_bytes(self, key: str, data: bytes) -> None:
        self._s3.put_object(Bucket=self.bucket, Key=key, Body=data)

    def put_bytes_dated(self, key: str, data: bytes) -> datetime | None:
        """Write the object; the PUT response's ``Date`` (R2's clock), or None if unreadable."""
        response = self._s3.put_object(Bucket=self.bucket, Key=key, Body=data)
        return _response_date(response)

    def get_if_changed(self, key: str, etag: str | None, *, max_bytes: int) -> CondRead:
        """Read ``key`` unless its ETag is still ``etag`` (``unchanged``, no body transferred).
        A missing key is ``missing``; an object past ``max_bytes`` raises
        :class:`ObjectTooLarge` like :meth:`get_bytes`."""
        kwargs: dict[str, Any] = {"Bucket": self.bucket, "Key": key}
        if etag is not None:
            kwargs["IfNoneMatch"] = etag
        try:
            response = self._s3.get_object(**kwargs)
        except Exception as e:  # noqa: BLE001 — boto raises dynamic ClientError subclasses
            code = _error_code(e)
            if code in ("304", "NotModified"):
                return CondRead("unchanged", None, etag, _response_date(getattr(e, "response", None)))
            if "NoSuchKey" in str(e) or code in ("NoSuchKey", "404"):
                return CondRead("missing", None, None, None)
            raise
        stream = response["Body"]
        chunks: list[bytes] = []
        size = 0
        try:
            while True:
                chunk = stream.read(1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise ObjectTooLarge(f"{key} is larger than {max_bytes:,} bytes")
                chunks.append(chunk)
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                close()
        new_etag = response.get("ETag")
        return CondRead(
            "changed", b"".join(chunks), str(new_etag) if new_etag else None,
            _response_date(response),
        )

    def put_text(self, key: str, text: str) -> None:
        self.put_bytes(key, text.encode())

    def get_text(self, key: str) -> str | None:
        """The object's text, or None if the key doesn't exist."""
        try:
            body: bytes = self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except Exception as e:  # noqa: BLE001 — boto raises dynamic ClientError subclasses
            if "NoSuchKey" in str(e) or _error_code(e) in ("NoSuchKey", "404"):
                return None
            raise
        return body.decode()

    def get_bytes(self, key: str, *, max_bytes: int | None = None) -> bytes | None:
        """The object's bytes, or None if the key doesn't exist. With ``max_bytes``, an object
        larger than that raises :class:`ObjectTooLarge`, read no further than the first chunk
        past it (a host-written object is never trusted to be small)."""
        try:
            if max_bytes is None:
                body: bytes = self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
                return body
            stream = self._s3.get_object(Bucket=self.bucket, Key=key)["Body"]
        except Exception as e:  # noqa: BLE001 — boto raises dynamic ClientError subclasses
            if "NoSuchKey" in str(e) or _error_code(e) in ("NoSuchKey", "404"):
                return None
            raise
        chunks: list[bytes] = []
        size = 0
        try:
            while True:
                chunk = stream.read(1 << 16)
                if not chunk:
                    return b"".join(chunks)
                size += len(chunk)
                if size > max_bytes:
                    raise ObjectTooLarge(f"{key} is larger than {max_bytes:,} bytes")
                chunks.append(chunk)
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                close()

    def get_to_file(self, key: str, dest: Path, *, max_bytes: int | None = None) -> int | None:
        """Stream the object to ``dest`` (never whole in memory): its size, or ``None`` if the
        key doesn't exist. More than ``max_bytes`` raises :class:`ObjectTooLarge`; on any
        failure the partial file is removed."""
        try:
            body = self._s3.get_object(Bucket=self.bucket, Key=key)["Body"]
        except Exception as e:  # noqa: BLE001 — boto raises dynamic ClientError subclasses
            if "NoSuchKey" in str(e) or _error_code(e) in ("NoSuchKey", "404"):
                return None
            raise
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        try:
            with dest.open("wb") as f:
                while True:
                    chunk = body.read(1 << 20)
                    if not chunk:
                        break
                    size += len(chunk)
                    if max_bytes is not None and size > max_bytes:
                        raise ObjectTooLarge(f"{key} is larger than {max_bytes:,} bytes")
                    f.write(chunk)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
        return size

    def presigned_url(
        self, key: str, method: Literal["get_object", "put_object"], expires_s: int
    ) -> str:
        """A time-limited URL for one object and one method (SigV4 caps validity at 7 days)."""
        if not 0 < expires_s <= 604800:
            raise ValueError(f"expires_s must be in 1..604800 (7 days), got {expires_s}")
        url: str = self._s3.generate_presigned_url(
            method, Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=expires_s
        )
        return url

    def exists(self, key: str) -> bool:
        """True if the object exists, False only when the store *says* it does not.

        Every other failure — a network blip, a token without HeadObject (403), throttling — is
        re-raised, never answered with False. The callers that matter are the scheduler's fresh
        pre-submit cancel/hold re-checks (spec §5), where False means "go ahead and rent the
        machine": an "I could not ask" read as "no marker" made both fail open. A HEAD has no
        body, so botocore reports a missing key as the bare status code ``"404"``.
        """
        try:
            self._s3.head_object(Bucket=self.bucket, Key=key)
        except Exception as e:  # noqa: BLE001 — boto raises dynamic ClientError subclasses
            if _error_code(e) in ("404", "NoSuchKey", "NotFound"):
                return False
            raise
        return True

    def last_modified(self, key: str) -> datetime | None:
        """When the object was last written, by the store's own clock (a HEAD's
        ``LastModified``, as UTC); ``None`` only when the store *says* there is no such object.

        Every other failure re-raises, as :meth:`exists` does -- and so does an answer that
        carries no readable time (:class:`ValueError`): an object that exists must never read as
        missing, nor as written at some made-up time. The fleet watcher (``lab.fleet.watch``)
        reads a run's ``spec.json`` age with it, where a wrong "missing" or "old" ends machines.
        """
        try:
            head = self._s3.head_object(Bucket=self.bucket, Key=key)
        except Exception as e:  # noqa: BLE001 — boto raises dynamic ClientError subclasses
            if _error_code(e) in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        at = head.get("LastModified") if isinstance(head, dict) else None
        if not isinstance(at, datetime):
            raise ValueError(f"{key}: the store's answer carries no LastModified")
        return _utc(at)

    def list_times(self, prefix: str) -> list[tuple[str, datetime | None]]:
        """Every key under ``prefix`` with its ``LastModified`` (UTC; ``None`` for an entry
        the listing gives no time for), in the store's order, paging to the end. A page that
        fails raises: never a shorter list."""
        out: list[tuple[str, datetime | None]] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self._s3.list_objects_v2(**kwargs)
            for o in resp.get("Contents", []):
                at = o.get("LastModified")
                out.append((o["Key"], _utc(at) if isinstance(at, datetime) else None))
            if not resp.get("IsTruncated"):
                return out
            token = resp.get("NextContinuationToken")
            if not token:
                raise ValueError(f"listing {prefix}: a truncated page with no continuation token")

    def delete(self, key: str) -> None:
        self._s3.delete_object(Bucket=self.bucket, Key=key)

    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self._s3.list_objects_v2(**kwargs)
            keys += [o["Key"] for o in resp.get("Contents", [])]
            if not resp.get("IsTruncated"):
                return keys
            token = resp.get("NextContinuationToken")

    def upload_file(self, local: Path, key: str) -> None:
        self._s3.upload_file(str(local), self.bucket, key)

    def download_file(self, key: str, local: Path) -> None:
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        self._s3.download_file(self.bucket, key, str(local))
