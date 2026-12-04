from typing_extensions import override

from comfy_api.latest import ComfyExtension, io
from comfy_api.latest import _io
from comfy_execution.graph import ExecutionBlocker

MAX_IMAGE_INPUTS = 16


class CryogenImageSwitchNode(io.ComfyNode):
    """
    Relies on ComfyUI's experimental Autogrow/Branch-selector internals
    (comfy_api.latest._io.Autogrow, the COMFY_BRANCH_SELECTOR/COMFY_BRANCH_INPUT_NAMES
    frontend widgets). These are undocumented and marked experimental upstream, so a
    ComfyUI update could change or break this node.
    """

    @classmethod
    def define_schema(cls) -> io.Schema:
        template = _io.Autogrow.TemplatePrefix(
            input=io.Image.Input("image", lazy=True, optional=True),
            prefix="image",
            min=0,
            max=MAX_IMAGE_INPUTS,
        )
        return io.Schema(
            node_id="CryogenImageSwitch",
            display_name="Cryogen Image Switch",
            category="cryogen",
            description=(
                "Connect multiple image sources. Double-click an input to rename it, "
                "then pick which one should run from the dropdown. All other connected "
                "sources are skipped entirely. Turn 'enabled' off to run none of them "
                "and block everything downstream (e.g. Save Image)."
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
                io.Image.Output(),
            ],
        )

    @classmethod
    def check_lazy_status(cls, enabled, branch, branch_names, autogrow):
        if not enabled or branch not in branch_names:
            return []
        key = f"image{branch_names.index(branch)}"
        if key not in autogrow:
            return []
        return ["autogrow." + key]

    @classmethod
    def execute(cls, enabled, branch, branch_names, autogrow) -> io.NodeOutput:
        if not enabled:
            return io.NodeOutput(ExecutionBlocker(None))
        if branch not in branch_names:
            return io.NodeOutput(ExecutionBlocker(f"Cryogen Image Switch: '{branch}' is not connected"))
        key = f"image{branch_names.index(branch)}"
        image = autogrow.get(key)
        if image is None:
            return io.NodeOutput(ExecutionBlocker(f"Cryogen Image Switch: '{branch}' is not connected"))
        return io.NodeOutput(image)


class CryogenExtension(ComfyExtension):
    @override
    async def get_node_list(self) -> list[type[io.ComfyNode]]:
        return [
            CryogenImageSwitchNode,
        ]


async def comfy_entrypoint() -> CryogenExtension:
    return CryogenExtension()
