from comfy_api.latest import io

from .branch_switch import CryogenBranchSwitchBase


class CryogenImageSwitchNode(CryogenBranchSwitchBase):
    NODE_ID = "CryogenImageSwitch"
    DISPLAY_NAME = "Cryogen Image Switch"
    SOCKET = io.Image
    PREFIX = "image"
    NOUN = "image"
