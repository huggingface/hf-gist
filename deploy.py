"""Publish only application files, never local state, test fixtures or credentials."""

import sys
from pathlib import Path

from huggingface_hub import HfApi

root = Path(__file__).parent
print(
    HfApi().upload_folder(
        repo_id="evalstate/hf-gist",
        repo_type="space",
        folder_path=root,
        allow_patterns=[
            "README.md",
            "Dockerfile",
            "pyproject.toml",
            "uv.lock",
            "gist/*",
            ".python-version",
            ".gitignore",
            "tests/test_*.py",
            "tests/conftest.py",
            "scripts/bench_render.py",
            "scripts/check_search.py",
            "deploy.py",
            "scripts/smoke.py",
        ],
        ignore_patterns=["*.pyc", "*/__pycache__/*"],
        commit_message=sys.argv[1],
    )
)
