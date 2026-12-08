"""Cryogen String Switch: pick one of several string inputs, or send hand-edited text.

The frontend (js/string_switch.js) draws a slot strip, a read-only "incoming" pane
showing the highlighted input's latest value, and a button that copies it into the
editor. Runs never change the editor text: only typing or that button does.
"""

from comfy_api.latest import io
from comfy_api.latest import _io
from comfy_execution.graph import ExecutionBlocker

MAX_STRING_INPUTS = 16
PREFIX = "string"
MODE_INPUT = "selected input"
MODE_EDITOR = "editor text"


class CryogenStringSwitchNode(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        template = _io.Autogrow.TemplatePrefix(
            input=io.String.Input(PREFIX, lazy=True, optional=True, force_input=True),
            prefix=PREFIX,
            min=0,
            max=MAX_STRING_INPUTS,
        )
        return io.Schema(
            node_id="CryogenStringSwitch",
            display_name="Cryogen String Switch",
            category="cryogen",
            description=(
                "Connect any number of string sources and click one to highlight it. "
                "'output' chooses what goes out: the highlighted input (only that source "
                "runs) or the editor text (no source runs). Text from constants such as "
                "String (Multiline) shows immediately; computed text shows after a run. "
                "'Load into editor' copies it into the editor; running never changes the editor."
            ),
            inputs=[
                _io.Autogrow.Input("strings", template=template),
                io.Combo.Input("output", options=[MODE_INPUT, MODE_EDITOR], default=MODE_INPUT,
                               tooltip="'selected input': pass the highlighted input through. "
                                       "'editor text': send the editor's contents; no input runs."),
                # Drawn by js/string_switch.js as the slot strip + incoming pane; its value
                # is the highlighted socket key, e.g. "string2".
                # Required so the frontend draws it above the editor (optional widgets go last).
                io.String.Input("selected", default="", socketless=True,
                                extra_dict={"widgetType": "CRYOGEN_STRING_SLOTS"}),
                io.String.Input("text", multiline=True, default="",
                                tooltip="The editor. Sent when 'output' is 'editor text'."),
            ],
            outputs=[io.String.Output("string", display_name="string")],
        )

    @classmethod
    def check_lazy_status(cls, output, selected, text, strings):
        # Here strings maps keys to (socket name, value) pairs, not bare values. Asking
        # for an input that's already evaluated is harmless: ComfyUI filters those out.
        if output == MODE_EDITOR or selected not in (strings or {}):
            return []
        return [f"strings.{selected}"]

    @classmethod
    def execute(cls, output, selected, text, strings) -> io.NodeOutput:
        if output == MODE_EDITOR:
            return io.NodeOutput(text or "")
        value = (strings or {}).get(selected)
        if value is None:
            return io.NodeOutput(ExecutionBlocker(
                "Cryogen String Switch: the highlighted input is not connected "
                "(click a connected slot, or set 'output' to 'editor text')."))
        return io.NodeOutput(value, ui={"cryogen_incoming": [{"key": selected, "value": value}]})
