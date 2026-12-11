# Relix

The Relix workspace from Atheria, with the Atherium geometry renderer, animation code, and local asset library.

- `src/atherium/qt_view.py` contains `AtheriumWorkspace`, the original side-chat view. It uses the Atheria desktop host for its native controls. The original WebGL animation lives in `src/atherium/renderer.html`.
- `assets/` contains the animated loading geometry. `library/` contains the copied geometry assets, skins, cached product images, and 4 saved Relics with their local artwork and mockups.
- The offline catalog bundles 562 searchable product summaries and 8 available product meshes. Full details and geometry are included where a local copy was available.

## Offline search

Install the dependencies with `python -m pip install -r requirements.txt`, then try `python search.py shirt`. Leave out the query to list the catalog. Search uses the bundled ZIP and the original Atherium search code. No account credentials or checkout configuration are needed.

Saved Relic metadata uses repository-relative paths where the asset is included. Review the included artwork and supplier media before making the repository public.
