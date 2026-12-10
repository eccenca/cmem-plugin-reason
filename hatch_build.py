"""Build hooks of this package.

They run before each build of each target, and can add to what is built or stop the build.
See https://hatch.pypa.io/latest/plugins/build-hook/custom/ for how hatchling finds them.
"""

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    """The hook of this package, the only subclass of `BuildHookInterface` in this file"""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:  # noqa: ARG002
        """Run before the build, unless it is an editable one.

        `uv sync` installs this project editable, which links the source tree and packages no
        artifact, so the checks below would fail a plain `task check:mypy` before anything had
        the chance to fetch one. `build_data` belongs to the interface and is not needed here.
        """
        if version != "editable":
            self.check_artifacts()

    def check_artifacts(self) -> None:
        """Fail the build when an artifact of this target is not in the source tree.

        Artifacts are files that the VCS ignores, such as the reasoner jar, which is a release
        file of another project - and hatchling leaves out an artifact that is not there, which
        gives a package without it. `task build` fetches them first.

        Only the entries that name a file are looked at; an entry can also be a pattern.
        """
        for artifact in self.build_config.target_config.get("artifacts", []):
            if set(artifact) & set("*?[]!"):
                continue
            if not (Path(self.root) / artifact).is_file():
                message = (
                    f"{artifact} is an artifact of the {self.target_name}, but it is missing, "
                    f"so the package would be built without it. README.md says how to get it."
                )
                raise FileNotFoundError(message)
