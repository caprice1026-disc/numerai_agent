"""Numerai model uploadとsubmissionの読み取り状態を取得する。

関連付けに使えるスキーマ項目も取得する。実際に観測できる関連は応答内容に従う。
"""


QUERY = """
query ($model: ID!) {
  computePickles(modelId: $model, unassigned: false) {
    id modelId validationStatus diagnosticsStatus triggerStatus assignedModelSlots
    dataVersionId dockerImageId insertedAt updatedAt
    triggers { id computePickleUploadId roundId submissionId status }
  }
  submissions(modelId: $model) {
    id triggerId selected tickersAcceptedCount tickersSubmittedCount insertedAt
    round { id number }
  }
}
"""


def read_model_records(api, model_id):
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("model_id must be a non-empty string")
    response = api.raw_query(QUERY, {"model": model_id}, authorization=True)
    if not isinstance(response, dict) or response.get("errors"):
        raise RuntimeError("Numerai model state query failed")
    data = response.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("computePickles"), list) or not isinstance(data.get("submissions"), list):
        raise RuntimeError("Numerai returned an incomplete model state")
    for upload in data["computePickles"]:
        if not isinstance(upload, dict) or not upload.get("id"):
            raise RuntimeError("Numerai returned an invalid upload record")
    for submission in data["submissions"]:
        if not isinstance(submission, dict) or not submission.get("id"):
            raise RuntimeError("Numerai returned an invalid submission record")
    return {"model_id": model_id, "uploads": data["computePickles"], "submissions": data["submissions"]}


def read_model_state(api, model_id):
    state = read_model_records(api, model_id)
    round_number = api.get_current_round()
    if type(round_number) is not int or round_number <= 0:
        raise RuntimeError("Numerai returned an invalid current round")
    return {**state, "current_round": round_number}
