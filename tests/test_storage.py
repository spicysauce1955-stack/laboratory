import os
from pathlib import Path

import pytest

from lab.storage import R2Store, r2_enabled


class _ResponseLessError(Exception):
    """Not every boto/network exception is a botocore ClientError with a dict `.response` --
    some (and any non-AWS S3-compatible error path, e.g. Cloudflare R2) may set the attribute to
    None outright, or omit "Error" from it. `getattr(e, "response", {})` only falls back to `{}`
    when the attribute is *missing*, not when it's falsy -- so a naive `.get()` chain on it
    crashes with AttributeError instead of reaching the `raise` below (2026-09-05 `queue list`
    incident)."""

    response = None


class _ErrorKeyIsNoneError(Exception):
    def __init__(self) -> None:
        super().__init__("weird error shape")
        self.response = {"Error": None}


class _ErrorKeyIsBareStringError(Exception):
    """Some non-AWS S3-compatible provider (or a genuinely malformed response) may put a bare
    string under "Error" instead of the AWS-shaped {"Code": ..., "Message": ...} dict -- a naive
    `.get("Code")` on that string crashes with AttributeError instead of reaching the `raise`
    below (the same crash class the None-response and None-Error fixes closed, one layer
    deeper)."""

    def __init__(self) -> None:
        super().__init__("weird error shape")
        self.response = {"Error": "AccessDenied"}


class _ResponseIsBareStringError(Exception):
    """A third layer of the same crash class: `.response` can be present-but-truthy while not
    being a dict at all (a bare string), which `getattr(e, "response", None) or {}` doesn't catch
    -- `or {}` only kicks in when `.response` is falsy/missing, so a non-dict-but-truthy
    `.response` still reaches `.get("Error")` and crashes with AttributeError instead of the
    `raise` below (2026-09-06 review, one layer deeper than the Error-is-bare-string fix)."""

    def __init__(self) -> None:
        super().__init__("weird error shape")
        self.response = "not a dict at all"


def test_get_text_reraises_when_error_is_a_bare_string_instead_of_crashing():
    class Client:
        def get_object(self, Bucket: str, Key: str) -> dict:
            raise _ErrorKeyIsBareStringError()

    store = R2Store("https://example.test", "bucket", client=Client())
    with pytest.raises(_ErrorKeyIsBareStringError):
        store.get_text("some/key")


def test_get_text_reraises_when_response_is_a_bare_string_instead_of_crashing():
    class Client:
        def get_object(self, Bucket: str, Key: str) -> dict:
            raise _ResponseIsBareStringError()

    store = R2Store("https://example.test", "bucket", client=Client())
    with pytest.raises(_ResponseIsBareStringError):
        store.get_text("some/key")


def test_get_text_reraises_a_response_less_error_instead_of_crashing():
    class Client:
        def get_object(self, Bucket: str, Key: str) -> dict:
            raise _ResponseLessError("transient failure")

    store = R2Store("https://example.test", "bucket", client=Client())
    with pytest.raises(_ResponseLessError):
        store.get_text("some/key")


def test_get_text_reraises_when_error_key_is_none_instead_of_crashing():
    class Client:
        def get_object(self, Bucket: str, Key: str) -> dict:
            raise _ErrorKeyIsNoneError()

    store = R2Store("https://example.test", "bucket", client=Client())
    with pytest.raises(_ErrorKeyIsNoneError):
        store.get_text("some/key")


@pytest.mark.live_cloud
@pytest.mark.skipif(
    os.environ.get("LAB_TEST_LIVE") != "1" or not r2_enabled(),
    reason="live R2 test: opt in with LAB_TEST_LIVE=1 and a configured LAB_R2_ENDPOINT",
)
def test_r2_round_trip(tmp_path: Path):
    store = R2Store.from_env()
    assert store is not None
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("hello")
    (src / "sub" / "b.txt").write_text("world")

    prefix = "test/pytest-roundtrip"
    assert store.upload_dir(src, prefix) == 2

    dst = tmp_path / "dst"
    assert store.download_dir(prefix, dst) == 2
    assert (dst / "a.txt").read_text() == "hello"
    assert (dst / "sub" / "b.txt").read_text() == "world"

    for key in (f"{prefix}/a.txt", f"{prefix}/sub/b.txt"):
        store._s3.delete_object(Bucket=store.bucket, Key=key)


class _ClientError(Exception):
    """botocore's ClientError shape without importing botocore: `.response["Error"]["Code"]`."""

    def __init__(self, code: str) -> None:
        super().__init__(f"An error occurred ({code}) when calling the HeadObject operation")
        self.response = {"Error": {"Code": code}}


def _head_raising(exc: Exception) -> R2Store:
    class Client:
        def head_object(self, Bucket: str, Key: str) -> dict:
            raise exc

    return R2Store("https://example.test", "bucket", client=Client())


@pytest.mark.parametrize("code", ["404", "NoSuchKey", "NotFound"])
def test_exists_is_false_only_for_a_real_not_found(code: str):
    assert _head_raising(_ClientError(code)).exists("queue/cancelled/reg-a") is False


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionError("Could not connect to the endpoint URL"),  # a network blip
        _ClientError("403"),  # HeadObject permission missing on the token
        _ClientError("AccessDenied"),
        _ClientError("SlowDown"),
        _ResponseLessError("transient failure"),
        _ResponseIsBareStringError(),
    ],
)
def test_exists_reraises_anything_that_is_not_a_not_found(exc: Exception):
    """`exists()` answers the scheduler's race-critical pre-submit cancel/hold re-checks. "I could
    not ask" read as "no marker" made both fail OPEN: a cancel that landed during a network blip,
    or on a token without HeadObject, rented the machine anyway."""
    with pytest.raises(type(exc)):
        _head_raising(exc).exists("queue/cancelled/reg-a")


