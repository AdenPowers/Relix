# Relix

Relix brings the Atheria workspace view into a standalone local window. It pairs the existing Atherium liquid renderer and offline Relic catalog with the image-to-mesh pipeline.

## Run Relix

From the repository folder, run:

```sh
python3 Relix.py
```

On macOS this opens the desktop window. Relix prepares its own Python environment on the first launch. Python 3.12 is recommended. The pipeline downloads its model weights on first use and caches them in the checkout.

In GitHub Codespaces, run the same command in the repository terminal. On the first run it installs the Linux display tools, then opens Relix on the private **Relix desktop (6080)** browser tab. If the tab does not open automatically, use the URL printed by the command. A Codespace that was created with the old container configuration can use this command from its recovery terminal after pulling `main`. Keep port 6080 **Private**.

## Use the workspace

- **Search** opens the bundled Relic catalog. Select an item to view its mesh or cached image when one is available.
- **Create** opens the image workflow. Use **+** to attach an image. Its thumbnail appears in the composer and clears on send. You can adjust the depth and mask threshold sliders with **⚙** and press **→** to create. The text field is reserved for a future image generator.
- While Relix is working, the send arrow becomes a white **Stop** button. Closing the window also stops the current job. Relix times out a stalled job and cleans up its temporary files.
- The liquid sweep shows the input, isolation, depth map, and final mesh in order. Use **✎** to review the phase images and **↓** to save the GLB.
- Drag to orbit and Control-scroll to zoom. In the preview, the animated liquid continues from the created mesh’s edge and uses its image texture. Download saves the textured mesh from the original pipeline.

The native entry point is `Relix.py`. The pipeline remains in `pipeline.py`, and the WebGL renderer and bundled catalog live under `Relix/src/atherium/`.
