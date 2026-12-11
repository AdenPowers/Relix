"""Convert existing Atherium seeds, images, and GLBs to the local WebGL scene."""
import base64
import io
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageOps
import trimesh

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "Relix" / "src"))
from atherium.seeds import blob_mesh

STAGE_SIZE = 1024


def encode(values, dtype):
    return base64.b64encode(np.ascontiguousarray(values, dtype=dtype)).decode("ascii")


def pixel_texture(image):
    preview = image.convert("RGBA")
    preview.thumbnail((STAGE_SIZE, STAGE_SIZE), Image.Resampling.LANCZOS)
    with io.BytesIO() as output:
        preview.save(output, format="PNG")
        return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def palette_color(image):
    sample = np.array(image.convert("RGBA").resize((24, 24)))
    visible = sample[:, :, :3][sample[:, :, 3] > 127]
    if not visible.size:
        return [0.7, 0.7, 0.7]
    return (np.median(visible, axis=0) / 255).tolist()


def mesh_payload(title, vertices, faces, normals, uv, **material):
    return {
        "title": title,
        "positions": encode(vertices, "<f4"),
        "normals": encode(normals, "<f4"),
        "uv": encode(uv, "<f4"),
        "indices": encode(faces, "<u4"),
        **material,
    }


def image_payload(title, image):
    width, height = image.size
    scale = 1.05 / max(width, height)
    x, y = width * scale, height * scale
    return mesh_payload(
        title, [(-x, -y, 0), (x, -y, 0), (x, y, 0), (-x, y, 0)],
        [(0, 1, 2), (0, 2, 3)], [(0, 0, 1)] * 4,
        [(0, 0), (1, 0), (1, 1), (0, 1)],
        texture=pixel_texture(image), planar=True,
    )


def open_image(path):
    with Image.open(path) as image:
        return ImageOps.exif_transpose(image).convert("RGBA")


def vertex_normals(mesh):
    corners = mesh.vertices[mesh.faces]
    face_normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals = np.zeros_like(mesh.vertices)
    np.add.at(normals, mesh.faces.ravel(), np.repeat(face_normals, 3, axis=0))
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    return normals / np.maximum(lengths, 1e-12)


def glb_scene(data, title, *, backdrop=False, palette=None):
    """Read the exported bytes, including scene transforms and material UVs."""
    scene = trimesh.load_scene(io.BytesIO(data), file_type="glb", process=False, allow_remote=False)
    meshes = []
    vertex_count = 0
    for node in scene.graph.nodes_geometry:
        transform, geometry = scene.graph[node]
        source = scene.geometry[geometry]
        if not isinstance(source, trimesh.Trimesh) or not len(source.faces):
            continue
        vertex_count += len(source.vertices)
        if vertex_count > 450_000:
            raise ValueError("This preview supports GLBs with up to 450,000 vertices.")
        mesh = source.copy()
        mesh.apply_transform(transform)
        meshes.append(mesh)
    if not meshes:
        raise ValueError("The GLB has no triangle geometry to preview.")

    lower = np.min([mesh.bounds[0] for mesh in meshes], axis=0)
    upper = np.max([mesh.bounds[1] for mesh in meshes], axis=0)
    extent = upper - lower
    scale = float(extent.max())
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("The GLB has invalid geometry bounds.")
    center = (lower + upper) / 2
    parts = []
    color = palette
    for mesh in meshes:
        visual = mesh.visual
        material = getattr(visual, "material", None)
        image = getattr(material, "baseColorTexture", None) or getattr(material, "image", None)
        uv = getattr(visual, "uv", None)
        style = {}
        if isinstance(image, Image.Image) and uv is not None and len(uv) == len(mesh.vertices):
            style["texture"] = pixel_texture(image)
            if color is None:
                color = palette_color(image)
        factor = getattr(material, "main_color", None)
        vertex_colors = getattr(visual, "vertex_colors", None) if visual.kind == "vertex" else None
        if vertex_colors is not None and len(vertex_colors) == len(mesh.vertices):
            style["colors"] = encode(np.asarray(vertex_colors)[:, :3] / 255, "<f4")
            if color is None:
                color = (np.median(vertex_colors[:, :3], axis=0) / 255).tolist()
        elif factor is not None and "texture" not in style:
            style["tint"] = (np.asarray(factor)[:3] / 255).tolist()
            if color is None:
                color = style["tint"]
        if uv is None or len(uv) != len(mesh.vertices):
            uv = np.zeros((len(mesh.vertices), 2))
        parts.append(mesh_payload(
            title, (mesh.vertices - center) * (2.0 / scale), mesh.faces,
            vertex_normals(mesh), uv, **style,
        ))
    if backdrop:
        liquid = blob_mesh().payload()
        liquid.update(
            tint=color if color is not None else [0.7, 0.7, 0.7],
            scale=[max(0.85, float(extent[0] / scale) * 1.13), 0.66, 0.28],
            offset=[0, 0, float(-extent[2] / scale - 0.30)],
        )
        parts.insert(0, liquid)
    return {"title": title, "parts": parts}