def test_exists_is_true_when_head_succeeds():
    class Client:
        def head_object(self, Bucket: str, Key: str) -> dict:
            return {}

    assert R2Store("https://example.test", "bucket", client=Client()).exists("k") is True


def _head_answering(answer: object) -> R2Store:
    class Client:
        def head_object(self, Bucket: str, Key: str) -> object:
            return answer

    return R2Store("https://example.test", "bucket", client=Client())


def test_last_modified_reads_the_stores_time_as_utc():
    """The fleet watcher ages a run's ``spec.json`` by it: an aware time comes back in UTC, a
    naive one (some S3 clones) is taken as UTC, and a missing object is ``None``."""
    from datetime import datetime, timedelta, timezone

    at = datetime(2026, 12, 20, 13, 0, tzinfo=timezone(timedelta(hours=1)))
    got = _head_answering({"LastModified": at}).last_modified("k")
    assert got == at and got is not None and got.utcoffset() == timedelta(0)
    naive = datetime(2026, 12, 20, 12, 0)
    assert _head_answering({"LastModified": naive}).last_modified("k") == naive.replace(
        tzinfo=timezone.utc)
    for code in ("404", "NoSuchKey", "NotFound"):
        assert _head_raising(_ClientError(code)).last_modified("k") is None


@pytest.mark.parametrize("answer", [{}, {"LastModified": "2026-12-20T12:00:00Z"}, None])
def test_last_modified_without_a_readable_time_raises(answer: object):
    """An object that exists but whose time cannot be read is never "missing" and never "old":
    either would let the watcher act on a guess."""
    with pytest.raises(ValueError, match="LastModified"):
        _head_answering(answer).last_modified("k")


@pytest.mark.parametrize("exc", [ConnectionError("blip"), _ClientError("403")])
def test_last_modified_reraises_anything_that_is_not_a_not_found(exc: Exception):
    with pytest.raises(type(exc)):
        _head_raising(exc).last_modified("k")


def test_list_times_pages_to_the_end_and_never_returns_a_shorter_list():
    """The fleet watcher picks a run's newest assignments by it: every page is read, a time comes
    back in UTC (``None`` where the listing gives none), and a truncated page with no token to
    the next one raises rather than end the list early."""
    from datetime import datetime, timedelta, timezone

    at = datetime(2026, 12, 20, 13, 0, tzinfo=timezone(timedelta(hours=1)))
    pages = {
        None: {"Contents": [{"Key": "p/a", "LastModified": at}], "IsTruncated": True,
               "NextContinuationToken": "t2"},
        "t2": {"Contents": [{"Key": "p/b"}], "IsTruncated": False},
    }

    class Client:
        def list_objects_v2(self, Bucket: str, Prefix: str, ContinuationToken: str | None = None):
            assert Prefix == "p/"
            return pages[ContinuationToken]

    store = R2Store("https://example.test", "bucket", client=Client())
    got = store.list_times("p/")
    assert got == [("p/a", at), ("p/b", None)]
    assert got[0][1] is not None and got[0][1].utcoffset() == timedelta(0)
    pages["t2"] = {"Contents": [], "IsTruncated": True}
    with pytest.raises(ValueError, match="continuation token"):
        store.list_times("p/")


# -- conditional reads and dated writes (live tasks) ----------------------------------------


def _r2(now=None):
    from fakes.fake_s3 import FakeS3

    return R2Store("https://x.test", "bkt", client=FakeS3(now=now))


def test_get_if_changed_missing_changed_unchanged():
    r2 = _r2()
    r = r2.get_if_changed("a", None, max_bytes=100)
    assert r.status == "missing" and r.data is None
    r2.put_bytes("a", b"one")
    r1 = r2.get_if_changed("a", None, max_bytes=100)
    assert (r1.status, r1.data) == ("changed", b"one") and r1.etag
    assert r2.get_if_changed("a", r1.etag, max_bytes=100).status == "unchanged"
    r2.put_bytes("a", b"two")
    assert r2.get_if_changed("a", r1.etag, max_bytes=100).data == b"two"


def test_get_if_changed_caps_size():
    from lab.storage import ObjectTooLarge

    r2 = _r2()
    r2.put_bytes("big", b"x" * 101)
    with pytest.raises(ObjectTooLarge):
        r2.get_if_changed("big", None, max_bytes=100)


def test_server_time_comes_from_the_date_header():
    from datetime import datetime, timezone

    r2 = _r2(now=lambda: 1_800_000_000.0)
    want = datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc)
    assert r2.put_bytes_dated("k", b"v") == want
    assert r2.get_if_changed("k", None, max_bytes=10).server_time == want
    etag = r2.get_if_changed("k", None, max_bytes=10).etag
    assert r2.get_if_changed("k", etag, max_bytes=10).server_time == want


def test_missing_or_garbled_date_is_none():
    from lab.storage import _response_date

    assert _response_date({}) is None
    assert _response_date({"ResponseMetadata": {"HTTPHeaders": {"date": "not a date"}}}) is None
    assert _response_date(None) is None
