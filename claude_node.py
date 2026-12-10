"""Cryogen Claude: send instructions, a prompt and any number of images to the Claude API.

Credentials never come from the workflow (workflows are embedded in every saved PNG).
In order of preference:
  1. A key file only this node reads: ComfyUI/user/__cryogen/anthropic_api_key.txt.
     "__"-prefixed user folders are never served by ComfyUI's HTTP API, and keeping the
     key out of the environment stops other programs (e.g. Claude Code) from picking it up.
  2. Whatever the Anthropic SDK finds itself: ANTHROPIC_API_KEY, or an `ant auth login` profile.
"""

import base64
import io as _bytesio
import math
import os

import numpy as np
from PIL import Image

import folder_paths
from comfy_api.latest import io
from comfy_api.latest import _io

MAX_IMAGE_INPUTS = 16

MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]
# Models whose refusals can be retried server-side on another model. Claude Haiku 5.5
# refusals have no server-side fallback.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"

EFFORTS = ["low", "medium", "high", "xhigh", "max"]
RERUN_REUSE = "reuse answer"
RERUN_NEW = "new answer every run"

# Claude's own limits for current (high-resolution) models; larger images are downscaled
# by the API, so the token estimate applies the same limits.
API_MAX_EDGE = 2576
API_MAX_IMAGE_TOKENS = 4784
TOKEN_PATCH = 28


def image_tokens(width: int, height: int) -> int:
    """Estimated visual tokens for an image of this size, after the API's own downscale."""
    scale = min(1.0, API_MAX_EDGE / max(width, height))
    w, h = width * scale, height * scale
    while math.ceil(w / TOKEN_PATCH) * math.ceil(h / TOKEN_PATCH) > API_MAX_IMAGE_TOKENS:
        w, h = w * 0.98, h * 0.98
    return math.ceil(w / TOKEN_PATCH) * math.ceil(h / TOKEN_PATCH)


def frame_to_png(frame, max_size: int) -> tuple[str, int, int]:
    """IMAGE frame (H, W, C float 0-1) -> (base64 PNG, width, height), shrunk to max_size."""
    arr = np.clip(frame.cpu().numpy() * 255.0, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr[..., :3] if arr.shape[-1] >= 3 else arr[..., 0])
    if max_size > 0 and max(img.size) > max_size:
        scale = max_size / max(img.size)
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    buf = _bytesio.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return base64.standard_b64encode(buf.getvalue()).decode("ascii"), img.width, img.height


def key_file_path() -> str:
    return os.path.join(folder_paths.get_system_user_directory("cryogen"), "anthropic_api_key.txt")


def read_key_file() -> str | None:
    """The API key from the node's own key file, or None if the file is missing or empty."""
    try:
        with open(key_file_path(), encoding="utf-8-sig") as f:
            key = f.read().strip().strip('"').strip()
    except FileNotFoundError:
        return None
    return key or None


def no_credentials_message(detail: str = "") -> str:
    return (
        "Cryogen Claude: no usable Anthropic credentials"
        + (f" ({detail})" if detail else "")
        + f". Put your API key on its own in {key_file_path()} "
        "(create it at https://platform.claude.com/settings/keys), or set ANTHROPIC_API_KEY / "
        "use `ant auth login` and restart ComfyUI."
    )


def build_system(global_instructions: str, task_instructions: str) -> str:
    return "\n\n".join(part.strip() for part in (global_instructions, task_instructions) if part and part.strip())


