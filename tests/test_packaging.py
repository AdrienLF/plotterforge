from importlib import import_module
from importlib.metadata import distribution
from pathlib import Path


def test_runtime_packages_are_installed_with_the_project():
    installed = distribution("plotterforge")
    assert installed.version == "1.0.0"
    top_levels = set(installed.read_text("top_level.txt").splitlines())
    assert {"engine", "integrations", "plotter", "profiling", "web"} <= top_levels


def test_installed_web_package_contains_the_built_frontend():
    web_package = Path(import_module("web").__file__).parent
    assert (web_package / "static" / "app" / "index.html").is_file()
