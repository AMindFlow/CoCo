import pytest

from controller.errors import DeliveryError
from controller.observability import correlation
from controller.storage import canonical, digest
from test_controller_contract import harness


def test_reserved_authority_cannot_be_registered_as_a_project(harness):
    prior_events = harness.query("events.read", "authority", caller=harness.operator)
    with pytest.raises(DeliveryError, match="reserved") as rejected:
        harness.register("authority")
    assert rejected.value.code == "INPUT_INVALID"
    assert harness.controller.store.find("authority", "project") == []
    assert harness.query("events.read", "authority", caller=harness.operator) == prior_events

    harness.register("authority-demo")
    assert harness.controller.project("authority-demo")["project_id"] == "authority-demo"


def test_legacy_authority_registration_only_replays_its_historical_receipt(harness):
    harness.register("old-project")
    controller = harness.controller
    store = controller.store
    legacy = store.put("authority", "project", "authority", {
        **controller.project("old-project"), "project_id": "authority",
    }, None)
    payload = {key: legacy[key] for key in ("name", "repository_id", "target_branch", "workspace")}
    payload.update(scope_id="authority", request_id="legacy-registration", expected_absent=True, policy={})
    actor = harness.operator
    cursor = store.event("authority", "project.register", {
        "request_id": payload["request_id"], "caller": actor.identity,
        **correlation("authority", payload, record=legacy, store=store),
    })
    receipt = {"accepted": True, "result": legacy, "events_cursor": cursor}
    store.db.execute("INSERT INTO commands VALUES(?,?,?,?)", (
        actor.identity, payload["request_id"], digest({"command": "project.register", "payload": payload}), canonical(receipt),
    ))

    assert controller.execute("project.register", payload, actor) == receipt
    with pytest.raises(DeliveryError, match="reserved") as rejected:
        controller.execute("project.register", {**payload, "request_id": "new-registration"}, actor)
    assert rejected.value.code == "INPUT_INVALID"
    assert controller.project("authority") == legacy
    assert harness.query("events.read", "authority", caller=actor, cursor=cursor) == []
