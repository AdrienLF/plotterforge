from flask import Blueprint

from web.app import AppComponents, create_app


def _app(config=None):
    probe = Blueprint("security_probe", __name__)

    @probe.route("/probe", methods=["GET", "POST", "PATCH", "DELETE"])
    def respond():
        return {"ok": True}

    components = AppComponents(
        blueprints=(probe,),
        before_request=lambda: None,
        after_request=lambda response: response,
        teardown_request=lambda _error: None,
    )
    return create_app({"TESTING": True, **(config or {})}, components=components)


def test_loopback_hosts_are_trusted_by_default():
    client = _app().test_client()

    assert client.get("/probe", headers={"Host": "localhost:7438"}).status_code == 200
    assert client.get("/probe", headers={"Host": "127.0.0.1:7438"}).status_code == 200
    assert client.get("/probe", headers={"Host": "[::1]:7438"}).status_code == 200


def test_untrusted_or_malformed_host_is_rejected():
    client = _app().test_client()

    for host in ("attacker.example", "localhost@attacker.example", "localhost,evil"):
        response = client.get("/probe", headers={"Host": host})
        assert response.status_code == 400
        assert b"Untrusted Host header" in response.data


def test_additional_trusted_host_is_explicit_configuration():
    client = _app({"PLOTTER_TRUSTED_HOSTS": ("studio.example",)}).test_client()

    assert client.get("/probe", headers={"Host": "studio.example:7438"}).status_code == 200
    assert client.get("/probe", headers={"Host": "localhost:7438"}).status_code == 400


def test_same_origin_browser_mutation_is_allowed():
    response = _app().test_client().post(
        "/probe",
        headers={"Host": "localhost:7438", "Origin": "http://localhost:7438"},
    )

    assert response.status_code == 200


def test_cross_origin_browser_mutation_is_rejected():
    response = _app().test_client().patch(
        "/probe",
        headers={"Host": "localhost:7438", "Origin": "https://attacker.example"},
    )

    assert response.status_code == 403
    assert b"Cross-origin request rejected" in response.data


def test_additional_browser_origin_is_explicit_configuration():
    client = _app(
        {"PLOTTER_ALLOWED_ORIGINS": ("https://plotter.example",)}
    ).test_client()

    response = client.delete(
        "/probe",
        headers={"Host": "localhost:7438", "Origin": "https://plotter.example"},
    )
    assert response.status_code == 200


def test_originless_integration_requests_remain_usable():
    client = _app().test_client()

    assert client.post("/probe", headers={"Host": "localhost:7438"}).status_code == 200
    assert (
        client.post(
            "/probe",
            headers={"Host": "localhost:7438", "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )


def test_origin_is_not_required_for_read_only_requests():
    response = _app().test_client().get(
        "/probe",
        headers={"Host": "localhost:7438", "Origin": "https://attacker.example"},
    )

    assert response.status_code == 200
