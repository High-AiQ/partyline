"""Stable fingerprints for the capability snapshots and per-line revisions."""

import hashlib
import json

DELETED = hashlib.sha256(b"deleted capability target").digest()


def state_fingerprint(state):
    from .hierarchy_contracts import CapabilityState
    response = CapabilityState.model_validate(state).model_dump(mode="json")
    response.pop("capability_version", None)
    packed = json.dumps(response, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(packed.encode()).digest()


def target_token(epoch, target_id, fingerprint):
    packed = json.dumps([target_id, fingerprint.hex()], separators=(",", ":"))
    return f"{epoch}:{hashlib.sha256(packed.encode()).hexdigest()}"
