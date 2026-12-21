"""Scripted model support for Graph regression suites; never used by services."""


class JsonReplyModel:
    """Preserve scripted text and native tool calls exactly as returned."""

    def bind_tools(self, tools, *, parallel_tool_calls):
        assert parallel_tool_calls is False
        self.bound_tools = tools
        return self
