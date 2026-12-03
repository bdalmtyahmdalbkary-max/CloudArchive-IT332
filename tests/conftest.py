"""Shared fixtures for the CloudArchive test suite.

Environment variables are assigned *before* ``app.config`` is imported because
``Config`` reads the environment once, when the class body is executed. Setting
``os.environ`` inside a fixture would therefore be too late and would silently
leave every test pointing at the real bucket name.

The suite never contacts AWS. ``FakeS3`` implements exactly the boto3 surface
that ``S3Service`` uses, so the production code path (including pagination,
error classification and presigning) is exercised without network access.
"""

import io
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_BUCKET = "cloudarchive-test-bucket"
TEST_TOKEN = "unit-test-internal-token-0123456789abcdef"

# Deliberately assigned, not setdefault: the suite must be deterministic even if
# the developer's shell exports a real S3_BUCKET or a peer list.
os.environ["ENVIRONMENT"] = "development"
os.environ["S3_BUCKET"] = TEST_BUCKET
os.environ["AWS_REGION"] = "us-east-1"
os.environ["NODE_ID"] = "node1"
os.environ["NODE_PRIORITY"] = "10"
os.environ["PEERS"] = ""
os.environ["PEER_PRIORITIES"] = ""
os.environ["INTERNAL_TOKEN"] = TEST_TOKEN
os.environ["HEARTBEAT_INTERVAL_SECONDS"] = "1"
os.environ["FAILURE_TIMEOUT_SECONDS"] = "2"
os.environ["ELECTION_TIMEOUT_SECONDS"] = "3"
os.environ.pop("MAX_UPLOAD_MB", None)
os.environ.pop("WERKZEUG_RUN_MAIN", None)

import pytest  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402

from app.config import Config  # noqa: E402
from app.distributed import bully  # noqa: E402
from app.distributed.node import node_state  # noqa: E402
from app.services.document_service import document_service  # noqa: E402


# ---------------------------------------------------------------------------
# In-memory S3
# ---------------------------------------------------------------------------


