"""Tests for the configuration system."""

import os
import unittest
from pathlib import Path

from local_agent.config import AgentConfig, ModelRoleConfig


class TestAgentConfig(unittest.TestCase):
    def test_default_config(self):
        cfg = AgentConfig()
        self.assertEqual(cfg.ollama_base_url, "http://localhost:11434")
        self.assertEqual(cfg.sandbox_url, "http://localhost:9000")
        self.assertEqual(cfg.max_steps, 50)
        self.assertIn("planner", cfg.model_roles)

    def test_ensure_dirs_creates_directories(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AgentConfig(
                workspace_dir=Path(tmp) / "ws",
                db_path=Path(tmp) / "data" / "test.db",
                trace_dir=Path(tmp) / "traces",
            )
            cfg.ensure_dirs()
            self.assertTrue(cfg.workspace_dir.exists())
            self.assertTrue(cfg.db_path.parent.exists())
            self.assertTrue(cfg.trace_dir.exists())

    def test_from_env(self):
        os.environ["XALGV_MAX_STEPS"] = "99"
        os.environ["XALGV_DATA_DIR"] = "/tmp/xalgv-data"
        try:
            cfg = AgentConfig.from_env()
            self.assertEqual(cfg.max_steps, 99)
            self.assertEqual(cfg.data_dir, Path("/tmp/xalgv-data"))
            self.assertEqual(cfg.db_path, Path("/tmp/xalgv-data/agent.db"))
        finally:
            del os.environ["XALGV_MAX_STEPS"]
            del os.environ["XALGV_DATA_DIR"]

    def test_site_packages_project_root_uses_db_parent_and_cwd(self):
        cfg = AgentConfig(
            project_root=Path("/usr/local/lib/python3.12/site-packages"),
            db_path=Path("/app/data/agent.db"),
        )
        self.assertEqual(cfg.data_dir, Path("/app/data"))
        self.assertEqual(cfg.workspace_dir, Path.cwd() / "workspace")
        self.assertEqual(cfg.trace_dir, Path.cwd() / "traces")

    def test_model_role_config(self):
        role = ModelRoleConfig(model="qwen3:8b", context_length=8192, temperature=0.6, thinking=True)
        self.assertEqual(role.model, "qwen3:8b")
        self.assertTrue(role.thinking)


if __name__ == "__main__":
    unittest.main()
