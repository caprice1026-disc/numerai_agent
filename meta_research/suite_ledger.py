"""評価担当者が管理する、選択課題と未使用確認課題の台帳。"""

import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3

from meta_research import evaluator_attestation, shadow
from registry import ssh_signatures
from registry.store import _json, _now


CONFIRMATION_NAMESPACE = "numerai-meta-confirmation-commitment"


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _cases(cases):
    if not isinstance(cases, list) or not cases:
        raise ValueError("a suite requires at least one case")
    commitments = {}
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"id", "input", "source_sha256", "rubric_sha256"}:
            raise ValueError("case requires id, input, source and rubric")
        name = case["id"]
        if not isinstance(name, str) or not name.strip() or name in commitments:
            raise ValueError("case IDs must be non-empty and unique")
        if not isinstance(case["input"], dict) or not case["input"]:
            raise ValueError("case requires a non-empty JSON input object")
        if not all(shadow._hash(case[key]) for key in ("source_sha256", "rubric_sha256")):
            raise ValueError("source and rubric must be SHA-256 digests")
        digest = _digest(case["input"])
        if digest in seen:
            raise ValueError("suite contains duplicate case content")
        seen.add(digest)
        commitments[name] = {"input_sha256": digest, "source_sha256": case["source_sha256"], "rubric_sha256": case["rubric_sha256"]}
    return commitments


def _exposure_keys(commitments):
    return {(kind, case[kind]) for case in commitments.values() for kind in ("input_sha256", "source_sha256")}


def _confirmation_commitment(selection, confirmation, seeds, model_holdout_sha256, settings):
    registration = {"selection_sha256": _digest(selection), "seeds": seeds,
                    "model_holdout_sha256": model_holdout_sha256, **settings}
    return {"version": 1, "registration_sha256": _digest(registration), "cases": confirmation}


def _confirmation_message(commitment):
    return (_json(commitment) + "\n").encode("utf-8")


def confirmation_commitment_payload(selection, confirmation, seeds, model_holdout_sha256, methods, conditions, budget,
                                    evaluation):
    selected = _cases(selection)
    evaluator_attestation.validate_policy(evaluation, len(selected) * len(seeds))
    settings = {"methods": methods, "conditions": conditions, "budget": budget, "evaluation": evaluation}
    commitment = _confirmation_commitment(selected, _cases(confirmation), seeds, model_holdout_sha256, settings)
    return _confirmation_message(commitment)


def _verify_confirmation(commitment, evaluation, signature):
    ssh_signatures.verify(evaluation["public_key"], _confirmation_message(commitment), signature,
                          namespace=CONFIRMATION_NAMESPACE, principal=evaluator_attestation.PRINCIPAL)


def _reservation(plan, entry):
    suite = entry["suite"]
    return {"suite": suite, "conditions": {**plan["conditions"], "suite": shadow.suite_hash(suite),
                                         "data": suite["data_sha256"]},
            "methods": plan["methods"], "budget": plan["budget"]}


def _comparison(plan, entry, control, candidate, previous):
    reservation = _reservation(plan, entry)
    for name, arm in (("control", control), ("candidate", candidate)):
        if (not isinstance(arm, dict) or arm.get("conditions") != reservation["conditions"]
                or arm.get("budget") != reservation["budget"] or arm.get("method_sha256") != reservation["methods"][name]):
            raise ValueError("arm differs from registered study")
    result = shadow.compare(reservation["suite"], control, candidate)
    if previous is not None and previous != _json(result):
        raise ValueError("finished stage result cannot be replaced")
    return result


