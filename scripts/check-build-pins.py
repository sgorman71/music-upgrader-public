"""Check the active single-image build inputs."""
from pathlib import Path
import re
ROOT = Path(__file__).resolve().parents[1]
def main():
    dockerfile = (ROOT / "Dockerfile").read_text()
    bases = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    assert bases == ["python:3.15.3-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f"]
    assert "ffmpeg=7:7.1.6-0+deb13u1" in dockerfile
    assert "--require-hashes" in dockerfile
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "packages: write" not in ci and "build-push-action" not in ci
    assert "persist-credentials: false" in ci
    print("Single-image build pins passed")
if __name__ == "__main__": main()
