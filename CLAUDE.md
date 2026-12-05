# comfyui-cryogen

Custom ComfyUI nodes.

## Node API convention

New nodes in this pack use ComfyUI's V3 schema API (`comfy_api.latest`: `io.ComfyNode`,
`io.Schema`, `ComfyExtension` + `comfy_entrypoint`), not the classic
`NODE_CLASS_MAPPINGS`/`INPUT_TYPES` dict style. See `CryogenBranchSwitchBase` in
[branch_switch.py](branch_switch.py) as the reference implementation; the typed switches
([image_switch.py](image_switch.py), [video_switch.py](video_switch.py)) just subclass it
with a socket type and prefix.

## Layout

Each node lives in its own module (`image_switch.py`, `image_preview_switch.py`, ...).
[nodes.py](nodes.py) only holds `CryogenExtension`/`comfy_entrypoint`, which register them;
add new nodes to its `get_node_list`. Frontend code goes in [js/](js/) (`WEB_DIRECTORY`).

This also matches the main ComfyUI repo's own AGENTS.md: "Use V3 schemas for new nodes"
and "Use `io.Autogrow` for a variable number of repeated inputs instead of a fixed series
of numbered optional sockets."
