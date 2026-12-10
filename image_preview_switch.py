import hashlib
import json
import os
import re
import shutil
import uuid

import numpy as np
import torch
from aiohttp import web
from PIL import Image
from PIL.PngImagePlugin import PngInfo

import folder_paths
from comfy.cli_args import args
from comfy_api.latest import io
from comfy_execution.graph import ExecutionBlocker
from server import PromptServer

SLOT_COUNT = 5
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
SAVE_PREFIX = "CryoSave"


def _contained_path(base, *parts):
    base = os.path.abspath(base)
    path = os.path.abspath(os.path.join(base, *parts))
    if os.path.normcase(path).startswith(os.path.normcase(base) + os.sep):
        return path
    return None


def _to_pil(frame):
    return Image.fromarray((frame.cpu().numpy() * 255).clip(0, 255).astype(np.uint8))


def _save_png(image, path, pnginfo=None):
    _to_pil(image[0]).save(path, pnginfo=pnginfo)


def _load_png(path):
    img = Image.open(path).convert("RGB")
    return torch.from_numpy(np.array(img).astype(np.float32) / 255.0).unsqueeze(0)


def resolve_save_directory(raw):
    """Blank -> ComfyUI output dir; relative -> inside the output dir; absolute -> as given."""
    raw = os.path.expandvars((raw or "").strip().strip('"'))
    output_dir = folder_paths.get_output_directory()
    path = os.path.abspath(os.path.join(output_dir, raw)) if raw else output_dir
    os.makedirs(path, exist_ok=True)
    return path


def save_prefix(raw):
    """Filename prefix with characters Windows can't use replaced; blank -> CryoSave."""
    prefix = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", (raw or "").strip()).strip(". ")
    return prefix or SAVE_PREFIX


def _next_save_path(directory, ext, prefix=SAVE_PREFIX):
    pattern = re.compile(rf"^{re.escape(prefix)}_(\d+)", re.IGNORECASE)
    counters = [int(m.group(1)) for name in os.listdir(directory) if (m := pattern.match(name))]
    return os.path.join(directory, f"{prefix}_{max(counters, default=0) + 1:05}{ext}")


def _metadata(prompt, extra_pnginfo):
    if args.disable_metadata:
        return None
    info = PngInfo()
    if prompt is not None:
        info.add_text("prompt", json.dumps(prompt))
    for key, value in (extra_pnginfo or {}).items():
        info.add_text(key, json.dumps(value))
    return info


