"""Regression suite checks with an in-memory API stub, no cluster required."""

from unittest.mock import Mock, call

import pytest

from scripts import online_regression as suite


def deployment(revision, image):
    return {
        "namespace": suite.TEST_NAMESPACE, "name": suite.TEST_DEPLOYMENT,
        "image": image, "revision": revision, "replicas": 1,
        "ready_replicas": 1, "available_replicas": 1, "updated_replicas": 1,
    }


def test_unchanged_image_fails_before_updating(monkeypatch):
    monkeypatch.setattr(suite, "CURRENT_IMAGE", "example:v1")
    api = Mock(return_value=[deployment(7, "example:v1")])
    monkeypatch.setattr(suite, "request", api)
    with pytest.raises(AssertionError, match="must differ"):
        suite.upgrade_and_rollback()
    api.assert_called_once_with("GET", f"/api/deployments?namespace={suite.TEST_NAMESPACE}")


@pytest.mark.parametrize("original_present", [False, True])
def test_rollback_requires_matching_revision_and_restored_image(monkeypatch, original_present):
    monkeypatch.setattr(suite, "CURRENT_IMAGE", "example:v2")
    previous = {"revision": 7 if original_present else 6, "image": "example:v1"}
    api = Mock(side_effect=[
        [deployment(7, "example:v1")],
        {"execution_id": 10},
        {"status": "succeeded", "image": "example:v2", "events": [{}], "container_logs": "ready"},
        [deployment(8, "example:v2")],
        {"current_revision": 8, "items": [previous]},
        {"execution_id": 11, "target_image": "example:v1", "target_revision": 7},
        {"status": "succeeded", "image": "example:v1"},
        [deployment(9, "example:v1")],
    ])
    monkeypatch.setattr(suite, "request", api)
    if not original_present:
        with pytest.raises(AssertionError, match="missing from rollback"):
            suite.upgrade_and_rollback()
        return
    result = suite.upgrade_and_rollback()
    rollback_path = f"/api/deployments/{suite.TEST_NAMESPACE}/{suite.TEST_DEPLOYMENT}/rollback"
    assert call("POST", rollback_path, {"revision": 7}) in api.call_args_list
    assert result["rollback_execution"] == 11
    assert result["rollback_revision"] == 9
    assert result["restored_image"] == "example:v1"


def test_configmap_rollback_rereads_the_live_value(monkeypatch):
    api = Mock(side_effect=[
        {"history": [{"action": "rollback"}], "manifest": {"data": {"regression": "first"}}},
        {"manifest": {"data": {"regression": "second"}}},
    ])
    monkeypatch.setattr(suite, "request", api)
    with pytest.raises(AssertionError, match="ConfigMap was not restored"):
        suite.verify_configmap_rollback("kind=ConfigMap")


def test_cleanup_counts_errors_and_rejects_wrong_ids_but_continues(monkeypatch):
    api = Mock(side_effect=[AssertionError("HTTP 500"), {"deleted": 99}, {"deleted": 3}])
    monkeypatch.setattr(suite, "request", api)
    monkeypatch.setattr(suite, "RESULTS", [])
    for user_id in (1, 2, 3):
        suite.cleanup("DELETE", f"/api/users/{user_id}")
    assert api.call_count == 3
    assert [result["status"] for result in suite.RESULTS] == ["failed", "failed"]
