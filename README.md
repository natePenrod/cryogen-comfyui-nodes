# comfyui-cryogen

Custom nodes for [ComfyUI](https://github.com/comfyanonymous/ComfyUI): switches that only run
the branch you pick, loaders for comparing checkpoints and WAN 2.2 model pairs, a Claude API
node, and a few text and saving helpers. Also includes a standalone image-grid gallery for
comparing results.

All nodes appear under the **cryogen** category.

## Contents

- [Installation](#installation)
- [Nodes](#nodes)
  - [Switches](#switches)
  - [Loaders](#loaders)
  - [Claude](#claude)
  - [Text and saving](#text-and-saving)
- [Example: compare one prompt across checkpoints](#example-compare-one-prompt-across-checkpoints)
- [Tools](#tools)
- [License](#license)

## Installation

Requires a recent ComfyUI: the nodes use ComfyUI's V3 node API and its dynamic
("autogrow") inputs, which older versions don't have.

```
cd ComfyUI/custom_nodes
git clone https://github.com/natePenrod/cryogen-comfyui-nodes.git comfyui-cryogen
```

Then install the one Python dependency (`anthropic`, used only by the Claude node) into the
Python environment ComfyUI runs from, and restart ComfyUI:

```
path\to\ComfyUI's\python -m pip install -r comfyui-cryogen/requirements.txt
```

## Nodes

### Switches

The switches evaluate inputs lazily: only the selected source runs, and the others are
skipped entirely. That makes them useful in front of expensive branches (generations, paid
API calls).

#### Cryogen Image Switch / Cryogen Video Switch

Connect any number of image (or video) sources; a new input appears each time you connect
one. Double-click an input to rename it, then pick the active one from the dropdown.

| Output | |
|---|---|
| `image` / `video` | The selected input. |
| `name` | The selected input's name, e.g. for use in a filename. |

Turn `enabled` off to run none of the sources and block everything downstream (e.g. a Save
node).

#### Cryogen String Switch

Pick one of several text inputs, or send your own edited text. Built for managing long
LLM instructions and prompts in one place.

- **Slots**: one row per connected input, labelled with the input's name (or the source
  node's title). A marker shows where the text comes from: ● constant (read live from
  String / String (Multiline) nodes, no run needed), ◐ from the last run, ○ not run yet.
- **Incoming pane**: read-only, selectable text of the highlighted slot.
- **Run ▶**: runs only the highlighted slot's source to fetch its text, without running
  anything downstream of the switch.
- **Load into editor ↓** copies the incoming text into the editor below, where you can edit
  it. Runs never change the editor; only typing or Load does. **Undo** reverts the last Load.
- **`output`**: `selected input` passes the highlighted slot through (only that source runs);
  `editor text` sends the editor's contents (no source runs).

A slot also picks up text when a **Preview as Text** node wired to the same output runs.
See the [Claude screenshot](#cryogen-claude) for a String Switch in use.

#### Cryogen Image Preview Switch

Five image slots with a preview of each. Only the selected slot's source runs. **Lock** a
slot to keep its current image without re-running the source. Includes a **Save** button and
optional **auto-save**, with a configurable `save_directory` and `filename_prefix` (either can
be wired from another node).

<img src="docs/images/Image_Preview_Switch.jpg" alt="Cryogen Image Preview Switch with five locked slots and a large preview of the selected one" width="480">

*All five slots locked; the selected slot (blue) is shown in the large preview.*

| Output | |
|---|---|
| `image` | The selected slot. |
| `image 1` … `image 5` | Each slot, when it is locked or selected; blocked otherwise. |

### Loaders

#### Cryogen Checkpoint By Index

Loads a checkpoint from any folder, chosen from a dropdown or by number. Designed for running
the same prompt through many checkpoints.

| Input | |
|---|---|
| `directory` | Blank: ComfyUI's checkpoints folder. Relative (e.g. `SDXL`): inside it. Absolute (e.g. `D:\Models\SDXL`): used as-is. |
| `include_subfolders` | Also scan subfolders. |
| `checkpoint` | Dropdown of the checkpoints found, in the same order `index` counts them. |
| `index` | `-1` uses the dropdown. `0` or more picks by position (wrapping past the end). Has the usual fixed/increment/decrement/randomize control. |

| Output | |
|---|---|
| `MODEL`, `CLIP`, `VAE` | As from the standard checkpoint loader. |
| `name` | File name without folder or extension, with characters Windows can't use in filenames replaced by `_`. |
| `index_used` | The position actually loaded. |
| `count` | Number of checkpoints in the folder. |

#### Cryogen WAN Model Pair Loader

Pick a WAN 2.2 high-noise / low-noise model pair from a single list so the two halves always
match. Pairs are detected automatically in `models/diffusion_models`: two files whose names
are identical except for `high` vs `low`. Outputs `high_noise` and `low_noise` models.

### Claude

#### Cryogen Claude

Sends instructions, a prompt and any number of images to Claude through your own Anthropic
API account, and outputs the reply as text. Useful for describing images, writing or
improving prompts for SDXL / FLUX / other models, or combining several images into one
prompt.

![Cryogen Claude fed by a Cryogen String Switch holding task instructions for several image models](docs/images/Claude_API_Node.png)

*A Cryogen String Switch holds task instructions for six image models; the selected one goes
to the Claude node along with an image and the request. Token usage is shown at the bottom
of the Claude node.*

| Input | |
|---|---|
| `model` | Claude Opus 5.5 (default), Sonnet 5.5, Haiku 5.5 or Fable 5.2. |
| `effort` | How much Claude reasons before answering (`low` … `max`). |
| `max_tokens` | Upper limit on the reply, including hidden reasoning. |
| `max_image_size` | Images with a longer side are shrunk before sending (0 = as-is). |
| `on_rerun` | `reuse answer`: no new API call unless an input changed. `new answer every run`: always ask again. |
| `global_instructions` | Rules for every request (first part of the system prompt). |
| `task_instructions` | Rules for one kind of task, e.g. SDXL prompts (second part). |
| `prompt` | This run's request. |
| `images` | Any number of images; a new input appears as you connect one. |
| `label_images` | Puts `Image 1:`, `Image 2:`, … before each image so the prompt can refer to them by number. |

Outputs `text` (the reply) and `usage` (token counts), which are also shown on the node.

**API key setup.** The key is never stored in the workflow (workflows are embedded in every
saved image). Create a key at <https://platform.claude.com/settings/keys> and put it, on its
own line, in:

```
ComfyUI/user/__cryogen/anthropic_api_key.txt
```

ComfyUI never serves files from `__`-prefixed user folders over its web API. The file is read
on every run, so no restart is needed after changing it. Alternatively the node falls back
to the `ANTHROPIC_API_KEY` environment variable or an `ant auth login` profile.

API usage is billed to your Anthropic account.

### Text and saving

#### Cryogen CSV Deduplicate

Removes duplicate items from a separated list (e.g. comma-separated tags). Items are trimmed,
empty ones dropped, and the first occurrence of each is kept in order. Configurable
`separator` and `joiner`, optional case-insensitive matching. Outputs the cleaned `text` and
the number `removed`.

#### Cryogen Save Image + Text

Saves images as `PREFIX_00001.png`, … with optional text alongside.

- `save_directory`: blank = output folder; relative = inside it; absolute = used as-is.
- `text` (optional): embedded in the PNG as `Description` metadata, together with the workflow.
- `write_txt_file`: also write a matching `PREFIX_00001.txt`.

## Example: compare one prompt across checkpoints

1. **Cryogen Checkpoint By Index**: set `directory`, set `index` to `0` and its control to
   **increment**.
2. Fixed seed on the KSampler, so only the checkpoint changes between images.
3. **Concatenate Text** (core node): the loader's `name` + `___MYPROMPT__` →
   `filename_prefix` of **Cryogen Save Image + Text** (with `write_txt_file` off if you only want
   images). The save node adds `_00001`, giving `adorbs_v10___MYPROMPT___00001.png`.
4. Set the queue count next to **Run** to the loader's `count` and run once: one image per
   checkpoint.

Named this way, the [Image Grid Gallery](#tools) lays the images out with one row per
checkpoint and one column per prompt.

## Tools

### Image Grid Gallery (`tools/image_grid_gallery/`)

A standalone desktop app (not a ComfyUI node) for comparing image variations in a grid. File
names are split on runs of three or more underscores into `ROW___COLUMN___ID`:

```
adorbs_v10___COMPTEST_PROMPT_00____00001.png   ->  row adorbs_v10, column COMPTEST_PROMPT_00, id 00001
```

It also shows the ComfyUI workflow embedded in each PNG.

![Image Grid Gallery comparing four prompts across five image models](docs/images/Image_Grid_Gallery.jpg)

*Four prompts (columns) across five models (rows), with the selected image in the preview
panel.*

It has its own dependency (PySide6), kept out of ComfyUI's environment. One-time setup, from
the `tools/image_grid_gallery` folder:

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Then start it with `run.bat`, optionally passing a folder: `run.bat "D:\path\to\images"`.

## License

[MIT](LICENSE)
