import os
import re

import folder_paths
import nodes
from comfy_api.latest import io

# A "high"/"low" word inside a file name: not preceded by a letter, and not followed by a
# lowercase letter (so "HighNoise", "_HIGH_", "high_noise" match, but "flow", "lower",
# "highway" don't).
# Case-insensitive only on the word itself; the lookahead must stay case-sensitive.
_NOISE_WORD = re.compile(r"(?<![A-Za-z])((?i:high|low))(?![a-z])")
_SWAP = {"high": "low", "low": "high"}

# Shown in place of the high/low word in the dropdown label.
_MARK = "[HIGH|LOW]"


def _swap_case_like(word: str, target: str) -> str:
    """'HIGH'->'LOW', 'High'->'Low', 'high'->'low' (keeps the original casing style)."""
    if word.isupper():
        return target.upper()
    if word[0].isupper():
        return target.capitalize()
    return target


def find_noise_pairs(filenames: list[str]) -> dict[str, tuple[str, str]]:
    """Map dropdown label -> (high_file, low_file) for every high/low pair in the list.

    Two files pair when they're identical except that one has "high" where the other
    has "low" (same casing style), e.g. ..._HIGH_nvfp4.safetensors / ..._LOW_nvfp4...
    """
    available = set(filenames)
    pairs: dict[str, tuple[str, str]] = {}
    for name in filenames:
        base = os.path.basename(name)
        offset = len(name) - len(base)
        for m in _NOISE_WORD.finditer(base):
            if m.group(1).lower() != "high":
                continue
            start, end = offset + m.start(), offset + m.end()
            low = name[:start] + _swap_case_like(m.group(1), _SWAP["high"]) + name[end:]
            if low in available:
                pairs[name[:start] + _MARK + name[end:]] = (name, low)
    return dict(sorted(pairs.items(), key=lambda kv: kv[0].lower()))


class CryogenWanPairLoaderNode(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        labels = list(find_noise_pairs(folder_paths.get_filename_list("diffusion_models")))
        return io.Schema(
            node_id="CryogenWanPairLoader",
            display_name="Cryogen WAN Model Pair Loader",
            category="cryogen",
            description=(
                "Pick a WAN 2.2 high-noise/low-noise model pair from one list, so the two "
                "halves always match. Pairs are detected automatically in diffusion_models: "
                "two files that are identical except for 'high' vs 'low' in the name."
            ),
            inputs=[
                io.Combo.Input(
                    "model_pair",
                    options=labels,
                    tooltip="High/low noise pairs found in models/diffusion_models.",
                ),
                io.Combo.Input(
                    "weight_dtype",
                    options=["default", "fp8_e4m3fn", "fp8_e4m3fn_fast", "fp8_e5m2"],
                    default="default",
                    advanced=True,
                ),
            ],
            outputs=[
                io.Model.Output("high_noise", display_name="high_noise"),
                io.Model.Output("low_noise", display_name="low_noise"),
            ],
        )

    @classmethod
    def validate_inputs(cls, model_pair, weight_dtype):
        if model_pair not in find_noise_pairs(folder_paths.get_filename_list("diffusion_models")):
            return f"WAN model pair not found (missing high or low file?): {model_pair}"
        return True

    @classmethod
    def execute(cls, model_pair, weight_dtype) -> io.NodeOutput:
        high_file, low_file = find_noise_pairs(folder_paths.get_filename_list("diffusion_models"))[model_pair]
        loader = nodes.UNETLoader()
        (high,) = loader.load_unet(high_file, weight_dtype)
        (low,) = loader.load_unet(low_file, weight_dtype)
        return io.NodeOutput(high, low)
