# Relix

Relix brings the Atheria workspace view into a standalone local window. It pairs the existing Atherium liquid renderer and offline Relic catalog with the image-to-mesh pipeline.

## Run Relix

From the repository folder, run:

```sh
python3 Relix.py
```

On macOS this opens the desktop window. Relix prepares its own Python environment on the first launch. Python 3.12 is recommended. The pipeline downloads its model weights on first use and caches them in the checkout.

A new GitHub Codespace sets up a virtual desktop and opens its private **Relix desktop (6080)** tab. Run the same command in the Codespaces terminal. In the desktop tab, click **Connect** and enter `vscode` if prompted. The pipeline runs in the Codespace. If the Codespace was created before this configuration was added, pull `main` and run **Codespaces: Rebuild Container** once to apply it.

## Use the workspace

- **Search** opens the bundled Relic catalog. Select an item to view its mesh or cached image when one is available.
- **Create** opens the image workflow. Use **+** to attach an image, adjust the depth and mask threshold sliders with **⚙**, and press **→**. The text field is reserved for a future image generator.
- The liquid sweep shows the input, isolation, depth map, and final mesh in order. Use **✎** to review the phase images and **↓** to save the GLB.
- **+ → Import GLB** opens an existing GLB in the same local preview. Drag to orbit and Control-scroll to zoom. In the preview, the animated liquid continues from the created mesh’s edge and uses its image texture. Download saves the textured mesh from the original pipeline.

The native entry point is `Relix.py`. The pipeline remains in `pipeline.py`, and the WebGL renderer and bundled catalog live under `Relix/src/atherium/`.
