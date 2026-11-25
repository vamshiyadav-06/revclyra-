import os
import subprocess
import sys


def test_importing_service_package_does_not_eagerly_load_embedding_models():
    env = os.environ.copy()
    env["DEBUG"] = "false"
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", (
            "import sys; import backend.app.services; "
            "assert 'backend.app.services.embedding_service' not in sys.modules; "
            "assert 'backend.app.retrieval.brim_relevance_gate' not in sys.modules"
        )],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
