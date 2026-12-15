"""Redis Cluster Manager."""
import os

# The release workflow builds the image with the release tag as APP_VERSION
# (e.g. 2026.12.2). Runs from a source checkout report "dev".
__version__ = os.getenv("APP_VERSION", "").strip().removeprefix("v") or "dev"
