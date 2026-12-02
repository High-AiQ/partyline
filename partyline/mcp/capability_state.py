"""The bridge's view of its attachment's capabilities: read once, trusted while the stream is quiet."""

from .client import ApiError


class CapabilityState:
    """Mixin for MCPServer: it owns the cache, the revision bookkeeping and the tool-list signature."""

    def _valid_version(self, conv_id=None):
        """The revision the last read is current at, while the live stream vouches for it."""
        with self._read_lock:
            if self._stream_live:
                if conv_id:
                    return self._pushed_targets.get(conv_id)
                if self._capability_version is not None \
                        and self._capability_version == self._pushed_version:
                    return self._capability_version
        return None

    def _stream_is_live(self):
        with self._read_lock:
            return self._stream_live and self._target_versions_supported

    def _stream_epoch(self):
        with self._read_lock:
            return self._pushed_epoch if self._stream_live and self._target_versions_supported else None

    def _accept_capability_update(self, update):
        if isinstance(update, dict):
            version, targets = update.get("version"), update.get("targets", {})
            supports_targets = isinstance(update.get("targets"), dict)
        else:
            version, targets, supports_targets = update, {}, False
        if not isinstance(version, str) or not isinstance(targets, dict) or any(
                not isinstance(target, str) or not isinstance(token, str)
                for target, token in targets.items()):
            return False
        with self._read_lock:
            epoch = version.partition(":")[0]
            changed_epoch = self._pushed_epoch != epoch
            self._pushed_version, self._pushed_targets = version, targets
            self._pushed_epoch, self._target_versions_supported = epoch, supports_targets
            self._stream_live = True
        if changed_epoch and (reset := getattr(self.client, "set_capability_epoch", None)):
            reset(epoch)
        return version == self._capability_version or self._refresh_signature()

    def _state(self):
        """Capabilities: the last read while the pushed stream says nothing changed since.

        One read serves the watcher and a tool call that both need the same pushed revision.
        """
        if self._revoked:
            raise ApiError("attachment credential is no longer valid")
        with self._fetch_lock:
            if self._valid_version() is not None and self._last_state is not None:
                with self._read_lock:
                    return dict(self._last_state)
            state = self.client.capabilities()
            with self._read_lock:
                self._last_state = state
                self._capability_version = state.get("capability_version")
        if state.get("capability_version"):
            self._watch_ready.set()  # a revision to follow: any adapter's process gets the stream
        return state

    def _distrust(self, exc):
        """A refused operation: the next call asks the server again."""
        if isinstance(exc, ApiError) and ("HTTP 401" in str(exc) or "HTTP 403" in str(exc)):
            with self._read_lock:
                self._capability_version = None

    @staticmethod
    def _signature(state):
        screen_state = ((bool(state.get("screen_read")), bool(state.get("screen_control")),
                         bool(state.get("screen_windows")), bool(state.get("window_access")))
                        if state.get("dynamic_screen_tools") else ())
        screen_state += (bool(state.get("bridge_open")),)
        return (state.get("kind"), state.get("role"), state.get("conv_id"),
                state.get("attachment_id"), bool(state.get("is_lead")),
                tuple(sorted(state.get("actions", []))), screen_state)

    def _refresh_signature(self):
        """Fetch capabilities after the server reports a version change."""
        try:
            state = self._state()
        except (ApiError, OSError) as exc:
            self._revoked = self._revoked or "HTTP 401" in str(exc)
            return False
        signature = self._signature(state)
        if self._state_signature is not None and signature != self._state_signature:
            self.send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        self._state_signature = signature
        return True
