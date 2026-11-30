from controller.handoff import run_handoff

from test_controller_contract import harness


def test_capacity_queries_report_the_existing_local_authority_without_registering_one(harness):
    harness.ready_project("alpha")
    payload = {"role": "test", "config_groups": ["g"]}
    commands = ("resources.candidates", "resources.diagnose")
    for command in commands:
        view = harness.query(command, "alpha", caller=harness.operator, **payload)
        assert view["capacity_scope"] == "controller_local"
        assert "authority_id" not in view
    assert harness.controller.store.find("authority", "local_identity") == []

    identity = run_handoff(harness.state_dir, "handoff.authority",
                           {"scope_id": "authority", "request_id": "pair-authority"}, caller=harness.operator)
    for command in commands:
        view = harness.query(command, "alpha", caller=harness.operator, **payload)
        assert view["capacity_scope"] == "controller_local"
        assert view["authority_id"] == identity["authority_id"]
