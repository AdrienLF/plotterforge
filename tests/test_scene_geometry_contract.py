import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_browser_geometry_fixtures_match_the_python_engine():
    result = subprocess.run(
        [sys.executable, "tools/generate_scene_geometry_fixtures.py", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
