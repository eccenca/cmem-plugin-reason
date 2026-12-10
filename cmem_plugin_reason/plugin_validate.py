"""Ontology consistency validation workflow plugin module"""

from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from cmem_plugin_base.dataintegration.client import get_client
from cmem_plugin_base.dataintegration.context import ExecutionContext, ExecutionReport
from cmem_plugin_base.dataintegration.description import Icon, Plugin, PluginParameter
from cmem_plugin_base.dataintegration.entity import Entities, Entity, EntityPath, EntitySchema
from cmem_plugin_base.dataintegration.parameter.choice import ChoiceParameterType
from cmem_plugin_base.dataintegration.parameter.graph import GraphParameterType
from cmem_plugin_base.dataintegration.plugins import WorkflowPlugin
from cmem_plugin_base.dataintegration.ports import FixedNumberOfInputs, FixedSchemaPort
from cmem_plugin_base.dataintegration.types import BoolParameterType, IntParameterType

from cmem_plugin_reason.doc import VALIDATE_DOC
from cmem_plugin_reason.utils import (
    CATALOG_FILENAME,
    DI_DATASET,
    IGNORE_MISSING_IMPORTS_PARAMETER,
    MAX_RAM_PERCENTAGE_DEFAULT,
    MAX_RAM_PERCENTAGE_PARAMETER,
    ONTOLOGY_GRAPH_IRI_PARAMETER,
    OWL_ONTOLOGY,
    RDF_TYPE,
    RESULT_FILENAME,
    TIMEOUT_PARAMETER,
    VOID_DATASET,
    ReasonerCancelledError,
    build_annotation_nt,
    cancel_workflow,
    create_xml_catalog_file,
    get_graph_as_file,
    get_output_graph_label,
    is_valid_uri,
    log_reasoner_warnings,
    post_provenance,
    raise_on_error,
    reasoner_orchestrator,
    resource_parameter_errors,
    send_result,
    skolem_args,
    workflow_cancelled,
)

LABEL = "Validate OWL consistency"

SKOLEMIZE_DESC = """Only relevant if an output graph is set. Replace the blank nodes of the
explanation axioms written to the output graph (e.g. for class expressions such as `p some B` or
inverse properties) with IRIs, so no information is lost if the graph is processed by tools that
do not keep blank nodes. The IRIs are UUIDs computed from the content and the output graph, so
re-running the task produces the same IRIs."""

#: Predicate used to annotate the output graph with the validated ontology's OWL 2 profiles.
VALIDATE_PROFILE_PREDICATE = "https://vocab.eccenca.com/plugin/validate/profile"

VALIDATE_REASONERS = OrderedDict(
    {
        "hermit": "HermiT",
        "jfact": "JFact",
    }
)

MD_FILENAME = "mdfile.md"


