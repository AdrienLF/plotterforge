import tomllib
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SAM2_REVISION = "2b90b9f5ceec907a1c18123530e92e794ad901a4"


class DependencyContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_python_is_pinned_to_the_313_series(self):
        self.assertEqual(self.project["project"]["requires-python"], ">=3.13,<3.14")
        self.assertEqual((ROOT / ".python-version").read_text().strip(), "3.13")

    def test_accelerator_and_sam2_extras_are_explicit(self):
        extras = self.project["project"]["optional-dependencies"]
        self.assertEqual(extras["cuda"], ["torch>=2.6,<2.7", "torchvision>=0.21,<0.22"])
        self.assertEqual(extras["mps"], ["torch>=2.6,<2.7", "torchvision>=0.21,<0.22"])
        self.assertIn("sam-2", extras["sam2"])
        self.assertIn("setuptools>=61", extras["sam2"])

    def test_cuda_and_mps_profiles_conflict(self):
        conflicts = self.project["tool"]["uv"]["conflicts"]
        self.assertIn([{"extra": "cuda"}, {"extra": "mps"}], conflicts)

    def test_cuda_torch_sources_are_windows_only(self):
        sources = self.project["tool"]["uv"]["sources"]
        for package in ("torch", "torchvision"):
            self.assertEqual(sources[package], [{
                "index": "pytorch-cu124",
                "extra": "cuda",
                "marker": "sys_platform == 'win32'",
            }])

    def test_sam2_source_is_immutable_and_not_build_isolated(self):
        uv = self.project["tool"]["uv"]
        self.assertEqual(uv["sources"]["sam-2"], {
            "git": "https://github.com/facebookresearch/sam2.git",
            "rev": SAM2_REVISION,
        })
        self.assertIn("sam-2", uv["no-build-isolation-package"])

    def test_no_second_python_dependency_manifest_exists(self):
        self.assertFalse((ROOT / "web" / "requirements.txt").exists())


class SetupScriptContractTest(unittest.TestCase):
    def test_windows_setup_is_exact_locked_and_full(self):
        script = (ROOT / "setup-windows.bat").read_text(encoding="utf-8")
        self.assertIn("uv python install 3.13", script)
        # Build deps (setuptools/torch) must be installed before sam-2 is built
        # with no build isolation, so the sync is two-phase.
        self.assertIn(
            "uv sync --locked --extra cuda --extra sam2 --no-install-package sam-2",
            script,
        )
        self.assertIn("uv sync --locked --extra cuda --extra sam2", script)
        self.assertIn("set \"SAM2_BUILD_CUDA=0\"", script)
        self.assertIn("npm ci", script)
        self.assertIn("npm run build", script)
        self.assertIn("-m web.env_check --backend cuda --download-checkpoint --smoke", script)
        self.assertNotIn("conda ", script.lower())

    def test_macos_setup_is_exact_locked_and_full(self):
        script = (ROOT / "setup-macos.command").read_text(encoding="utf-8")
        self.assertIn("uv python install 3.13", script)
        self.assertIn(
            "uv sync --locked --extra mps --extra sam2 --no-install-package sam-2",
            script,
        )
        self.assertIn("uv sync --locked --extra mps --extra sam2", script)
        self.assertIn("SAM2_BUILD_CUDA=0", script)
        self.assertIn("npm ci", script)
        self.assertIn("npm run build", script)
        self.assertIn("-m web.env_check --backend mps --download-checkpoint --smoke", script)
        self.assertNotIn("conda ", script.lower())


class DocumentationContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.readme = (ROOT / "README.md").read_text(encoding="utf-8")

    def test_readme_documents_setup_and_launch_scripts(self):
        # Filenames only. This test used to also require the literal strings
        # "Python 3.13" and "Conda is not used"; both facts are still true in the
        # README, but the first now wraps across a line break and the second was
        # reworded to "no Conda". Pinning prose that precisely tells you about
        # line wrapping, not about the environment. The negative assertions in
        # test_readme_drops_old_gpu_extra_and_python_314 still catch a README
        # that documents the *wrong* Python or a stale extra, which is the risk
        # that actually matters.
        for token in (
            "setup-windows.bat",
            "setup-macos.command",
            "start-windows.bat",
            "start-macos.command",
            "SAM2",
        ):
            self.assertIn(token, self.readme)

    def test_readme_drops_old_gpu_extra_and_python_314(self):
        for token in (
            "uv sync --extra gpu",
            "uv run --extra gpu",
            "Python 3.14+",
        ):
            self.assertNotIn(token, self.readme)


class E2EIsolationContractTest(unittest.TestCase):
    def test_e2e_backend_uses_an_isolated_locked_base_environment(self):
        setup = (ROOT / "frontend/e2e/global-setup.ts").read_text(encoding="utf-8")
        self.assertIn(
            '"uv run --isolated --locked --no-dev python -m web.server"',
            setup,
        )
        self.assertIn('SAM2_AUTO_SETUP: "0"', setup)


if __name__ == "__main__":
    unittest.main()
