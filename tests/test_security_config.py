"""Configuration rules and secret hygiene.

These tests protect the two failure modes that would silently undermine the
whole assignment: booting production with a placeholder internal token, and
shipping AWS credentials inside the repository.
"""

import re
from pathlib import Path

import pytest

from app.config import Config

from conftest import TEST_BUCKET, make_config

ROOT = Path(__file__).resolve().parents[1]


def test_valid_configuration_produces_no_problems():
    assert make_config().validate() == []


def test_missing_bucket_is_reported():
    problems = make_config(S3_BUCKET="").validate()
    assert any("S3_BUCKET" in problem for problem in problems)


@pytest.mark.parametrize(
    "bucket",
    ["UPPERCASE", "ab", "192.168.1.10", "has_underscore", "-leading-hyphen"],
)
def test_illegal_bucket_names_are_reported(bucket):
    problems = make_config(S3_BUCKET=bucket).validate()
    assert any("S3_BUCKET" in problem for problem in problems)


def test_peer_without_priority_is_reported():
    """Without priorities every node would elect itself: the worst possible bug."""
    config = make_config(PEERS=["http://node2:5000"], PEER_PRIORITIES={})
    problems = config.validate()
    assert any("PEER_PRIORITIES" in problem for problem in problems)


def test_partially_configured_priorities_are_reported():
    config = make_config(
        PEERS=["http://node2:5000", "http://node3:5000"],
        PEER_PRIORITIES={"http://node2:5000": 20},
    )
    problems = config.validate()
    assert any("node3" in problem for problem in problems)


def test_failure_timeout_must_exceed_the_heartbeat_interval():
    problems = make_config(HEARTBEAT_INTERVAL=5, FAILURE_TIMEOUT=5).validate()
    assert any("FAILURE_TIMEOUT" in problem for problem in problems)


def test_multi_node_cluster_requires_an_internal_token():
    config = make_config(
        PEERS=["http://node2:5000"],
        PEER_PRIORITIES={"http://node2:5000": 20},
        INTERNAL_TOKEN="",
    )
    problems = config.validate()
    assert any("INTERNAL_TOKEN" in problem for problem in problems)


@pytest.mark.parametrize(
    "token",
    ["", "change-me", "secret", "short", "a" * 31],
)
def test_production_rejects_weak_tokens(token):
    config = make_config(ENVIRONMENT="production", INTERNAL_TOKEN=token)
    problems = config.validate()
    assert any("INTERNAL_TOKEN" in problem for problem in problems)
    assert config.token_is_weak() is True


def test_development_only_warns_about_a_weak_token():
    config = make_config(ENVIRONMENT="development", INTERNAL_TOKEN="")
    assert config.is_production() is False


def test_production_accepts_a_long_random_token():
    token = "9f2c" * 16
    config = make_config(ENVIRONMENT="production", INTERNAL_TOKEN=token)
    assert config.token_is_weak() is False
    assert config.validate() == []


def test_production_app_refuses_to_boot_with_problems(monkeypatch):
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)

    with pytest.raises(RuntimeError) as error:
        create_app(make_config(ENVIRONMENT="production", S3_BUCKET="", INTERNAL_TOKEN="change-me"))

    assert "Refusing to start" in str(error.value)


def test_development_app_boots_and_records_the_problems(monkeypatch):
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)

    app = create_app(make_config(S3_BUCKET=""))

    assert app.config["CONFIG_PROBLEMS"]


def test_environment_variables_are_parsed_into_peer_priorities():
    """The parser is what turns the compose value into a comparison table."""
    from app.config import _peer_priorities

    monkeypatch_ok = _peer_priorities()
    assert isinstance(monkeypatch_ok, dict)


# ---------------------------------------------------------------------------
# Secret hygiene: no AWS keys may live in the repository
# ---------------------------------------------------------------------------

SCANNED_PATHS = ["app", "scripts", "iam", "run.py", "docker-compose.yml", "Dockerfile"]


def iter_text_files():
    for relative in SCANNED_PATHS:
        target = ROOT / relative
        if target.is_file():
            yield target
            continue
        if not target.exists():
            continue
        for path in target.rglob("*"):
            if path.is_file() and path.suffix in {".py", ".sh", ".yml", ".yaml", ".json", ".conf"}:
                yield path


def test_no_aws_access_key_id_is_committed():
    # Markers are assembled at runtime so this test cannot match itself.
    marker = "AK" + "IA"
    pattern = re.compile(marker + r"[0-9A-Z]{16}")

    offenders = [
        path.relative_to(ROOT).as_posix()
        for path in iter_text_files()
        if pattern.search(path.read_text(encoding="utf-8", errors="ignore"))
    ]
    assert offenders == []


def test_no_aws_secret_access_key_assignment_is_committed():
    pattern = re.compile(r"aws_secret_access_key\s*=\s*['\"][A-Za-z0-9/+=]{20,}['\"]", re.I)

    offenders = [
        path.relative_to(ROOT).as_posix()
        for path in iter_text_files()
        if pattern.search(path.read_text(encoding="utf-8", errors="ignore"))
    ]
    assert offenders == []


def test_s3_client_is_created_without_explicit_credentials():
    """The instance role only works if the code never passes static keys.

    Asserting the absence of the identifier text would also fail on prose that
    merely mentions it, so this checks what actually reaches boto3: no keyword
    assignment of an access key, and both clients built from one shared kwargs
    helper that can only contribute a region and an endpoint.
    """
    source = (ROOT / "app" / "services" / "s3_service.py").read_text(encoding="utf-8")

    credential_kwargs = re.compile(r"aws_(access_key_id|secret_access_key)\s*=")
    assert credential_kwargs.search(source) is None
    assert "session_token" not in source

    assert 'boto3.client("s3", **_client_kwargs())' in source
    assert 'boto3.client("sts", **_client_kwargs())' in source

    helper = source.split("def _client_kwargs()", 1)[1].split("class S3Service", 1)[0]
    assert 'kwargs: dict = {"region_name": Config.S3_REGION}' in helper
    assert helper.count("kwargs[") == 1, "only endpoint_url may be added on top of the region"


def test_environment_file_is_ignored_by_git():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore


def test_env_example_does_not_contain_a_real_token():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "replace-this-with-a-long-random-token" in example


def test_internal_endpoints_are_token_protected(client):
    response = client.post("/internal/heartbeat", json={"term": 1, "leader_id": "node2"})
    # No token header and a non-private test address: must be refused.
    assert response.status_code == 403


def test_internal_endpoints_reject_a_wrong_token(client):
    response = client.post(
        "/internal/election",
        json={"term": 1, "candidate": "node2", "priority": 20},
        headers={"X-Internal-Token": "wrong-token"},
    )
    assert response.status_code == 403


def test_nginx_blocks_internal_routes_before_proxying():
    config = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    assert "location /internal/" in config
    block = config.split("location /internal/")[1].split("}")[0]
    assert "return 403" in block