class CryogenClaudeNode(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        images = _io.Autogrow.TemplatePrefix(
            input=io.Image.Input("image", optional=True),
            prefix="image",
            min=0,
            max=MAX_IMAGE_INPUTS,
        )
        return io.Schema(
            node_id="CryogenClaude",
            display_name="Cryogen Claude",
            category="cryogen",
            description=(
                "Send instructions, a prompt and any number of images to Claude and get its "
                "reply as text. Uses your own Anthropic API account: put your API key in "
                "ComfyUI/user/__cryogen/anthropic_api_key.txt (or set ANTHROPIC_API_KEY / "
                "use `ant auth login`)."
            ),
            inputs=[
                io.Combo.Input("model", options=MODELS, default=MODELS[0],
                               tooltip="Opus 5.5: default. Sonnet 5.5: faster, cheaper. Haiku 5.5: cheapest. Fable 5.2: most capable, most expensive."),
                io.Combo.Input("effort", options=EFFORTS, default="medium",
                               tooltip="How much Claude reasons before answering. Higher is more thorough; the reasoning is billed as output tokens."),
                io.Int.Input("max_tokens", default=16000, min=256, max=128000, step=256,
                             tooltip="Upper limit on the reply length, including hidden reasoning."),
                io.Int.Input("max_image_size", default=1024, min=0, max=8192, step=64,
                             tooltip="Images with a longer side than this are shrunk before sending (never enlarged). 0 = send as-is (Claude still downscales anything over 2576 px)."),
                io.Combo.Input("on_rerun", options=[RERUN_REUSE, RERUN_NEW], default=RERUN_REUSE,
                               tooltip="'reuse answer': no new API call unless an input changed. 'new answer every run': always ask Claude again."),
                io.String.Input("global_instructions", multiline=True, default="",
                                tooltip="Rules for every request (sent as the first part of the system prompt)."),
                io.String.Input("task_instructions", multiline=True, default="",
                                tooltip="Rules for one kind of task, e.g. SDXL prompts or image descriptions (second part of the system prompt)."),
                io.String.Input("prompt", multiline=True, default="",
                                tooltip="This run's request. Sent after the images."),
                _io.Autogrow.Input("images", template=images),
                io.Boolean.Input("label_images", default=True,
                                 tooltip="Put 'Image 1:', 'Image 2:', ... before each image so the prompt can "
                                         "refer to them by number. Images are numbered in input order; each "
                                         "frame of a batch counts as one image."),
            ],
            outputs=[
                io.String.Output("text", display_name="text"),
                io.String.Output("usage", display_name="usage"),
            ],
        )

    @classmethod
    def fingerprint_inputs(cls, on_rerun=RERUN_REUSE, **kwargs):
        # NaN never equals itself, so ComfyUI treats the node as changed on every run.
        return float("nan") if on_rerun == RERUN_NEW else on_rerun

    @classmethod
    def validate_inputs(cls, model, effort, **kwargs):
        if model not in MODELS:
            return f"Unknown model: {model}"
        if effort not in EFFORTS:
            return f"Unknown effort: {effort}"
        return True

    @classmethod
    async def execute(cls, model, effort, max_tokens, max_image_size, on_rerun,
                      global_instructions, task_instructions, prompt, images, label_images=True) -> io.NodeOutput:
        import anthropic

        content = []
        image_token_counts = []
        for key in sorted((k for k, v in (images or {}).items() if v is not None),
                          key=lambda k: int(k[len("image"):] or 0)):
            for frame in images[key]:
                data, w, h = frame_to_png(frame, max_image_size)
                if label_images:
                    content.append({"type": "text", "text": f"Image {len(image_token_counts) + 1}:"})
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}})
                image_token_counts.append(image_tokens(w, h))
        if prompt.strip():
            content.append({"type": "text", "text": prompt})
        if not content:
            raise ValueError("Cryogen Claude: nothing to send - connect an image or enter a prompt.")

        request = dict(
            model=model,
            max_tokens=max_tokens,
            output_config={"effort": effort},
            messages=[{"role": "user", "content": content}],
        )
        system = build_system(global_instructions, task_instructions)
        if system:
            request["system"] = system

        key = read_key_file()
        try:
            # The key file is read on every run, so editing it needs no restart.
            client = anthropic.AsyncAnthropic(api_key=key) if key else anthropic.AsyncAnthropic()
            if model in FALLBACK_MODELS:
                stream = client.beta.messages.stream(betas=[FALLBACK_BETA], fallbacks="default", **request)
            else:
                stream = client.messages.stream(**request)
            async with stream as s:
                message = await s.get_final_message()
        except anthropic.CredentialsError as e:
            raise RuntimeError(no_credentials_message(str(e))) from e
        except anthropic.AuthenticationError as e:
            source = f"the key in {key_file_path()}" if key else "the credentials ComfyUI found"
            raise RuntimeError(f"Cryogen Claude: Anthropic rejected {source}. Check or replace the key.") from e
        except anthropic.APIConnectionError as e:
            raise RuntimeError(f"Cryogen Claude: could not reach the Anthropic API ({e}).") from e
        except anthropic.APIStatusError as e:
            raise RuntimeError(f"Cryogen Claude: API error {e.status_code}: {e.message}") from e
        except TypeError as e:
            # The client raises TypeError when it finds no credentials at all.
            if "api_key" in str(e) or "auth" in str(e).lower():
                raise RuntimeError(no_credentials_message()) from e
            raise

        usage = format_usage(model, message, image_token_counts)

        if message.stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None)
            explanation = getattr(details, "explanation", None)
            reason = ", ".join(str(x) for x in (category, explanation) if x) or "no details given"
            raise RuntimeError(f"Cryogen Claude: Claude declined this request ({reason}). {usage}")

        text = "".join(block.text for block in message.content if block.type == "text")
        if message.stop_reason == "max_tokens":
            usage += " · CUT OFF at max_tokens"
        return io.NodeOutput(text, usage, ui={"cryogen_usage": [usage]})


def format_usage(requested_model, message, image_token_counts) -> str:
    u = message.usage
    parts = []
    served = getattr(message, "model", requested_model) or requested_model
    parts.append(served if served == requested_model else f"{served} (fallback from {requested_model})")
    parts.append(f"in {u.input_tokens:,}")
    cache_read = getattr(u, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(u, "cache_creation_input_tokens", 0) or 0
    if cache_read or cache_write:
        parts.append(f"cache read {cache_read:,} / write {cache_write:,}")
    parts.append(f"out {u.output_tokens:,} (incl. reasoning)")
    if image_token_counts:
        n = len(image_token_counts)
        each = image_token_counts[0] if len(set(image_token_counts)) == 1 else None
        est = f"{n} × ~{each:,}" if each else f"{n}, ~{sum(image_token_counts):,} total"
        parts.append(f"images {est} (est., included in 'in')")
    return " · ".join(parts)
