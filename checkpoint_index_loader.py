"""Cryogen Checkpoint By Index: load a checkpoint from a folder by name or by position.

Built for checkpoint comparisons: drive `index` from a counter/batch node, run the same
prompt, and use `name` in the save filename. With index -1 the dropdown picks the file.
The dropdown is refilled by js/checkpoint_index_loader.js from /cryogen/checkpoint_list
whenever the directory changes.
"""

import os
import re

from aiohttp import web

import comfy.sd
import folder_paths
from comfy_api.latest import io

CHECKPOINT_EXTENSIONS = {".safetensors", ".ckpt", ".sft"}

_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL",
                     *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def sanitize_name(raw: str) -> str:
    """A string safe to use as (part of) a Windows file name."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if name.split(".")[0].upper() in _WINDOWS_RESERVED:
        name = "_" + name
    return name[:150] or "checkpoint"


def _natural_key(path: str):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path)]


def resolve_directory(raw: str) -> list[str]:
    """Folders to scan. Blank = ComfyUI's checkpoint folders; relative = inside them; absolute = as-is."""
    raw = os.path.expandvars((raw or "").strip().strip('"'))
    bases = folder_paths.get_folder_paths("checkpoints")
    if not raw:
        return [b for b in bases if os.path.isdir(b)]
    if os.path.isabs(raw):
        if not os.path.isdir(raw):
            raise FileNotFoundError(f"Cryogen Checkpoint By Index: folder not found: {raw}")
        return [raw]
    found = [os.path.join(b, raw) for b in bases if os.path.isdir(os.path.join(b, raw))]
    if not found:
        raise FileNotFoundError(
            f"Cryogen Checkpoint By Index: no folder '{raw}' inside the checkpoint folders ({', '.join(bases)}).")
    return found


def scan_checkpoints(directories: list[str], include_subfolders: bool) -> list[tuple[str, str]]:
    """(dropdown name, full path) per checkpoint file, sorted by file name (natural order:
    v2 before v10). The dropdown name is the path relative to the scanned folder."""
    found = {}
    for directory in directories:
        if include_subfolders:
            walked = []
            for root, dirs, files in os.walk(directory, followlinks=True):
                dirs.sort()
                walked += [os.path.join(root, f) for f in files]
        else:
            walked = [os.path.join(directory, f) for f in os.listdir(directory)]
        for path in walked:
            if os.path.splitext(path)[1].lower() in CHECKPOINT_EXTENSIONS and os.path.isfile(path):
                found.setdefault(os.path.relpath(path, directory), path)
    return sorted(found.items(), key=lambda item: (_natural_key(os.path.basename(item[0])), _natural_key(item[0])))


def _pick(directory, include_subfolders, checkpoint, index):
    """(dropdown name, full path, position, count) for this run's checkpoint."""
    directories = resolve_directory(directory)
    entries = scan_checkpoints(directories, include_subfolders)
    if not entries:
        raise FileNotFoundError(
            "Cryogen Checkpoint By Index: no .safetensors/.ckpt files in " + ", ".join(directories)
            + ("" if include_subfolders else " (subfolders not included)"))
    if index >= 0:
        used = index % len(entries)
    else:
        names = [name for name, _ in entries]
        if checkpoint not in names:
            raise FileNotFoundError(
                f"Cryogen Checkpoint By Index: '{checkpoint}' isn't in {', '.join(directories)}. "
                "Pick one from the dropdown, or set index to 0 or more.")
        used = names.index(checkpoint)
    name, path = entries[used]
    return name, path, used, len(entries)


class CryogenCheckpointByIndexNode(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(
            node_id="CryogenCheckpointByIndex",
            display_name="Cryogen Checkpoint By Index",
            category="cryogen",
            description=(
                "Scans a folder for checkpoints (.safetensors/.ckpt), sorts them by name and "
                "loads the one at 'index'. Drive 'index' from a counter to run the same prompt "
                "through every checkpoint; 'name' is the file name, safe for use in filenames."
            ),
            inputs=[
                io.String.Input("directory", default="",
                                tooltip="Blank = ComfyUI's checkpoints folder. A relative path (e.g. ILLUSTRIOUS) "
                                        "is looked up inside it; a full path (e.g. D:\\Models\\SDXL) is used as-is."),
                io.Boolean.Input("include_subfolders", default=True,
                                 tooltip="Also scan folders inside the directory."),
                # Options are refilled by the frontend for the chosen directory, so skip
                # ComfyUI's own "value must be in the list" check (see validate_inputs).
                io.Combo.Input("checkpoint", options=_default_names(),
                               tooltip="Used when index is -1. Lists the checkpoints in 'directory', "
                                       "in the same order index counts them."),
                io.Int.Input("index", default=-1, min=-1, max=100000,
                             control_after_generate=io.ControlAfterGenerate.fixed,
                             tooltip="-1 = use the dropdown. 0 or more = 0-based position in the sorted "
                                     "list (wraps past the end). Set the control below to 'increment' and "
                                     "queue 'count' runs to go through every checkpoint."),
            ],
            outputs=[
                io.Model.Output("MODEL"),
                io.Clip.Output("CLIP"),
                io.Vae.Output("VAE"),
                io.String.Output("name", tooltip="Checkpoint file name without folder or extension, "
                                                 "with characters Windows can't use in filenames replaced by _."),
                io.Int.Output("index_used", tooltip="The index actually loaded (after wrapping)."),
                io.Int.Output("count", tooltip="How many checkpoints the folder has."),
            ],
        )

    @classmethod
    def validate_inputs(cls, checkpoint):
        # Taking 'checkpoint' here turns off ComfyUI's check against the schema's option
        # list, which only knows the default folder. execute() checks the real folder.
        return True

    @classmethod
    def fingerprint_inputs(cls, directory, include_subfolders, checkpoint, index):
        # Re-scan when files are added, removed or replaced, not just when inputs change.
        try:
            _, path, used, count = _pick(directory, include_subfolders, checkpoint, index)
        except FileNotFoundError as e:
            return str(e)
        return f"{count}|{used}|{path}|{os.path.getmtime(path)}"

    @classmethod
    def execute(cls, directory, include_subfolders, checkpoint, index) -> io.NodeOutput:
        rel_name, path, used, count = _pick(directory, include_subfolders, checkpoint, index)
        name = sanitize_name(os.path.splitext(os.path.basename(path))[0])
        model, clip, vae = comfy.sd.load_checkpoint_guess_config(
            path, output_vae=True, output_clip=True,
            embedding_directory=folder_paths.get_folder_paths("embeddings"),
        )[:3]
        return io.NodeOutput(model, clip, vae, name, used, count,
                             ui={"cryogen_checkpoint": [f"index {used} · {name} · {count} in folder"],
                                 "cryogen_checkpoint_name": [rel_name]})


def _default_names() -> list[str]:
    try:
        return [name for name, _ in scan_checkpoints(resolve_directory(""), True)]
    except (FileNotFoundError, OSError):
        return []


def _register_routes():
    from server import PromptServer
    if getattr(PromptServer, "instance", None) is None:
        return

    @PromptServer.instance.routes.get("/cryogen/checkpoint_list")
    async def checkpoint_list(request):
        # Only checkpoint file names are returned, never other files or contents.
        directory = request.query.get("directory", "")
        include_subfolders = request.query.get("include_subfolders", "true").lower() == "true"
        try:
            names = [name for name, _ in scan_checkpoints(resolve_directory(directory), include_subfolders)]
            return web.json_response({"names": names, "error": None})
        except (FileNotFoundError, OSError) as e:
            return web.json_response({"names": [], "error": str(e)})


_register_routes()
