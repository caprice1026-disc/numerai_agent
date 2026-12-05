"""独立評価者が署名した評価証明を検証する。"""

from meta_research.shadow import _hash
from registry import ssh_signatures
from registry.store import _json


NAMESPACE = "numerai-agent-evaluation-attestation-v1"
PRINCIPAL = "numerai-independent-evaluator"
PROOF_FIELDS = {"scoring_sha256", "authoritative_usage_sha256", "execution_boundary_sha256", "independent_suite_sha256"}


def validate_policy(policy, selection_size):
    if not isinstance(policy, dict) or set(policy) != {"public_key", "minimum_candidate_gain"}:
        raise ValueError("evaluation policy must fix the public key and minimum candidate gain")
    ssh_signatures.validate_ed25519_public_key(policy["public_key"])
    minimum = policy["minimum_candidate_gain"]
    if type(minimum) is not int or not 1 <= minimum <= selection_size:
        raise ValueError("minimum candidate gain must be feasible and positive")


def payload(study_id, stage, challenge, result_sha256, proof):
    if (not all(_hash(value) for value in (study_id, challenge, result_sha256)) or stage not in {"selection", "confirmation"}
            or not isinstance(proof, dict) or set(proof) != PROOF_FIELDS or not all(_hash(value) for value in proof.values())):
        raise ValueError("attestation requires a fixed stage and four evidence digests")
    return (_json({"version": 1, "study_id": study_id, "stage": stage, "challenge": challenge,
                   "result_sha256": result_sha256, "proof": proof}) + "\n").encode("utf-8")


def verify(public_key, message, signature):
    ssh_signatures.verify(public_key, message, signature, namespace=NAMESPACE, principal=PRINCIPAL)
