"""Test that the built package carries the reasoner it runs"""

import subprocess
import zipfile
from pathlib import Path

import pytest

from cmem_plugin_reason.utils import REASONER

JAR = Path(REASONER)
#: Path of the jar inside the wheel, which `REASONER` resolves to once installed
JAR_IN_WHEEL = f"cmem_plugin_reason/{JAR.name}"


@pytest.mark.skipif(
    not JAR.is_file(), reason=f"{JAR.name} is not in the working tree; README.md says how to get it"
)
def test_wheel_contains_the_reasoner(tmp_path: Path) -> None:
    """Build a wheel and check that the reasoner jar is in it.

    The jar is a release file of reasoner-orchestrator, so it is in .gitignore - and hatchling
    leaves out what the VCS ignores unless pyproject.toml names it as a build artifact. Without
    that entry the package builds and installs, and every reasoning task then fails at run time
    with a missing jar, which no other test here would notice: they all run from the source tree.
    """
    subprocess.run(  # noqa: S603
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    wheels = list(tmp_path.glob("*.whl"))
    assert len(wheels) == 1, f"expected one wheel, built {wheels}"

    with zipfile.ZipFile(wheels[0]) as wheel:
        names = wheel.namelist()
        assert JAR_IN_WHEEL in names, f"{JAR_IN_WHEEL} is missing from the wheel: {names}"
        assert wheel.getinfo(JAR_IN_WHEEL).file_size == JAR.stat().st_size
