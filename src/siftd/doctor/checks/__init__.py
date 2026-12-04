"""Ordered registry of built-in health checks."""

from siftd.doctor.checks.adapter_stale import AdapterStaleCheck
from siftd.doctor.checks.config_valid import ConfigValidCheck
from siftd.doctor.checks.cost_coverage import CostCoverageCheck
from siftd.doctor.checks.db_blob_orphans import DbBlobOrphansCheck
from siftd.doctor.checks.db_blob_refcount_drift import DbBlobRefcountDriftCheck
from siftd.doctor.checks.db_fk_integrity import DbFkIntegrityCheck
from siftd.doctor.checks.db_trigger_presence import DbTriggerPresenceCheck
from siftd.doctor.checks.derivative_tags import DerivativeTagsCheck
from siftd.doctor.checks.derived_rollups import DerivedRollupsCheck
from siftd.doctor.checks.drop_ins_valid import DropInsValidCheck
from siftd.doctor.checks.embed_config import EmbedConfigCheck
from siftd.doctor.checks.embeddings_available import EmbeddingsAvailableCheck
from siftd.doctor.checks.embeddings_compat import EmbeddingsCompatCheck
from siftd.doctor.checks.embeddings_stale import EmbeddingsStaleCheck
from siftd.doctor.checks.freelist import FreelistCheck
from siftd.doctor.checks.fts_integrity import FtsIntegrityCheck
from siftd.doctor.checks.fts_stale import FtsStaleCheck
from siftd.doctor.checks.fts_tripwire import FtsTripwireCheck
from siftd.doctor.checks.ingest_errors import IngestErrorsCheck
from siftd.doctor.checks.ingest_pending import IngestPendingCheck
from siftd.doctor.checks.orphaned_chunks import OrphanedChunksCheck
from siftd.doctor.checks.pending_tags import PendingTagsCheck
from siftd.doctor.checks.pricing_provenance import PricingProvenanceCheck
from siftd.doctor.checks.schema_current import SchemaCurrentCheck
from siftd.doctor.checks.tool_aliases import ToolAliasesCheck
from siftd.doctor.checks.workspace_identity import WorkspaceIdentityCheck

# Public imports retained for callers that construct findings and check contexts.
from siftd.doctor.contract import Check as Check
from siftd.doctor.contract import CheckContext as CheckContext
from siftd.doctor.contract import CheckCost as CheckCost
from siftd.doctor.contract import CheckInfo as CheckInfo
from siftd.doctor.contract import Finding as Finding

# Registry of built-in checks
BUILTIN_CHECKS: list[Check] = [
    IngestPendingCheck(),
    IngestErrorsCheck(),
    AdapterStaleCheck(),
    EmbedConfigCheck(),
    EmbeddingsAvailableCheck(),
    EmbeddingsCompatCheck(),
    EmbeddingsStaleCheck(),
    OrphanedChunksCheck(),
    CostCoverageCheck(),
    PricingProvenanceCheck(),
    DropInsValidCheck(),
    FreelistCheck(),
    SchemaCurrentCheck(),
    PendingTagsCheck(),
    DerivativeTagsCheck(),
    FtsStaleCheck(),
    FtsTripwireCheck(),
    DerivedRollupsCheck(),
    FtsIntegrityCheck(),
    ConfigValidCheck(),
    WorkspaceIdentityCheck(),
    ToolAliasesCheck(),
    DbFkIntegrityCheck(),
    DbBlobRefcountDriftCheck(),
    DbBlobOrphansCheck(),
    DbTriggerPresenceCheck(),
]
