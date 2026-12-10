from comfy_api.latest import io
from comfy_api.latest import _io
from comfy_execution.graph import ExecutionBlocker

MAX_SWITCH_INPUTS = 16


class CryogenBranchSwitchBase(io.ComfyNode):
    """Shared logic for the Cryogen switch nodes (one per socket type).

    Subclasses set NODE_ID, DISPLAY_NAME, SOCKET (an io type such as io.Image), PREFIX
    (socket key prefix, e.g. "image" -> image0, image1, ...) and NOUN (for help text).

    Relies on ComfyUI's experimental Autogrow/Branch-selector internals
    (comfy_api.latest._io.Autogrow, the COMFY_BRANCH_SELECTOR/COMFY_BRANCH_INPUT_NAMES
    frontend widgets). These are undocumented and marked experimental upstream, so a
    ComfyUI update could change or break these nodes.
    """

    NODE_ID: str
    DISPLAY_NAME: str
    SOCKET: type
    PREFIX: str
    NOUN: str

    @classmethod
    def define_schema(cls) -> io.Schema:
        template = _io.Autogrow.TemplatePrefix(
            input=cls.SOCKET.Input(cls.PREFIX, lazy=True, optional=True),
            prefix=cls.PREFIX,
            min=0,
            max=MAX_SWITCH_INPUTS,
        )
        return io.Schema(
            node_id=cls.NODE_ID,
            display_name=cls.DISPLAY_NAME,
            category="cryogen",
            description=(
                f"Connect multiple {cls.NOUN} sources. Double-click an input to rename it, "
                "then pick which one should run from the dropdown. All other connected "
                "sources are skipped entirely. Turn 'enabled' off to run none of them "
                "and block everything downstream (e.g. a Save node)."
            ),
            inputs=[
                io.Boolean.Input("enabled", default=True),
                # Must be named "autogrow": the COMFY_BRANCH_SELECTOR/COMFY_BRANCH_INPUT_NAMES
                # frontend widgets call connectedInputsFor(node) with no prefix argument,
                # which defaults to filtering input socket names starting with "autogrow.".
                _io.Autogrow.Input("autogrow", template=template),
                io.String.Input("branch", extra_dict={"widgetType": "COMFY_BRANCH_SELECTOR"}),
                io.Array.Input("branch_names", extra_dict={"widgetType": "COMFY_BRANCH_INPUT_NAMES", "socketless": True}),
            ],
            outputs=[
                cls.SOCKET.Output(cls.PREFIX, display_name=cls.PREFIX),
                io.String.Output("name", display_name="name",
                                 tooltip="The selected input's name as shown on the node (rename an input to change it)."),
            ],
            hidden=[io.Hidden.unique_id, io.Hidden.extra_pnginfo],
        )

    @classmethod
    def _branch_key(cls, branch, branch_names):
        """Socket key (e.g. "image3") for the selected branch name.

        branch_names is the labels of *connected* autogrow sockets in on-screen order,
        so its index only equals N when sockets are contiguous and in order — which the
        frontend doesn't guarantee (unconnected gaps, sockets reshuffled on reload).
        The workflow in extra_pnginfo has each socket's real name and label, so match
        there and use the index only as a fallback (e.g. API-format prompts).
        """
        workflow = (cls.hidden.extra_pnginfo or {}).get("workflow") or {}
        node = next((n for n in workflow.get("nodes", []) if str(n.get("id")) == str(cls.hidden.unique_id)), None)
        if node is not None:
            for inp in node.get("inputs") or []:
                name = inp.get("name", "")
                if not name.startswith("autogrow.") or inp.get("link") is None:
                    continue
                if (inp.get("label") or inp.get("localized_name") or name) == branch:
                    return name[len("autogrow."):]
        if branch in branch_names:
            return f"{cls.PREFIX}{branch_names.index(branch)}"
        return None

    @classmethod
    def check_lazy_status(cls, enabled, branch, branch_names, autogrow):
        if not enabled:
            return []
        key = cls._branch_key(branch, branch_names)
        if key is None or key not in autogrow:
            return []
        return ["autogrow." + key]

    @classmethod
    def execute(cls, enabled, branch, branch_names, autogrow) -> io.NodeOutput:
        if not enabled:
            return io.NodeOutput(ExecutionBlocker(None), ExecutionBlocker(None))
        key = cls._branch_key(branch, branch_names)
        value = autogrow.get(key) if key is not None else None
        if value is None:
            blocker = ExecutionBlocker(f"{cls.DISPLAY_NAME}: '{branch}' is not connected")
            return io.NodeOutput(blocker, blocker)
        return io.NodeOutput(value, branch)
