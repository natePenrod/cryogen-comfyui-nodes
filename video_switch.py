from comfy_api.latest import io

from .branch_switch import CryogenBranchSwitchBase


class CryogenVideoSwitchNode(CryogenBranchSwitchBase):
    NODE_ID = "CryogenVideoSwitch"
    DISPLAY_NAME = "Cryogen Video Switch"
    SOCKET = io.Video
    PREFIX = "video"
    NOUN = "video"
