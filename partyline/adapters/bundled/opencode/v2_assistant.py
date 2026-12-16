"""Incremental assistant row handling for the OpenCode v2 transcript."""

from partyline.adapters.bundled.opencode.row_error import announce, error_cause


class AssistantRows:
    """Relay finalized text and activity, then settle completed assistant rows."""

    def _assistant_init(self):
        self._assistant_text: dict[str, set[int]] = {}
        self._assistant_activity: dict[str, set[int]] = {}

    async def _assistant_row(self, ident, data):
        timing = data.get("time")
        if not isinstance(timing, dict):
            return True
        streamed, completed = timing.get("streamed") is not None, timing.get("completed") is not None
        if not streamed and not completed:
            return True
        content = data.get("content", [])
        content = content if isinstance(content, list) else []
        text_parts = [part for part in content if isinstance(part, dict)
                      and part.get("type") == "text" and isinstance(part.get("text"), str)
                      and part["text"].strip()]
        posted = self._assistant_text.setdefault(ident, set())
        has_text = bool(posted) or bool(text_parts)
        if streamed or completed:
            for index, part in enumerate(content):
                if (index in posted or not isinstance(part, dict) or part.get("type") != "text"
                        or not isinstance(part.get("text"), str) or not part["text"].strip()):
                    continue
                self.provider_failed = False
                await self.post(self.att["name"], "agent", part["text"])
                posted.add(index)
        has_text = bool(posted) or bool(text_parts)
        if not has_text:
            emitted = self._assistant_activity.setdefault(ident, set())
            note = self.att.get("on_activity")
            for index, part in enumerate(content):
                if (index in emitted or not isinstance(part, dict)
                        or part.get("type") not in ("tool", "reasoning")):
                    continue
                if note:
                    label = "thinking" if part["type"] == "reasoning" else (
                        part.get("tool") or part.get("name", "")
                    )
                    await note(label)
                emitted.add(index)
        elif streamed and not completed:
            emitted = self._assistant_activity.setdefault(ident, set())
            note = self.att.get("on_activity")
            for index, part in enumerate(content):
                if (index in emitted or not isinstance(part, dict) or part.get("type") != "tool"):
                    continue
                if note:
                    await note(part.get("tool") or part.get("name", ""))
                emitted.add(index)
        if not completed:
            return True
        await self.note_turn_usage((ident, data))
        if not has_text and (cause := error_cause(data)):
            await announce(self, cause, True, "model error")
        self._seen.add(ident)
        self._row_versions.pop(ident, None)
        self._assistant_text.pop(ident, None)
        self._assistant_activity.pop(ident, None)
        return True
