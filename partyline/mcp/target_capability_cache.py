"""Epoch-bound cache for capabilities queried on lines other than the attachment's home."""

import json
import threading


class TargetCapabilityCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._epoch = None
        self._states = {}

    def set_epoch(self, epoch):
        with self._lock:
            if self._epoch != epoch:
                self._states.clear()
                self._epoch = epoch

    def get(self, conv_id, epoch, version, live):
        if epoch is None:
            return None
        with self._lock:
            entry = self._states.get(conv_id)
            if entry and entry[0] == epoch and (entry[1] == version if version is not None else live):
                return dict(entry[2])
        return None

    def put(self, conv_id, result, epoch, version, live):
        token = result.get("capability_version")
        if not (live and isinstance(token, str) and result.get("target_conv_id") == conv_id):
            return
        token_epoch = token.partition(":")[0]
        if ((epoch != "legacy" and token_epoch != epoch)
                or (version is not None and token != version)):
            return
        with self._lock:
            if self._epoch == epoch:
                if len(self._states) > 64:
                    self._states.pop(next(iter(self._states)))
                self._states[conv_id] = (epoch, token, result)


def parse_stream_update(line):
    try:
        update = json.loads(line)
    except (ValueError, AttributeError) as exc:
        raise ValueError("invalid capability version") from exc
    if not isinstance(update, dict) or not isinstance(update.get("version"), str):
        raise ValueError("invalid capability version")
    targets = update.get("targets")
    if targets is None:
        return update["version"]
    if not isinstance(targets, dict) or any(
            not isinstance(target, str) or not isinstance(token, str)
            for target, token in targets.items()):
        raise ValueError("invalid target capability versions")
    return {"version": update["version"], "targets": targets}