def client_error(code: str, status: int, operation: str = "S3Operation") -> ClientError:
    """Build the error shape boto3 raises, so ``classify()`` sees a real one."""
    return ClientError(
        {
            "Error": {"Code": code, "Message": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        operation,
    )


class FakeS3:
    """Thread-safe, in-memory stand-in for the S3 API surface we depend on."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}
        self.encryption: dict[str, str] = {}
        self.fail_upload: Exception | None = None
        self.fail_head: Exception | None = None
        self.fail_presign: Exception | None = None
        # True -> AccessDenied (403); an exception instance -> that failure (503).
        self.fail_list: bool | Exception = False

    # -- helpers used by tests ------------------------------------------

    def keys(self) -> list[str]:
        with self.lock:
            return sorted(self.objects)

    def seed_json(self, key: str, payload: dict) -> None:
        with self.lock:
            self.objects[key] = json.dumps(payload).encode("utf-8")
            self.content_types[key] = "application/json"

    def read_json(self, key: str) -> dict:
        with self.lock:
            return json.loads(self.objects[key])

    # -- boto3 client surface -------------------------------------------

    def client(self) -> "FakeS3Client":
        return FakeS3Client(self)


class _FakeBody:
    def __init__(self, payload: bytes) -> None:
        self._buffer = io.BytesIO(payload)

    def read(self) -> bytes:
        return self._buffer.read()


class _FakePaginator:
    def __init__(self, store: FakeS3) -> None:
        self._store = store

    def paginate(self, Bucket: str, Prefix: str = "**init**"):  # noqa: N803
        if self._store.fail_list:
            # ``fail_list`` may be True (denied) or a specific exception, so a
            # test can choose between the 403 and the 503 branch.
            if isinstance(self._store.fail_list, BaseException):
                raise self._store.fail_list
            raise client_error("AccessDenied", 403, "ListObjectsV2")
        with self._store.lock:
            keys = [key for key in sorted(self._store.objects) if key.startswith(Prefix)]
        yield {"Contents": [{"Key": key} for key in keys]}


class FakeS3Client:
    def __init__(self, store: FakeS3) -> None:
        self._store = store

    def upload_fileobj(self, fileobj, bucket, key, ExtraArgs=None):  # noqa: N803
        if self._store.fail_upload:
            raise self._store.fail_upload
        payload = fileobj.read()
        with self._store.lock:
            self._store.objects[key] = payload
            self._store.content_types[key] = (ExtraArgs or {}).get("ContentType", "")
            self._store.encryption[key] = (ExtraArgs or {}).get("ServerSideEncryption", "")

    def head_object(self, Bucket, Key):  # noqa: N803
        if self._store.fail_head:
            raise self._store.fail_head
        with self._store.lock:
            if Key not in self._store.objects:
                raise client_error("NoSuchKey", 404, "HeadObject")
            size = len(self._store.objects[Key])
            content_type = self._store.content_types.get(Key, "")
            encryption = self._store.encryption.get(Key)
        return {
            "ContentLength": size,
            "ETag": f'"{abs(hash(Key)):032x}"',
            "ContentType": content_type,
            "ServerSideEncryption": encryption,
        }

    def delete_object(self, Bucket, Key):  # noqa: N803
        with self._store.lock:
            self._store.objects.pop(Key, None)
        return {"ResponseMetadata": {"HTTPStatusCode": 204}}

    def put_object(self, Bucket, Key, Body, ContentType=None, ServerSideEncryption=None):  # noqa: N803
        if self._store.fail_upload:
            raise self._store.fail_upload
        with self._store.lock:
            self._store.objects[Key] = bytes(Body)
            self._store.content_types[Key] = ContentType or ""
            self._store.encryption[Key] = ServerSideEncryption or ""
        return {"ETag": '"fake"'}

    def get_object(self, Bucket, Key):  # noqa: N803
        with self._store.lock:
            if Key not in self._store.objects:
                raise client_error("NoSuchKey", 404, "GetObject")
            payload = self._store.objects[Key]
        return {"Body": _FakeBody(payload)}

    def get_paginator(self, name):
        assert name == "list_objects_v2", name
        return _FakePaginator(self._store)

    def head_bucket(self, Bucket):  # noqa: N803
        if self._store.fail_head:
            raise self._store.fail_head
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def generate_presigned_url(self, operation, Params=None, ExpiresIn=None):  # noqa: N803
        if self._store.fail_presign:
            raise self._store.fail_presign
        params = Params or {}
        disposition = params.get("ResponseContentDisposition", "")
        return (
            f"https://{params.get('Bucket')}.s3.amazonaws.com/{params.get('Key')}"
            f"?X-Amz-Expires={ExpiresIn}&response-content-disposition={disposition}"
        )


class FakeSTS:
    def get_caller_identity(self):
        return {
            "Arn": "arn:aws:sts::123456789012:assumed-role/CloudArchiveEC2Role/i-0123456789abcdef0",
            "Account": "123456789012",
        }


class FakeBoto3:
    """Replacement for the imported ``boto3`` module inside s3_service."""

    def __init__(self, store: FakeS3) -> None:
        self._store = store

    def client(self, service_name, **_kwargs):
        if service_name == "sts":
            return FakeSTS()
        assert service_name == "s3", service_name
        return self._store.client()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def make_config(**overrides) -> type[Config]:
    """Build a Config subclass so no global state is mutated between tests."""
    attributes = {
        "ENVIRONMENT": "development",
        "NODE_ID": "node1",
        "NODE_PRIORITY": 10,
        "PEERS": [],
        "PEER_PRIORITIES": {},
        "S3_BUCKET": TEST_BUCKET,
        "S3_REGION": "us-east-1",
        "DOC_PREFIX": "documents/",
        "META_PREFIX": "meta/",
        "INTERNAL_TOKEN": TEST_TOKEN,
        "ADMIN_TOKEN": TEST_TOKEN,
        "HEARTBEAT_INTERVAL": 1,
        "FAILURE_TIMEOUT": 2,
        "ELECTION_TIMEOUT": 3,
        "MAX_CONTENT_LENGTH": 25 * 1024 * 1024,
    }
    attributes.update(overrides)
    return type("TestConfig", (Config,), attributes)


@pytest.fixture
def s3(monkeypatch):
    """Route every S3/STS call made by the service layer to FakeS3."""
    store = FakeS3()
    monkeypatch.setattr("app.services.s3_service.boto3", FakeBoto3(store))
    return store


@pytest.fixture(autouse=True)
def clean_state():
    """Cluster state is a process singleton; reset it so tests stay independent."""
    node_state.log_message  # touch the singleton to make the dependency explicit
    with node_state._lock:  # noqa: SLF001 - test-only reset
        node_state._messages.clear()
    with document_service._activity_lock:  # noqa: SLF001 - test-only reset
        document_service._activity.clear()
    bully._last_escalation.clear()
    yield


@pytest.fixture
def application(s3, monkeypatch):
    """Single-node app. The heartbeat supervisor is disabled in unit tests."""
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)
    app = create_app(make_config())
    app.config.update(TESTING=True)
    return app


@pytest.fixture
def client(application):
    return application.test_client()


@pytest.fixture
def client_factory(application):
    """One test client per thread: a Flask test client is not shared safely."""

    def build():
        return application.test_client()

    return build


@pytest.fixture
def two_node(s3, monkeypatch):
    """App configured as node1 (priority 10) with node2 (priority 20) as peer."""
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)
    app = create_app(
        make_config(
            PEERS=["http://node2:5000"],
            PEER_PRIORITIES={"http://node2:5000": 20},
        )
    )
    app.config.update(TESTING=True)
    return app


@pytest.fixture
def auth_headers():
    return {"X-Internal-Token": TEST_TOKEN}


@pytest.fixture
def admin_headers():
    """Operator credential for /api/admin/* and the manual election."""
    return {"X-Admin-Token": TEST_TOKEN}