"""Publish only application files, never local state, test fixtures or credentials."""

import argparse
from pathlib import Path

from huggingface_hub import HfApi

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--space", required=True, metavar="OWNER/NAME", help="Existing Docker Space"
)
parser.add_argument("message", help="Hub commit message")
args = parser.parse_args()

root = Path(__file__).parent
print(
    HfApi().upload_folder(
        repo_id=args.space,
        repo_type="space",
        folder_path=root,
        allow_patterns=[
            "README.md",
            "docs/oauth-device.png",
            "docs/oauth-consent.png",
            "AGENTS.md",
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
        commit_message=args.message,
    )
)
