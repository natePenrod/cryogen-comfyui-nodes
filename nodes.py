from typing_extensions import override

from comfy_api.latest import ComfyExtension, io

from .checkpoint_index_loader import CryogenCheckpointByIndexNode
from .claude_node import CryogenClaudeNode
from .csv_dedupe import CryogenCsvDedupeNode
from .image_preview_switch import CryogenImagePreviewSwitchNode
from .image_switch import CryogenImageSwitchNode
from .save_image_text import CryogenSaveImageTextNode
from .string_switch import CryogenStringSwitchNode
from .video_switch import CryogenVideoSwitchNode
from .wan_pair_loader import CryogenWanPairLoaderNode


class CryogenExtension(ComfyExtension):
    @override
    async def get_node_list(self) -> list[type[io.ComfyNode]]:
        return [
            CryogenImageSwitchNode,
            CryogenVideoSwitchNode,
            CryogenImagePreviewSwitchNode,
            CryogenWanPairLoaderNode,
            CryogenCsvDedupeNode,
            CryogenClaudeNode,
            CryogenSaveImageTextNode,
            CryogenStringSwitchNode,
            CryogenCheckpointByIndexNode,
        ]


async def comfy_entrypoint() -> CryogenExtension:
    return CryogenExtension()
