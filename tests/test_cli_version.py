import subprocess
import sys

from chipsocket import __version__


def test_cli_version():
    proc = subprocess.run(
        [sys.executable, "-m", "chipsocket.cli", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == f"chipsocket {__version__}"
