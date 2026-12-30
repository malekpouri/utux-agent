"""Export of the contract schemas as JSON Schema files.

One file is written per contract, so that other tools can validate project
files without utux. A JSON Schema states the fields, their types and the
closed sets. It does not state the rules between fields, such as "a verified
claim needs evidence"; those are checked only by utux itself.
"""

import json
from pathlib import Path

from utux.errors import AtomicWriteError, SchemaExportError
from utux.evalkit.annotation import (
    Adjudication,
    AnnotationBatch,
    AnnotationPool,
    ExtractionWork,
    LabellingWork,
    ReferenceClaims,
)
from utux.evalkit.evaluation_record import (
    EvaluationLook,
    EvaluationPrediction,
    EvaluationRecord,
    EvaluationTrace,
)
from utux.evalkit.existence_items import ExistenceItem
from utux.evalkit.gold import GoldItem
from utux.schemas.approval import ApprovalRequest, ApprovalResponse
from utux.schemas.artifact_metadata import ArtifactMetadata
from utux.schemas.base import ContractDocument
from utux.schemas.claim_ledger import ClaimLedgerEntry
from utux.schemas.claim_limits import ClaimLimits
from utux.schemas.event import Event
from utux.schemas.literature_search import LiteratureSearch
from utux.schemas.metrics import MetricsFile
from utux.schemas.project_config import ProjectConfig
from utux.schemas.result_record import ResultRecord
from utux.schemas.run_manifest import RunManifest
from utux.schemas.run_record import RunRecord
from utux.schemas.source_record import SourceRecord
from utux.tools.manifest import ServerManifest
from utux.verification.record import VerificationTrace
from utux.verification.support import VerificationRun
from utux.workspace.atomic import atomic_write_text

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"

NOT_SUFFICIENT = (
    "utux applies further rules between fields; "
    "passing this schema is necessary but not sufficient."
)

CONTRACTS: dict[str, type[ContractDocument]] = {
    "project_config": ProjectConfig,
    "artifact_metadata": ArtifactMetadata,
    "event": Event,
    "claim_ledger_entry": ClaimLedgerEntry,
    "claim_limits": ClaimLimits,
    "result_record": ResultRecord,
    "run_manifest": RunManifest,
    "run_record": RunRecord,
    "approval_request": ApprovalRequest,
    "approval_response": ApprovalResponse,
    "source_record": SourceRecord,
    "literature_search": LiteratureSearch,
    "gold_item": GoldItem,
    "metrics": MetricsFile,
    "annotation_pool": AnnotationPool,
    "annotation_batch": AnnotationBatch,
    "extraction_work": ExtractionWork,
    "labelling_work": LabellingWork,
    "adjudication": Adjudication,
    "reference_claims": ReferenceClaims,
    "existence_item": ExistenceItem,
    "mcp_server_manifest": ServerManifest,
    "verification_trace": VerificationTrace,
    "verification_run": VerificationRun,
    "evaluation_record": EvaluationRecord,
    "evaluation_prediction": EvaluationPrediction,
    "test_look": EvaluationLook,
    "evaluation_trace": EvaluationTrace,
}
"""Every file contract, by the name used for its schema file."""


def export_json_schemas(directory: Path) -> tuple[Path, ...]:
    """Write `<name>.schema.json` for every contract into a directory.

    The directory is created if it does not exist. Existing schema files are
    replaced; other files in the directory are left alone. The output is the
    same for the same version of utux.

    Returns:
        The files written, in the order of `CONTRACTS`.

    Raises:
        SchemaExportError: If the directory cannot be created or a file
            cannot be written.
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise SchemaExportError(
            f"cannot use {directory} as a directory: {error.strerror}"
        ) from error
    written = []
    for name, model in CONTRACTS.items():
        schema = {"$schema": JSON_SCHEMA_DIALECT, **model.model_json_schema()}
        own = schema.get("description")
        schema["description"] = f"{own}\n\n{NOT_SUFFICIENT}" if own else NOT_SUFFICIENT
        text = json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        path = directory / f"{name}.schema.json"
        try:
            atomic_write_text(path, text)
        except AtomicWriteError as error:
            raise SchemaExportError(str(error)) from error
        written.append(path)
    return tuple(written)
