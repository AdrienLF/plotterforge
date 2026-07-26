import json

from flask import Blueprint

from web.app import AppComponents, create_app


def _app(config=None):
    probe = Blueprint("debug_probe", __name__)

    @probe.get("/probe")
    def respond():
        return {"ok": True}

    components = AppComponents(
        blueprints=(probe,),
        before_request=lambda: None,
        after_request=lambda response: response,
        teardown_request=lambda _error: None,
    )
    return create_app({"TESTING": True, **(config or {})}, components=components)


def test_action_trace_is_disabled_without_an_explicit_toggle(tmp_path):
    path = tmp_path / "disabled.jsonl"
    client = _app(
        {"ACTION_TRACE_ENABLED": False, "ACTION_TRACE_FILE": path}
    ).test_client()

    config = client.get("/api/debug/config").get_json()
    assert config == {"enabled": False, "file": None, "session_id": None}
    assert client.post("/api/debug/actions", json={"events": []}).status_code == 204
    assert not path.exists()


def test_action_trace_records_bounded_redacted_jsonl(tmp_path):
    path = tmp_path / "actions.jsonl"
    client = _app(
        {"ACTION_TRACE_ENABLED": True, "ACTION_TRACE_FILE": path}
    ).test_client()

    config = client.get("/api/debug/config").get_json()
    assert config["enabled"] is True
    assert config["file"] == str(path)
    assert config["session_id"].startswith("debug_")

    response = client.post(
        "/api/debug/actions",
        json={
            "events": [
                {
                    "kind": "ui.change",
                    "client_ts": "2026-07-26T12:00:00.000Z",
                    "target": {"tag": "input", "label": "Project name"},
                    "change": {"text_input": "private title", "length": 13},
                    "value": "another private title",
                    "svg": "<svg>private drawing</svg>",
                    "payload": {"token": "secret-token"},
                    "state": {
                        "image_loaded": True,
                        "layers": [{"id": "layer-1", "kind": "generate"}],
                    },
                }
            ]
        },
    )

    assert response.status_code == 200
    assert response.get_json()["recorded"] == 1
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines[0]["kind"] == "session.start"
    event = lines[1]
    assert event["kind"] == "ui.change"
    assert event["change"]["text_input"] == "[redacted]"
    assert event["value"] == "[redacted]"
    assert event["svg"] == "[redacted]"
    assert event["payload"] == "[redacted]"
    assert event["state"]["image_loaded"] is True
    assert event["state"]["layers"][0]["kind"] == "generate"
    assert event["sequence"] == 1
    assert event["session_id"] == config["session_id"]


def test_action_trace_rejects_invalid_or_oversized_batches(tmp_path):
    client = _app(
        {
            "ACTION_TRACE_ENABLED": True,
            "ACTION_TRACE_FILE": tmp_path / "actions.jsonl",
        }
    ).test_client()

    assert client.post("/api/debug/actions", json={}).status_code == 400
    response = client.post(
        "/api/debug/actions",
        json={"events": [{"kind": "ui.click"}] * 101},
    )
    assert response.status_code == 400