@Plugin(
    label=LABEL,
    description="Validates the consistency of an OWL ontology.",
    documentation=VALIDATE_DOC,
    icon=Icon(file_name="file-icons--owl.svg", package=__package__),
    parameters=[
        IGNORE_MISSING_IMPORTS_PARAMETER,
        ONTOLOGY_GRAPH_IRI_PARAMETER,
        MAX_RAM_PERCENTAGE_PARAMETER,
        TIMEOUT_PARAMETER,
        PluginParameter(
            param_type=BoolParameterType(),
            name="skolemize",
            label="Replace blank nodes with IRIs",
            description=SKOLEMIZE_DESC,
            default_value=False,
            advanced=True,
        ),
        PluginParameter(
            param_type=GraphParameterType(
                allow_only_autocompleted_values=False,
                classes=[OWL_ONTOLOGY, DI_DATASET, VOID_DATASET],
            ),
            name="output_graph_iri",
            label="Output graph IRI",
            description="""Optional IRI of an output graph to annotate with the validation
            result (label, comment, and a link back to the validated ontology). ⚠️ Existing
            graphs will be overwritten. Leave empty to skip.""",
            default_value="",
        ),
        PluginParameter(
            param_type=ChoiceParameterType(VALIDATE_REASONERS),
            name="reasoner",
            label="Reasoner",
            description="Reasoner option.",
        ),
        PluginParameter(
            param_type=BoolParameterType(),
            name="stop_at_inconsistencies",
            label="Stop at inconsistencies",
            description="Raise an error if inconsistencies are found. If enabled, the plugin does "
            "not output entities.",
            default_value=False,
        ),
        PluginParameter(
            param_type=BoolParameterType(),
            name="validate_profile",
            label="Validate OWL2 profiles",
            description="""Validate the input ontology against the OWL 2 profiles (Full, DL, EL, QL,
            RL) and annotate the result.""",
            default_value=False,
        ),
        PluginParameter(
            param_type=ChoiceParameterType(
                OrderedDict(
                    {
                        "inconsistency": "inconsistency",
                        "unsatisfiability": "unsatisfiability",
                    }
                )
            ),
            name="mode",
            label="Mode",
            description="""Mode "inconsistency" generates an explanation for an inconsistent
            ontology. Mode "unsatisfiability" generates explanations for many unsatisfiable classes
            at once; it fails on an inconsistent ontology, where every class is unsatisfiable.""",
            default_value="inconsistency",
        ),
        PluginParameter(
            param_type=IntParameterType(),
            name="max_explanations",
            label="Maximum explanations",
            description="""The maximum number of independent explanations (justifications)
            generated per inference.""",
            default_value=1,
            advanced=True,
        ),
    ],
)
class ValidatePlugin(WorkflowPlugin):
    """Validate plugin"""

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        ontology_graph_iri: str = "",
        ignore_missing_imports: bool = False,
        reasoner: str = "hermit",
        mode: str = "inconsistency",
        max_explanations: int = 1,
        output_graph_iri: str = "",
        validate_profile: bool = False,
        stop_at_inconsistencies: bool = False,
        max_ram_percentage: int = MAX_RAM_PERCENTAGE_DEFAULT,
        skolemize: bool = False,
        timeout: int = 0,
    ) -> None:
        self.ontology_graph_iri = ontology_graph_iri
        self.reasoner = reasoner
        self.mode = mode
        self.max_explanations = max_explanations
        self.output_graph_iri = output_graph_iri
        self.stop_at_inconsistencies = stop_at_inconsistencies
        self.validate_profile = validate_profile
        self.max_ram_percentage = max_ram_percentage
        self.timeout = timeout
        self.skolemize = skolemize
        self.ignore_missing_imports = ignore_missing_imports

        self.label = LABEL

        self.input_ports = FixedNumberOfInputs([])
        self.schema = self.generate_output_schema()
        self.output_port = FixedSchemaPort(self.schema)

    def validate_parameters(self) -> None:
        """Validate the parameters, raise a ValueError listing all problems"""
        errors = ""
        if not self.ontology_graph_iri:
            errors += 'Parameter "Ontology graph IRI" must be specified. '
        elif not is_valid_uri(self.ontology_graph_iri):
            errors += 'Invalid IRI for parameter "Ontology graph IRI". '
        if self.reasoner not in VALIDATE_REASONERS:
            errors += 'Invalid value for parameter "Reasoner". '
        if self.mode not in ("inconsistency", "unsatisfiability"):
            errors += 'Invalid value for parameter "Mode". '
        if self.max_explanations < 1:
            errors += 'Invalid value for parameter "Maximum explanations". '
        if self.output_graph_iri and not is_valid_uri(self.output_graph_iri):
            errors += 'Invalid IRI for parameter "Output graph IRI". '
        if self.output_graph_iri and self.output_graph_iri == self.ontology_graph_iri:
            errors += "Output graph IRI cannot be the same as the Ontology graph IRI. "
        errors += resource_parameter_errors(self.max_ram_percentage, self.timeout)
        if errors:
            raise ValueError(errors[:-1])

    def generate_output_schema(self) -> EntitySchema:
        """Generate output entity schema."""
        paths = [
            EntityPath("explanation"),
            EntityPath("ontology_graph_iri"),
            EntityPath("reasoner"),
        ]
        if self.validate_profile:
            paths.append(EntityPath("profiles"))
        return EntitySchema(type_uri="validate", paths=paths)

    def build_output_graph_nt(self, label: str, valid_profiles: list[str]) -> str:
        """Build the N-Triples annotation written to the output graph.

        The shared preamble (type, label, comment, source, created) comes from
        build_annotation_nt(). The output graph is typed void:Dataset rather than
        owl:Ontology: it does not hold an ontology of its own, it reports on one (its
        payload is the explanation axioms, which are deliberately inconsistent). On top of
        the preamble, the validated ontology is declared an owl:Ontology so the profile
        statements have a typed subject, and if profiles were validated, each conforming
        profile is added as a separate VALIDATE_PROFILE_PREDICATE triple on it.
        """
        ontology_graph_iri = self.ontology_graph_iri
        lines = [
            build_annotation_nt(
                graph_iri=self.output_graph_iri,
                label=label,
                comment=f"Ontology validation of <{ontology_graph_iri}>",
                sources=[ontology_graph_iri],
                rdf_type=VOID_DATASET,
            ).rstrip("\n"),
            f"<{ontology_graph_iri}> <{RDF_TYPE}> <{OWL_ONTOLOGY}> .",
        ]
        lines.extend(
            f'<{ontology_graph_iri}> <{VALIDATE_PROFILE_PREDICATE}> "{profile}" .'
            for profile in valid_profiles
        )
        return "\n".join(lines) + "\n"

    def validate_profiles(self, graphs: dict) -> list[str]:
        """Validate OWL2 profiles using the generic (bundled) reasoner jar.

        The reasoner jar checks the whole imports closure (imports resolved via the catalog),
        so no separate "merge" step is needed. It prints the profiles the ontology conforms to
        stdout, one per line, in the order Full, DL, EL, QL, RL.
        """
        ontology_location = f"{self.temp}/{graphs[self.ontology_graph_iri]}"
        catalog_location = f"{self.temp}/{CATALOG_FILENAME}"
        cmd = [
            "validate-profile",
            "--input",
            ontology_location,
            "--catalog",
            catalog_location,
            # the catalog has every import: never fetch one from its IRI
            "--local-imports-only",
        ]
        try:
            response = reasoner_orchestrator(
                cmd, self.max_ram_percentage, self.timeout, lambda: workflow_cancelled(self)
            )
        except ReasonerCancelledError:
            # _execute() reports the cancellation
            return []
        raise_on_error(response, "Profile validation")
        log_reasoner_warnings(self, response)
        return response.stdout.decode().split()

    def get_graphs(self, graphs: dict, missing: list) -> None:
        """Get graphs from CMEM"""
        for iri, filename in graphs.items():
            path = Path(self.temp) / filename
            if iri in missing:
                # keep a placeholder file so the catalog can still reference it
                path.touch()
                continue
            self.log.info(f"Fetching graph {iri}.")
            get_graph_as_file(self.client, iri, path)

    def get_graphs_tree(self) -> tuple[dict, list]:
        """Get graph import tree."""
        missing = []
        graphs = {}
        if self.ontology_graph_iri not in graphs:
            graphs[self.ontology_graph_iri] = f"{uuid4().hex}.nt"
            tree = self.client.graph_imports.get_import_tree(self.ontology_graph_iri).tree
            for value in tree.values():
                for iri in value:
                    if iri not in graphs:
                        if iri == self.output_graph_iri:
                            raise ImportError("Input graph imports output graph.")
                        if iri not in self.client.graphs:
                            missing.append(iri)
                        graphs[iri] = f"{uuid4().hex}.nt"
        if missing:
            if self.ignore_missing_imports:
                [self.log.warning(f"Missing graph import: {iri}") for iri in missing]
            else:
                raise ImportError(f"Missing graph imports: {', '.join(missing)}")

        return graphs, missing

    def explain(self, graphs: dict) -> None:
        """Reason"""
        data_location = f"{self.temp}/{graphs[self.ontology_graph_iri]}"
        catalog_location = f"{self.temp}/{CATALOG_FILENAME}"
        cmd = [
            "explain",
            "--input",
            data_location,
            "--reasoner",
            self.reasoner,
            "-M",
            self.mode,
            "--max",
            str(self.max_explanations),
            "--catalog",
            catalog_location,
            # the catalog has every import: never fetch one from its IRI
            "--local-imports-only",
            "--explanation",
            f"{self.temp}/{MD_FILENAME}",
        ]
        if self.output_graph_iri:
            # Ask the jar to also write the explanation axioms (the justification for the
            # inconsistency, not the loaded ontology) as N-Triples; write_output_graph()
            # appends the label/comment/source/profile annotation onto this same file.
            cmd += ["--output", f"{self.temp}/{RESULT_FILENAME}", "--format", "nt"]
            if self.skolemize:
                cmd += skolem_args(self.output_graph_iri)
        try:
            response = reasoner_orchestrator(
                cmd, self.max_ram_percentage, self.timeout, lambda: workflow_cancelled(self)
            )
        except ReasonerCancelledError:
            # _execute() reports the cancellation
            return
        raise_on_error(response, "Explanation")
        log_reasoner_warnings(self, response)

    def write_output_graph(self, valid_profiles: list[str]) -> None:
        """Append the validation-result annotation onto the explanation axioms explain() wrote."""
        label = get_output_graph_label(self, self.ontology_graph_iri, "Validation Result")
        annotations = self.build_output_graph_nt(
            label,
            valid_profiles if self.validate_profile else [],
        )
        path = Path(self.temp) / RESULT_FILENAME
        with path.open("a", encoding="utf-8") as f:
            f.write("\n" + annotations)
        send_result(self.client, self.output_graph_iri, path)
        post_provenance(self)

    def make_entities(self, text: str, valid_profiles: list) -> Entities:
        """Make entities"""
        values = [[text], [self.ontology_graph_iri], [self.reasoner]]
        if self.validate_profile:
            values.append(valid_profiles)
        entities = [
            Entity(
                uri="https://eccenca.com/plugin_validateontology/result",
                values=values,
            ),
        ]
        return Entities(entities=entities, schema=self.schema)

    def _execute(self) -> Entities | None:
        """Run the workflow operator."""
        graphs, missing = self.get_graphs_tree()
        self.get_graphs(graphs, missing)
        if cancel_workflow(self):
            return None
        create_xml_catalog_file(self.temp, graphs)
        self.explain(graphs)
        if cancel_workflow(self):
            return None
        valid_profiles = self.validate_profiles(graphs) if self.validate_profile else []
        if cancel_workflow(self):
            return None

        if self.output_graph_iri:
            self.write_output_graph(valid_profiles)
            if cancel_workflow(self):
                return None

        text = (Path(self.temp) / MD_FILENAME).read_text()
        if text.split("\n", 1)[0] != "No explanations found.":
            if self.stop_at_inconsistencies:
                self.context.report.update(
                    ExecutionReport(
                        operation="validate",
                        error="Inconsistencies found in ontology.",
                        operation_desc="ontologies processed.",
                        entity_count=1,
                    )
                )
            else:
                self.log.warning("Inconsistencies found in ontology.")
        else:
            self.context.report.update(
                ExecutionReport(
                    operation="validate",
                    operation_desc="ontology validated.",
                    entity_count=1,
                )
            )
        return self.make_entities(text, valid_profiles)

    def execute(self, inputs: Sequence, context: ExecutionContext) -> Entities | None:  # noqa: ARG002
        """Execute plugin with a temporary directory"""
        self.validate_parameters()
        self.client = get_client(context)
        if self.ontology_graph_iri not in self.client.graphs:
            raise ValueError(f"Ontology graph does not exist: {self.ontology_graph_iri}")

        self.context = context
        context.report.update(
            ExecutionReport(
                operation="validate",
                operation_desc="ontologies validated.",
            )
        )

        with TemporaryDirectory() as self.temp:
            return self._execute()
