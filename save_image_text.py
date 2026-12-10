import os
import re

import folder_paths
from comfy_api.latest import io, ui

from .image_preview_switch import _metadata, _to_pil, resolve_save_directory

# Standard PNG text keyword, shown by most metadata viewers (exiftool, image editors).
TEXT_KEY = "Description"


def _safe_prefix(raw: str) -> str:
    prefix = re.sub(r'[\\/:*?"<>|]+', "_", (raw or "").strip()).strip(". ")
    return prefix or "Cryogen"


def _next_counter(directory: str, prefix: str) -> int:
    """One past the highest PREFIX_NNNNN number among .png/.txt files, so pairs never collide."""
    pattern = re.compile(rf"^{re.escape(prefix)}_(\d+)\.(png|txt)$", re.IGNORECASE)
    counters = [int(m.group(1)) for name in os.listdir(directory) if (m := pattern.match(name))]
    return max(counters, default=0) + 1


def _output_relative(directory: str) -> str | None:
    """Subfolder of directory inside ComfyUI's output folder, or None if it's outside."""
    output = os.path.abspath(folder_paths.get_output_directory())
    directory = os.path.abspath(directory)
    if os.path.normcase(directory) == os.path.normcase(output):
        return ""
    if os.path.normcase(directory).startswith(os.path.normcase(output) + os.sep):
        return os.path.relpath(directory, output)
    return None


class CryogenSaveImageTextNode(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(
            node_id="CryogenSaveImageText",
            display_name="Cryogen Save Image + Text",
            category="cryogen",
            description=(
                "Saves each image as PREFIX_NNNNN.png, optionally with a matching PREFIX_NNNNN.txt "
                "holding the text. Connected text is also embedded in the PNG (as 'Description'), "
                "alongside the workflow, so it stays with the image even without a .txt file."
            ),
            inputs=[
                io.Image.Input("images"),
                io.String.Input("text", force_input=True, optional=True,
                                tooltip="Optional. Embedded in the PNG, and written to a .txt if write_txt_file is on."),
                io.String.Input("filename_prefix", default="Cryogen",
                                tooltip="File names become PREFIX_00001.png / PREFIX_00001.txt."),
                io.String.Input("save_directory", default="",
                                tooltip="Blank = ComfyUI output folder. A relative path goes inside the "
                                        "output folder; a full path (e.g. D:\\Pictures\\Claude) is used as-is."),
                io.Boolean.Input("write_txt_file", default=True,
                                 tooltip="Write a .txt next to each image. Off: the text is only embedded in the PNG."),
            ],
            outputs=[],
            hidden=[io.Hidden.prompt, io.Hidden.extra_pnginfo],
            is_output_node=True,
        )

    @classmethod
    def execute(cls, images, filename_prefix, save_directory, write_txt_file=True, text=None) -> io.NodeOutput:
        directory = resolve_save_directory(save_directory)
        prefix = _safe_prefix(filename_prefix)
        counter = _next_counter(directory, prefix)
        has_text = text is not None
        write_txt = write_txt_file and has_text
        text = text or ""

        pnginfo = _metadata(cls.hidden.prompt, cls.hidden.extra_pnginfo)
        if pnginfo is not None and has_text:
            pnginfo.add_text(TEXT_KEY, text)  # Pillow switches to UTF-8 iTXt when needed.

        subfolder = _output_relative(directory)
        saved = []
        for frame in images:
            stem = f"{prefix}_{counter:05}"
            _to_pil(frame).save(os.path.join(directory, stem + ".png"), pnginfo=pnginfo, compress_level=4)
            if write_txt:
                with open(os.path.join(directory, stem + ".txt"), "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
            saved.append(stem + ".png")
            counter += 1

        if subfolder is not None:
            preview = ui.SavedImages([ui.SavedResult(name, subfolder, io.FolderType.output) for name in saved])
        else:
            # Outside the output folder the files can't be served, so preview a temp copy.
            preview = ui.PreviewImage(images, cls=cls)
        return io.NodeOutput(ui=preview)