class CryogenImagePreviewSwitchNode(io.ComfyNode):
    """
    Selection and lock state live in the frontend's node.properties (see
    js/image_preview_switch.js) and are read back here from the workflow in extra_pnginfo.
    """

    # (unique_id, slot) -> hash of the last auto-saved image, so re-queueing with a cached
    # upstream doesn't save the same picture again.
    _last_auto_saved = {}

    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(
            node_id="CryogenImagePreviewSwitch",
            display_name="Cryogen Image Preview Switch",
            category="cryogen",
            description=(
                "Five image slots; only the selected slot's source runs. Lock a slot to keep "
                "its image without re-running the source. 'image' is the selected slot; "
                "'image N' outputs carry slot N when it is locked or selected, and block "
                "downstream nodes otherwise."
            ),
            inputs=[
                *[io.Image.Input(f"image_{i + 1}", optional=True, lazy=True) for i in range(SLOT_COUNT)],
                io.Boolean.Input(
                    "auto_save",
                    default=False,
                    tooltip="Save each newly generated image from the selected slot to the save directory.",
                ),
                io.String.Input(
                    "save_directory",
                    default="",
                    tooltip=(
                        "Where Save and auto-save write. Blank: ComfyUI's output folder. A relative "
                        "path is a subfolder of the output folder; an absolute path is used as is."
                    ),
                ),
                io.String.Input(
                    "filename_prefix",
                    default="",
                    optional=True,
                    tooltip="Saved files are named PREFIX_00001.png, PREFIX_00002.png, ... Blank: CryoSave. "
                            "Can be wired from another node, e.g. a checkpoint or switch name.",
                ),
            ],
            outputs=[
                io.Image.Output("image", display_name="image"),
                *[io.Image.Output(f"image_{i + 1}", display_name=f"image {i + 1}") for i in range(SLOT_COUNT)],
            ],
            hidden=[io.Hidden.unique_id, io.Hidden.prompt, io.Hidden.extra_pnginfo],
            is_output_node=True,
        )

    @classmethod
    def _node_properties(cls):
        workflow = (cls.hidden.extra_pnginfo or {}).get("workflow") or {}
        for node in workflow.get("nodes", []):
            if str(node.get("id")) == str(cls.hidden.unique_id):
                return node.get("properties") or {}
        return {}

    @classmethod
    def check_lazy_status(cls, **kwargs):
        props = cls._node_properties()
        slot = int(props.get("selected_index", 0)) + 1
        if int(props.get(f"lock_{slot}", 0)) and props.get(f"lock_file_{slot}"):
            return []
        # Unconnected inputs are absent from kwargs; requesting one raises NodeInputError.
        key = f"image_{slot}"
        return [key] if key in kwargs else []

    @classmethod
    def fingerprint_inputs(cls, **kwargs):
        # Selection and lock state aren't inputs and extra_pnginfo is never passed here,
        # so always re-run. Upstream branches stay cached.
        return float("NaN")

    @classmethod
    def _locked_image(cls, props, slot):
        if not int(props.get(f"lock_{slot}", 0)):
            return None
        lock_file = props.get(f"lock_file_{slot}", "")
        path = _contained_path(folder_paths.get_input_directory(), lock_file) if lock_file else None
        return _load_png(path) if path is not None and os.path.isfile(path) else None

    @classmethod
    def _auto_save(cls, image, slot, save_directory, prefix, pnginfo):
        digest = hashlib.sha1(image.cpu().numpy().tobytes()).hexdigest()
        key = (str(cls.hidden.unique_id), slot)
        if cls._last_auto_saved.get(key) == digest:
            return []
        directory = resolve_save_directory(save_directory)
        saved = []
        for frame in image:
            path = _next_save_path(directory, ".png", prefix)
            _to_pil(frame).save(path, pnginfo=pnginfo)
            saved.append(path)
        cls._last_auto_saved[key] = digest
        return saved

    @classmethod
    def execute(cls, auto_save=False, save_directory="", filename_prefix="", **kwargs) -> io.NodeOutput:
        prefix = save_prefix(filename_prefix)
        props = cls._node_properties()
        slot = int(props.get("selected_index", 0)) + 1
        locked = int(props.get(f"lock_{slot}", 0))
        lock_file = props.get(f"lock_file_{slot}", "")
        image = kwargs.get(f"image_{slot}")
        pnginfo = _metadata(cls.hidden.prompt, cls.hidden.extra_pnginfo)
        newly_locked = []
        preview = []
        auto_saved = []

        if image is not None:
            if locked and not lock_file:
                lock_file = f"cryo_locked_{uuid.uuid4().hex[:12]}.png"
                _save_png(image, os.path.join(folder_paths.get_input_directory(), lock_file), pnginfo)
                newly_locked.append({"slot": slot, "filename": lock_file})
                props = {**props, f"lock_file_{slot}": lock_file}
            # Snapshot every resolved frame so a later Lock click can promote it without re-running upstream.
            snapshot = f"cryo_switch_{cls.hidden.unique_id}_slot{slot}.png"
            _save_png(image, os.path.join(folder_paths.get_temp_directory(), snapshot), pnginfo)
            preview.append({"filename": snapshot, "subfolder": "", "type": "temp"})
            if auto_save:
                auto_saved = [os.path.basename(p) for p in cls._auto_save(image, slot, save_directory, prefix, pnginfo)]
        elif locked and lock_file:
            preview.append({"filename": lock_file, "subfolder": "", "type": "input"})

        slot_outputs = []
        for i in range(1, SLOT_COUNT + 1):
            locked_image = cls._locked_image(props, i)
            if locked_image is not None:
                slot_outputs.append(locked_image)
            elif i == slot and image is not None:
                slot_outputs.append(image)
            else:
                # Only the selected slot's source runs, so an unlocked, unselected slot has no image.
                slot_outputs.append(ExecutionBlocker(None))

        selected = slot_outputs[slot - 1]
        if isinstance(selected, ExecutionBlocker):
            selected = torch.zeros(1, 64, 64, 3)

        # Not "images": that key makes the frontend inject its native preview widget,
        # which fights the node's own preview panel. UI values must be lists; execution
        # merges them by iterating each value.
        return io.NodeOutput(
            selected,
            *slot_outputs,
            ui={"newly_locked": newly_locked, "cryo_preview": preview, "auto_saved": auto_saved,
                # Lets the Save button use wired-in values, which the frontend can't read.
                "cryo_save_settings": [{"save_directory": save_directory, "filename_prefix": filename_prefix}]},
        )


async def _copy_requested_image(data, dest_path_for_ext):
    filename = data.get("filename", "")
    source_dir = folder_paths.get_directory_by_type(data.get("file_type", "input"))
    ext = os.path.splitext(filename)[1].lower()
    source = _contained_path(source_dir, data.get("subfolder", ""), filename) if source_dir and filename else None
    if source is None or ext not in IMAGE_EXTENSIONS or not os.path.isfile(source):
        return web.json_response({"success": False, "error": "Source file not found"})
    dest = dest_path_for_ext(ext)
    shutil.copy2(source, dest)
    return web.json_response({"success": True, "filename": os.path.basename(dest), "path": dest})


@PromptServer.instance.routes.post("/cryogen/lock_file")
async def lock_file(request):
    data = await request.json()
    input_dir = folder_paths.get_input_directory()
    return await _copy_requested_image(
        data, lambda ext: os.path.join(input_dir, f"cryo_locked_{uuid.uuid4().hex[:12]}{ext}")
    )


@PromptServer.instance.routes.post("/cryogen/save_image")
async def save_image(request):
    data = await request.json()
    try:
        directory = resolve_save_directory(data.get("save_directory", ""))
    except OSError as e:
        return web.json_response({"success": False, "error": f"Cannot use save directory: {e}"})
    prefix = save_prefix(data.get("filename_prefix", ""))
    return await _copy_requested_image(data, lambda ext: _next_save_path(directory, ext, prefix))