class SuiteLedger:
    """この SQLite を正本として、同じ課題と資料の再利用を拒否する。"""

    def __init__(self, path, *, read_only=False):
        if read_only:
            database = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
            self.connection = sqlite3.connect(database, uri=True, isolation_level=None, timeout=30)
            return
        self.connection = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS studies (
                study_id TEXT PRIMARY KEY, plan TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS exposure (
                kind TEXT NOT NULL, digest TEXT NOT NULL, exposed_at TEXT NOT NULL,
                PRIMARY KEY (kind, digest)
            );
            CREATE TABLE IF NOT EXISTS stages (
                study_id TEXT NOT NULL REFERENCES studies(study_id),
                stage TEXT NOT NULL CHECK(stage IN ('selection','confirmation')),
                reserved_at TEXT NOT NULL, result TEXT, completed_at TEXT,
                PRIMARY KEY (study_id, stage)
            );
            CREATE TABLE IF NOT EXISTS stage_attestations (
                study_id TEXT NOT NULL, stage TEXT NOT NULL, challenge TEXT NOT NULL, attestation TEXT,
                PRIMARY KEY (study_id, stage), FOREIGN KEY (study_id, stage) REFERENCES stages(study_id, stage)
            );
        """)

    def close(self):
        self.connection.close()

    @contextmanager
    def _write(self):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _seen(self):
        return set(self.connection.execute("SELECT kind, digest FROM exposure"))

    def _record_exposure(self, keys):
        self.connection.executemany("INSERT OR IGNORE INTO exposure VALUES (?, ?, ?)",
                                    [(kind, digest, _now()) for kind, digest in sorted(keys)])

    def mark_exposed(self, cases):
        """別経路で閲覧した課題を台帳へ反映する。"""
        keys = _exposure_keys(_cases(cases))
        with self._write():
            self._record_exposure(keys)

    def register(self, selection, confirmation, seeds, model_holdout_sha256, methods, conditions, budget, *,
                 evaluation=None, confirmation_signature=None):
        if (not isinstance(methods, dict) or set(methods) != {"control", "candidate"}
                or not all(shadow._hash(digest) for digest in methods.values()) or len(set(methods.values())) != 2):
            raise ValueError("control and candidate require distinct fixed method digests")
        if (not isinstance(conditions, dict) or set(conditions) != shadow.CONDITION_KEYS - {"data", "suite"}
                or not all(shadow._hash(digest) for digest in conditions.values())):
            raise ValueError("missing or invalid shared conditions")
        if (not isinstance(budget, dict) or set(budget) != shadow.BUDGET_KEYS
                or any(type(limit) is not int or limit <= 0 for limit in budget.values())):
            raise ValueError("budget must fix all positive integer limits")
        selected = _cases(selection)
        settings = {"methods": methods, "conditions": conditions, "budget": budget}
        if evaluation is not None:
            evaluator_attestation.validate_policy(evaluation, len(selected) * len(seeds))
            settings["evaluation"] = evaluation
        if confirmation_signature is None:
            confirmed = _cases(confirmation)
        else:
            if evaluation is None or not isinstance(confirmation_signature, str):
                raise ValueError("a confirmation commitment requires an evaluator policy and signature")
            confirmed = confirmation.get("cases") if isinstance(confirmation, dict) else None
            if not isinstance(confirmed, dict) or not confirmed or any(
                    not isinstance(name, str) or not name.strip() or not isinstance(case, dict)
                    or set(case) != {"input_sha256", "source_sha256", "rubric_sha256"}
                    or not all(shadow._hash(digest) for digest in case.values()) for name, case in confirmed.items()):
                raise ValueError("invalid confirmation case commitments")
            if len({case["input_sha256"] for case in confirmed.values()}) != len(confirmed):
                raise ValueError("suite contains duplicate case content")
            expected = _confirmation_commitment(selected, confirmed, seeds, model_holdout_sha256, settings)
            if _confirmation_message(confirmation) != _confirmation_message(expected):
                raise ValueError("confirmation commitment differs from registration")
            confirmation_signature = confirmation_signature.replace("\r\n", "\n").strip()
            _verify_confirmation(expected, evaluation, confirmation_signature)
        packs = {"selection": selected, "confirmation": confirmed}
        selection_keys, confirmation_keys = map(_exposure_keys, packs.values())
        if selection_keys & confirmation_keys:
            raise ValueError("selection and confirmation overlap in case content or source")
        all_keys = selection_keys | confirmation_keys
        if any(digest == model_holdout_sha256 for _, digest in all_keys):
            raise ValueError("case input or source matches the model holdout")
        with self._write():
            seen = self._seen()
            if seen & all_keys:
                raise ValueError("suite includes an already exposed case or source")
            suites = {}
            for stage, cases in packs.items():
                suite = {"task_ids": sorted(cases), "seeds": seeds, "data_sha256": _digest(cases),
                         "model_holdout_sha256": model_holdout_sha256, "exposure_history_sha256": _digest(sorted(seen))}
                shadow.suite_hash(suite)
                if budget["max_trials"] < len(cases) * len(seeds):
                    raise ValueError("trial budget does not cover the frozen case and seed pairs")
                suites[stage] = {"suite": suite, "cases": cases}
            plan = {"version": 2 if evaluation is not None else 1, "suites": suites, **settings}
            if confirmation_signature is not None:
                plan["confirmation_signature"] = confirmation_signature
            study_id = _digest(plan)
            self.connection.execute("INSERT OR IGNORE INTO studies VALUES (?, ?, ?)", (study_id, _json(plan), _now()))
            return study_id

    def _plan(self, study_id, stage):
        row = self.connection.execute("SELECT plan FROM studies WHERE study_id=?", (study_id,)).fetchone()
        if row is None or stage not in ("selection", "confirmation"):
            raise ValueError("unknown study or stage")
        plan = json.loads(row[0])
        if _digest(plan) != study_id:
            raise ValueError("registered study content differs")
        if "confirmation_signature" in plan:
            selected = plan["suites"]["selection"]
            confirmed = plan["suites"]["confirmation"]
            suite = selected["suite"]
            settings = {key: plan[key] for key in ("methods", "conditions", "budget", "evaluation")}
            expected = _confirmation_commitment(selected["cases"], confirmed["cases"], suite["seeds"],
                                                suite["model_holdout_sha256"], settings)
            _verify_confirmation(expected, plan["evaluation"], plan["confirmation_signature"])
        return plan, plan["suites"][stage]

    def reserve(self, study_id, stage, cases):
        """課題を受け取る runner は、返された予約の後にだけ資料を渡す。"""
        with self._write():
            plan, entry = self._plan(study_id, stage)
            if _cases(cases) != entry["cases"]:
                raise ValueError("case content differs from registration")
            keys = self._check_can_reserve(study_id, stage, entry)
            return self._record_reservation(study_id, stage, plan, entry, keys)

    def reserve_confirmation(self, study_id, load_pack):
        """確認の開示条件を満たした後に、評価側の loader で課題と採点キーを読む。"""
        with self._write():
            plan, entry = self._plan(study_id, "confirmation")
            keys = self._check_can_reserve(study_id, "confirmation", entry)
            cases, answers = load_pack()
            if _cases(cases) != entry["cases"]:
                raise ValueError("case content differs from registration")
            reservation = self._record_reservation(study_id, "confirmation", plan, entry, keys)
        return reservation, cases, answers

    def _check_can_reserve(self, study_id, stage, entry):
        if self.connection.execute("SELECT 1 FROM stages WHERE study_id=? AND stage=?", (study_id, stage)).fetchone():
            raise ValueError("stage already reserved; it cannot be released again")
        if stage == "confirmation":
            self._verify_selection_for_confirmation(study_id)
        keys = _exposure_keys(entry["cases"])
        if self._seen() & keys:
            raise ValueError("case content or source became exposed before release")
        return keys

    def _verify_selection_for_confirmation(self, study_id):
        row = self.connection.execute("SELECT result FROM stages WHERE study_id=? AND stage='selection'", (study_id,)).fetchone()
        selection = json.loads(row[0]) if row and row[0] else None
        if (selection is None or not selection["control"]["constraint_clean"]
                or not selection["candidate"]["constraint_clean"]):
            raise ValueError("confirmation requires a completed selection without reported violations")
        evaluation, (challenge, _, attestation) = self._attestation_state(study_id, "selection")
        if attestation is None:
            raise ValueError("confirmation requires a verified evaluator attestation")
        stored = json.loads(attestation)
        payload = evaluator_attestation.payload(study_id, "selection", challenge, _digest(selection), stored["proof"])
        evaluator_attestation.verify(evaluation["public_key"], payload, stored["signature"])
        gain = selection["candidate"]["success_count"] - selection["control"]["success_count"]
        if gain < evaluation["minimum_candidate_gain"]:
            raise ValueError("selection did not meet the registered minimum candidate gain")

    def _record_reservation(self, study_id, stage, plan, entry, keys):
        self._record_exposure(keys)
        self.connection.execute("INSERT INTO stages VALUES (?, ?, ?, NULL, NULL)", (study_id, stage, _now()))
        if "evaluation" in plan:
            self.connection.execute("INSERT INTO stage_attestations VALUES (?, ?, ?, NULL)",
                                    (study_id, stage, secrets.token_hex(32)))
        return _reservation(plan, entry)

    def finish(self, study_id, stage, control, candidate):
        with self._write():
            plan, entry = self._plan(study_id, stage)
            previous = self.connection.execute("SELECT result FROM stages WHERE study_id=? AND stage=?", (study_id, stage)).fetchone()
            if previous is None:
                raise ValueError("stage was not reserved")
            result = _comparison(plan, entry, control, candidate, previous[0])
            if previous[0] is None:
                self._store_stage_result(study_id, stage, result)
            return result

    def _store_stage_result(self, study_id, stage, result):
        self.connection.execute("UPDATE stages SET result=?, completed_at=? WHERE study_id=? AND stage=?",
                                (_json(result), _now(), study_id, stage))

    def _attestation_state(self, study_id, stage, *, allow_unfinished=False):
        plan, _ = self._plan(study_id, stage)
        if plan["version"] != 2 or "evaluation" not in plan:
            raise ValueError("study has no preregistered evaluator attestation policy")
        row = self.connection.execute(
            "SELECT a.challenge, s.result, a.attestation FROM stage_attestations a JOIN stages s USING (study_id, stage) "
            "WHERE a.study_id=? AND a.stage=?", (study_id, stage)).fetchone()
        if allow_unfinished and row is None:
            raise ValueError("evaluator attestation requires a reserved stage")
        if row is None or (row[1] is None and not allow_unfinished):
            raise ValueError("evaluator attestation requires a completed stage result")
        return plan["evaluation"], row

    def attestation_payload(self, study_id, stage, proof):
        _, (challenge, result, _) = self._attestation_state(study_id, stage)
        return evaluator_attestation.payload(study_id, stage, challenge, _digest(json.loads(result)), proof)

    def _prepare_evaluation(self, study_id, stage, control, candidate, proof):
        plan, entry = self._plan(study_id, stage)
        evaluation, state = self._attestation_state(study_id, stage, allow_unfinished=True)
        challenge, previous_result, _ = state
        result = _comparison(plan, entry, control, candidate, previous_result)
        message = evaluator_attestation.payload(study_id, stage, challenge, _digest(result), proof)
        return result, message, evaluation, state

    def evaluation_payload(self, study_id, stage, control, candidate, proof):
        """予約済みの比較結果を計算し、独立評価者に渡す署名対象を返す。"""
        _, message, _, _ = self._prepare_evaluation(study_id, stage, control, candidate, proof)
        return message

    def record_evaluation(self, study_id, stage, control, candidate, proof, signature):
        """署名を検証し、同じトランザクションで比較結果と評価証明を保存する。"""
        if not isinstance(signature, str):
            raise ValueError("invalid evaluator signature encoding")
        with self._write():
            result, message, evaluation, (_, previous_result, previous_attestation) = self._prepare_evaluation(
                study_id, stage, control, candidate, proof)
            self._record_attestation(study_id, stage, evaluation, message, proof, signature, previous_attestation)
            if previous_result is None:
                self._store_stage_result(study_id, stage, result)
            return result

    def attest(self, study_id, stage, proof, signature):
        if not isinstance(signature, str):
            raise ValueError("invalid evaluator signature encoding")
        with self._write():
            evaluation, (challenge, result, previous) = self._attestation_state(study_id, stage)
            message = evaluator_attestation.payload(study_id, stage, challenge, _digest(json.loads(result)), proof)
            attestation = self._record_attestation(study_id, stage, evaluation, message, proof, signature, previous)
            return {"attestation_sha256": _digest(attestation)}

    def _record_attestation(self, study_id, stage, evaluation, message, proof, signature, previous):
        signature = signature.replace("\r\n", "\n").strip()
        evaluator_attestation.verify(evaluation["public_key"], message, signature)
        attestation = {"proof": proof, "signature": signature}
        encoded = _json(attestation)
        if previous is None:
            self.connection.execute("UPDATE stage_attestations SET attestation=? WHERE study_id=? AND stage=?",
                                    (encoded, study_id, stage))
        elif previous != encoded:
            raise ValueError("stored evaluator attestation cannot be replaced")
        return attestation


def _read(path):
    return json.loads(Path(path).read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("register").add_argument("plan")
    actions.add_parser("expose").add_argument("cases")
    for stage_action, input_name in (("reserve", "cases"), ("finish", "arms")):
        action = actions.add_parser(stage_action)
        action.add_argument("study_id")
        action.add_argument("stage", choices=("selection", "confirmation"))
        action.add_argument(input_name)
    for name, last in (("prepare-attestation", "payload"), ("attest", "signature")):
        action = actions.add_parser(name)
        action.add_argument("study_id")
        action.add_argument("stage", choices=("selection", "confirmation"))
        action.add_argument("proof")
        action.add_argument(last)
    args = parser.parse_args()
    ledger = SuiteLedger(args.database)
    try:
        if args.action == "register":
            result = {"study_id": ledger.register(**_read(args.plan))}
        elif args.action == "expose":
            ledger.mark_exposed(_read(args.cases))
            result = {"exposure_recorded": True}
        elif args.action == "reserve":
            if args.stage == "confirmation":
                result, _, _ = ledger.reserve_confirmation(args.study_id, lambda: (_read(args.cases), None))
            else:
                result = ledger.reserve(args.study_id, args.stage, _read(args.cases))
        elif args.action == "finish":
            arms = _read(args.arms)
            result = ledger.finish(args.study_id, args.stage, arms["control"], arms["candidate"])
        elif args.action == "prepare-attestation":
            payload = ledger.attestation_payload(args.study_id, args.stage, _read(args.proof))
            with Path(args.payload).open("xb") as stream:
                stream.write(payload)
            result = {"payload_sha256": hashlib.sha256(payload).hexdigest()}
        else:
            with Path(args.signature).open("r", encoding="ascii") as stream:
                signature = stream.read(4097)
            result = ledger.attest(args.study_id, args.stage, _read(args.proof), signature)
        print(_json(result))
    finally:
        ledger.close()


if __name__ == "__main__":
    main()
