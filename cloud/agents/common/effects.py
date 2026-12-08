"""Durable reservation ledger for physical tool calls.

Reserve a stable call ID before dispatch. A reservation without a receipt is
unknown after a crash and must be reconciled with the device task ledger;
it is never permission to dispatch the call again.
"""

import contextlib
import contextvars
from copy import deepcopy
import fcntl
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import tempfile
import time


_current_effect = contextvars.ContextVar('physical_effect', default=None)


def current_effect():
    return _current_effect.get()


@contextlib.contextmanager
def use_effect(ledger, identity):
    token = _current_effect.set((ledger, tuple(identity)))
    try:
        yield
    finally:
        _current_effect.reset(token)


class FileEffectLedger:
    def __init__(self, root: str | Path | None = None) -> None:
        default = Path(__file__).resolve().parents[2] / "data" / "effects"
        self.root = Path(root or os.getenv("SSM_EFFECT_LEDGER_DIR", default))
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)

    @staticmethod
    def _identity(agent_id: str, thread_id: str, run_id: str, step_id: str) -> tuple[str, ...]:
        parts = (agent_id, thread_id, run_id, step_id)
        if any(not isinstance(part, str) or not part for part in parts):
            raise ValueError("agent_id, thread_id, run_id, and step_id are required")
        return parts

    def _paths(self, identity: tuple[str, ...]) -> tuple[Path, Path]:
        name = sha256("\0".join(identity).encode()).hexdigest()
        return self.root / f"{name}.json", self.root / f"{name}.lock"

    @staticmethod
    def _fingerprint(tool: str, params: dict) -> str:
        if not isinstance(tool, str) or not tool or not isinstance(params, dict):
            raise ValueError("tool and JSON object params are required")
        payload = json.dumps({"tool": tool, "params": params}, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return sha256(payload.encode()).hexdigest()

    @staticmethod
    def _view(row: dict, reservation: str | None = None) -> dict:
        view = {
            "status": "observed" if row.get("result") is not None else "unknown",
            "tool": row["tool"],
            "result": row.get("result"),
            "step_id": row["identity"][3],
        }
        if reservation:
            view["reservation"] = reservation
            if reservation == "new":
                view["status"] = "reserved"
        if isinstance(row.get('effect_params'), dict):
            view['effect_params'] = deepcopy(row['effect_params'])
        return view

    def _read(self, path: Path, identity: tuple[str, ...]) -> dict | None:
        if not path.exists():
            return None
        with path.open("r", encoding="utf-8") as source:
            row = json.load(source)
        if tuple(row.get("identity", ())) != identity or not isinstance(row.get("fingerprint"), str):
            raise ValueError(f"Invalid effect ledger record: {path}")
        return row

    def _write(self, path: Path, row: dict) -> None:
        fd, name = tempfile.mkstemp(prefix=".effect-", suffix=".tmp", dir=self.root)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                json.dump(row, target, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                target.flush()
                os.fsync(target.fileno())
            os.replace(name, path)
            dir_fd = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def reserve(self, agent_id: str, thread_id: str, run_id: str, step_id: str, tool: str, params: dict) -> dict:
        identity = self._identity(agent_id, thread_id, run_id, step_id)
        fingerprint = self._fingerprint(tool, params)
        path, lock_path = self._paths(identity)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            row = self._read(path, identity)
            if row is not None:
                if row["fingerprint"] != fingerprint:
                    raise ValueError("effect_call_id_conflict")
                return self._view(row, "existing")
            row = {"identity": list(identity), "tool": tool, "fingerprint": fingerprint,
                   "result": None, "reserved_at": time.time()}
            self._write(path, row)
            return self._view(row, "new")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def mark_result(self, agent_id: str, thread_id: str, run_id: str, step_id: str, result: dict,
                    *, effect_params: dict | None = None) -> dict:
        identity = self._identity(agent_id, thread_id, run_id, step_id)
        if not isinstance(result, dict):
            raise ValueError("result must be a JSON object")
        if effect_params is not None:
            if not isinstance(effect_params, dict):
                raise ValueError('effect_params must be a JSON object')
            json.dumps(effect_params, allow_nan=False)
        path, lock_path = self._paths(identity)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            row = self._read(path, identity)
            if row is None:
                raise ValueError("effect_not_reserved")
            if row["result"] is not None and row["result"] != result:
                raise ValueError("effect_result_conflict")
            if (effect_params is not None and row.get('effect_params') is not None
                    and row['effect_params'] != effect_params):
                raise ValueError('effect_parameters_conflict')
            changed = False
            if row["result"] is None:
                row["result"] = result
                row["observed_at"] = time.time()
                changed = True
            if effect_params is not None and row.get('effect_params') is None:
                row['effect_params'] = deepcopy(effect_params)
                changed = True
            if changed:
                self._write(path, row)
            return self._view(row)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def read(self, agent_id: str, thread_id: str, run_id: str, step_id: str) -> dict | None:
        identity = self._identity(agent_id, thread_id, run_id, step_id)
        path, lock_path = self._paths(identity)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            row = self._read(path, identity)
            return self._view(row) if row is not None else None
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def resolve_clarification(self, agent_id, thread_id, run_id, step_id, *,
                              question_id: str, resume_id: str, result: dict) -> dict:
        """Advance a delegated conversation receipt, retaining every prior fact.

        Physical dispatch receipts remain immutable. A delegated Graph question
        is an intermediate lifecycle receipt, bound to an exact resumed answer.
        """
        identity = self._identity(agent_id, thread_id, run_id, step_id)
        path, lock_path = self._paths(identity)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            row = self._read(path, identity)
            if row is None or row.get("tool") not in {"invoke_skill", "apply_training"}:
                raise ValueError("delegated_effect_required")
            history = row.setdefault("clarification_history", [])
            previous = next((item for item in history if item["resume_id"] == resume_id), None)
            if previous is not None:
                if previous["result"] != result:
                    if (previous["question_id"] != question_id
                            or previous["result"].get("result") not in {"unknown", "timeout", "executing"}):
                        raise ValueError("effect_result_conflict")
                    previous.setdefault("observations", []).append(deepcopy(previous["result"]))
                    previous["result"] = deepcopy(result)
                    previous["ts"] = time.time()
                    row["result"] = deepcopy(result)
                    row["observed_at"] = time.time()
                    self._write(path, row)
                return self._view(row)
            prior = row.get("result") or {}
            if prior.get("result") != "needs_clarification" or prior.get("clarification_id") != question_id:
                raise ValueError("clarification_receipt_mismatch")
            history.append({"question_id": question_id, "resume_id": resume_id,
                            "receipt": deepcopy(prior), "result": deepcopy(result), "ts": time.time()})
            row["result"] = deepcopy(result)
            row["observed_at"] = time.time()
            self._write(path, row)
            return self._view(row)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


    def annotate_execution(self, identity, metadata, *, delegated=False):
        """Reserve the device boundary in the already-authoritative effect row."""
        identity = self._identity(*identity)
        path, lock_path = self._paths(identity)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            row = self._read(path, identity)
            if row is None:
                raise ValueError('effect_not_reserved')
            if row.get('execution') is not None:
                if not delegated:
                    raise ValueError('effect_device_boundary_already_reserved')
                row['execution'].setdefault('delegated', []).append({**metadata, 'reserved_at': time.time()})
            else:
                row['execution'] = {**metadata, 'reserved_at': time.time()}
            self._write(path, row)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def completion_history(self, *, unit_id, transition_id, teaching_id, since,
                           origin_kind, trigger_ref=None, exclude_identity=None):
        """Rebuild completion facts from dispatch rows plus existing observations.

        Unknown pending, accepted and timed-out work cannot establish cooldown.
        Completion observations take precedence over immutable request receipts.
        """
        last = None
        try:
            for path in self.root.glob('*.json'):
                with path.open(encoding='utf-8') as source:
                    row = json.load(source)
                if exclude_identity is not None and tuple(row['identity']) == tuple(exclude_identity):
                    continue
                execution = row.get('execution') or {}
                matching = [item for item in [execution, *execution.get('delegated', [])]
                    if item.get('unit_id') == unit_id and item.get('transition_id') == transition_id
                    and teaching_id in item.get('teaching_ids', []) and item.get('origin_kind') == origin_kind
                    and (trigger_ref is None or item.get('trigger_ref') == trigger_ref)
                    and item.get('reserved_at', row['reserved_at']) >= since]
                if not matching:
                    continue
                identity = tuple(row['identity'])
                observed = self._read(self._paths((*identity[:3], identity[3] + ':completion'))[0],
                                      (*identity[:3], identity[3] + ':completion'))
                receipt = observed or row
                result = receipt.get('result') or {}
                if result.get('result') == 'ok' and result.get('confirmation_scope') == 'completion':
                    completed = receipt.get('observed_at')
                    if (type(completed) not in (int, float) or not math.isfinite(completed)
                            or completed < row['reserved_at']):
                        return False, last
                    last = max(last or 0, completed)
                elif result.get('result') in {'blocked', 'rejected'}:
                    continue
                elif observed is not None and result.get('result') in {'error', 'cancelled'}:
                    continue
                else:
                    return False, last
            return True, last
        except (OSError, ValueError, KeyError, TypeError):
            return False, last
