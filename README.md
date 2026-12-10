# comfyui-cryogen

Custom nodes for ComfyUI.

## Tools

### Image Grid Gallery (`tools/image_grid_gallery/`)

A standalone desktop app (not a ComfyUI node) for comparing image variations in a grid,
e.g. one prompt run through many checkpoints. File names are split on runs of three or
more underscores into `ROW___COLUMN___ID`:

```
adorbs_v10___COMPTEST_PROMPT_00____00001.png   ->  row adorbs_v10, column COMPTEST_PROMPT_00, id 00001
```

It also shows the ComfyUI workflow embedded in each PNG.

It has its own dependencies (PySide6), kept out of ComfyUI's environment. One-time setup,
from the `tools/image_grid_gallery` folder:

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Then start it with `run.bat`, optionally passing a folder: `run.bat "D:\path\to\images"`.
