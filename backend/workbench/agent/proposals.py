"""Shared import identity for existing clients."""
import sys

from ..repository import proposals

ProposalAdmissionConflict = proposals.ProposalAdmissionConflict
ProposalStore = proposals.ProposalStore
_prepared_digest = proposals._prepared_digest
_read_complete_records = proposals._read_complete_records
_unique_prepared_object = proposals._unique_prepared_object
sys.modules[__name__] = proposals
