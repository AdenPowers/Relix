# Relix

Relix brings the Atheria workspace view into a standalone local window. It pairs the existing Atherium liquid renderer and offline Relic catalog with the image-to-mesh pipeline.

## Run on macOS

From a local checkout of this repo, with Python 3.12 recommended:

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 Relix.py
```

The window opens directly on your desktop and uses no local HTTP port. GitHub stores the project source and bundled assets. The Python environment, temporary working files, and model weights are local. The pipeline downloads its existing Hugging Face model weights on first use and caches them for later runs.

## Use the workspace

- **Search** opens the bundled Relic catalog. Select an item to view its mesh or cached image when one is available.
- **Create** opens the image workflow. Use **+** to attach an image, set depth and isolation with **⚙**, and press **→**. The text field is reserved for a future image generator.
- The liquid sweep shows the input, isolation, depth map, and final mesh in order. Use **✎** to review the phase images and **↓** to save the GLB.
- **+ → Import GLB** opens an existing GLB in the same local preview. Drag to orbit and Control-scroll to zoom. The animated liquid backing is part of the preview for image-created meshes. Download saves the textured mesh from the original pipeline.

The native entry point is `Relix.py`. The pipeline remains in `pipeline.py`, and the WebGL renderer and bundled catalog live under `Relix/src/atherium/`.
