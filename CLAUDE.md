# Working in this project

`README.md` describes the plugin and how to build it, and the copier template adds its own rules
under `.claude/rules/` (on `main`; this branch gets them when it merges). This file is what an
agent needs on top of both, and the template never writes it.

## Where this fits

The reasoning does not happen in Python. This plugin runs a jar, built in another repository:

- [jfact](https://github.com/eccenca/jfact), [hermit-reasoner](https://github.com/eccenca/hermit-reasoner) and [elk-reasoner](https://github.com/eccenca/elk-reasoner) are forks of the
  reasoners, with fixes, published to the GitHub package registry of eccenca.
- [reasoner-orchestrator](https://github.com/eccenca/reasoner-orchestrator) drives all three
  through the sub-commands `reason`, `explain` and `validate-profile`, shaded into one jar and
  released with its SBOM. Its `CLAUDE.md` describes the whole chain.
- This plugin bundles that jar, and the dataintegration plugins image installs this plugin.

`utils.py` builds the command line, runs it as a subprocess and reads its `--version`; the three
plugins differ only in the sub-command and the arguments. A change of the reasoners' behaviour
belongs upstream, not here.

## The jar and its SBOM

Neither is in git. `task tool:reasoner` fetches both from the release named by
`REASONER_VERSION` in `Taskfile.yaml` and checks them against the SHA-256 pinned next to it; it
does nothing when the files of that release are already there. `task tool:reasoner:pins` prints
the three variables of a release, so a bump is a copy of its output.

Both are artifacts of both build targets in `pyproject.toml`, and `hatch_build.py` refuses a
build when one is missing. That hook exists because the files are in `.gitignore`, and hatchling
leaves out an artifact that is not there: a build without them wrote a wheel of 36 kB that
installs and then fails at run time, and no test noticed, because the tests run from the source
tree. `tests/test_package.py` builds a wheel and looks inside it.

The SBOM ships next to the jar on purpose: the jar is shaded, so the libraries in it that were
published without Maven metadata (trove4j, xz, woodstox-core-asl) are named nowhere else, and
whoever receives the jar needs it to scan what they run.

## Things that are not obvious

- The task documentation (`cmem_plugin_reason/doc/*.md`) is what a user reads in Corporate
  Memory. It names the licenses of the reasoners and links the forks, because the LGPL of HermiT
  and JFact wants the source of a modified version to be reachable by whoever has the binary.
- `tool:reasoner`, `tool:reasoner:pins` and the variables they read are in
  `TaskfileCustom.yaml`, because `Taskfile.yaml` belongs to the copier template.
  `BEFORE_BUILD_TASKS` and `BEFORE_CHECK_PYTEST_TASKS` are set there to `tool:reasoner` and
  `BEFORE_CHECK_TRIVY_TASKS` to `check:trivy:reasoner`, which scans the jar and its SBOM and
  fetches them first, so no task sees a jar that is missing or from another release.
  `Taskfile.yaml` is byte for byte the file the template renders. The template added those
  hooks in 10.3.0 for this; before that the project edited the deps of those tasks in
  `Taskfile.yaml`, and the edit came back as a conflict at every update.
- The tests need Corporate Memory; `CMEM_BASE_URI` and `OAUTH_CLIENT_SECRET` come from the
  environment, and the pipeline takes them from the repository secrets.
