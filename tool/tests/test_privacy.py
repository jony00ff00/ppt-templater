from __future__ import annotations

import pytest

from pptt.corpus import CANARIES
from pptt.llm.base import Image
from pptt.llm.tasks import SMOKE_TEST_PAYLOAD
from pptt.privacy import Origin, PrivacyViolation, check_payload, reference_hmac


def schema_dir(repo_root):
    return repo_root / "schema"


def test_smoke_payload_is_content_free(repo_root):
    check_payload(schema_dir(repo_root), Origin.REFERENCE, SMOKE_TEST_PAYLOAD, [], True)


@pytest.mark.parametrize("payload", [
    {"kind": "slide", "slide": {"index": 0, "slots": [{"role": "title", "box": [0, 0, 1, 0.1], "text": CANARIES["text"]}]}},
    {"kind": "slide", "notes": CANARIES["notes"]},
    {"kind": "deck", "existingLayouts": [{"id": "x", "purpose": "other", "name": CANARIES["title"]}]},
    {"kind": "slide", "slide": {"index": 0, "slots": [{"role": "chart", "box": [0, 0, 1, 1], "chartType": CANARIES["chart_series"]}]}},
    {"kind": "cluster", "cluster": {"clusterId": "Client X", "slides": 1, "slots": []}},
])
def test_reference_payload_with_content_refused(repo_root, payload):
    with pytest.raises(PrivacyViolation):
        check_payload(schema_dir(repo_root), Origin.REFERENCE, payload, [], True)


def test_reference_images_refused(repo_root):
    with pytest.raises(PrivacyViolation, match="Images"):
        check_payload(schema_dir(repo_root), Origin.REFERENCE, SMOKE_TEST_PAYLOAD, [Image("image/png", b"x")], True)


def test_reference_rule_ignores_reads_retained_setting(repo_root):
    payload = {"kind": "slide", "text": "anything"}
    with pytest.raises(PrivacyViolation):
        check_payload(schema_dir(repo_root), Origin.REFERENCE, payload, [], reads_retained_content=True)


def test_retained_content_allowed_when_enabled(repo_root):
    payload = {"slides": [{"title": "Q3 results", "notes": "say hello"}]}
    check_payload(schema_dir(repo_root), Origin.RETAINED, payload, [Image("image/png", b"x")], True)


def test_retained_content_refused_when_disabled(repo_root):
    payload = {"slides": [{"title": "Q3 results"}]}
    with pytest.raises(PrivacyViolation):
        check_payload(schema_dir(repo_root), Origin.RETAINED, payload, [], False)
    with pytest.raises(PrivacyViolation, match="Images"):
        check_payload(schema_dir(repo_root), Origin.RETAINED, SMOKE_TEST_PAYLOAD, [Image("image/png", b"x")], False)


def test_template_and_user_origin_unrestricted(repo_root):
    for origin in (Origin.TEMPLATE, Origin.USER):
        check_payload(schema_dir(repo_root), origin, {"anything": "goes"}, [], False)


def test_hmac_depends_on_salt():
    assert reference_hmac(b"deck", "a") != reference_hmac(b"deck", "b")
    assert len(reference_hmac(b"deck", "a")) == 64
