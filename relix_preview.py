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


def padded_texture(image, cutout_mask):
    # Carry subject colors beyond its edge so the liquid warp never pulls in the background.
    level = image.convert("RGBA")
    level.thumbnail((STAGE_SIZE, STAGE_SIZE), Image.Resampling.LANCZOS)
    foreground = cutout_mask.resize(level.size, Image.Resampling.BILINEAR)
    foreground = foreground.point([0] * 248 + [255] * 8)
    if not foreground.getbbox():
        return level
    level.putalpha(foreground)
    pyramid = [level]
    while max(level.size) > 1:
        size = tuple((length + 1) // 2 for length in level.size)
        level = level.resize(size, Image.Resampling.BOX)
        pyramid.append(level)
    filled = level.convert("RGB")
    for level in reversed(pyramid[:-1]):
        filled = Image.composite(
            level.convert("RGB"), filled.resize(level.size, Image.Resampling.BILINEAR),
            level.getchannel("A"),
        )
    return filled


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


def vertex_normals(vertices, faces):
    corners = vertices[faces]
    face_normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals = np.zeros_like(vertices)
    np.add.at(normals, faces.ravel(), np.repeat(face_normals, 3, axis=0))
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    return normals / np.maximum(lengths, 1e-12)


def liquid_back(vertices, faces, uv):
    """Continue the open relief surface around its own boundary to a rounded back."""
    oriented = faces[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    _, first, counts = np.unique(
        np.sort(oriented, axis=1), axis=0, return_index=True, return_counts=True,
    )
    boundary = oriented[first[counts == 1]]
    if not len(boundary):
        return vertices, faces, uv, np.zeros(len(vertices))

    rim, rim_edges = np.unique(boundary, return_inverse=True)
    rim_edges = rim_edges.reshape(-1, 2)
    half_size = np.maximum(np.ptp(vertices[:, :2], axis=0) / 2, .03)
    radius = np.linalg.norm(vertices[:, :2] / half_size, axis=1)
    depth = .30 + .28 * np.ptp(vertices[:, 2])
    rear_z = vertices[:, 2].min() - depth * (1 + .24 * np.exp(-2 * radius ** 2))
    rear = np.column_stack((vertices[:, 0] * .86, vertices[:, 1] * .90, rear_z))

    positions = [vertices]
    coordinates = [uv]
    flow = [np.zeros(len(vertices))]
    triangles = [faces]
    previous = boundary
    offset = len(vertices)

    # Each strip starts with the exact positions and UVs of the edge before it.
    for fraction, width in ((.22, 1.01), (.52, .99), (.80, .94), (1., None)):
        if width is None:
            positions.append(rear)
            coordinates.append(uv)
            flow.append(np.ones(len(vertices)))
            following = boundary + offset
            triangles.append(faces[:, ::-1] + offset)
        else:
            strip = vertices[rim].copy()
            strip[:, 0] *= width
            strip[:, 1] *= 1 - .08 * fraction
            strip[:, 2] += fraction * (rear_z[rim] - strip[:, 2])
            positions.append(strip)
            coordinates.append(uv[rim])
            flow.append(np.full(len(rim), fraction))
            following = rim_edges + offset
            offset += len(rim)
        a, b = previous.T
        c, d = following.T
        triangles.extend((np.column_stack((b, a, c)), np.column_stack((b, c, d))))
        previous = following

    return np.vstack(positions), np.vstack(triangles), np.vstack(coordinates), np.concatenate(flow)


def glb_scene(data, title, *, backing_mask=None):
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
    for mesh in meshes:
        visual = mesh.visual
        material = getattr(visual, "material", None)
        image = getattr(material, "baseColorTexture", None) or getattr(material, "image", None)
        uv = getattr(visual, "uv", None)
        style = {}
        if isinstance(image, Image.Image) and uv is not None and len(uv) == len(mesh.vertices):
            if backing_mask is not None:
                image = padded_texture(image, backing_mask)
            style["texture"] = pixel_texture(image)
        factor = getattr(material, "main_color", None)
        vertex_colors = getattr(visual, "vertex_colors", None) if visual.kind == "vertex" else None
        if vertex_colors is not None and len(vertex_colors) == len(mesh.vertices):
            style["colors"] = encode(np.asarray(vertex_colors)[:, :3] / 255, "<f4")
        elif factor is not None and "texture" not in style:
            style["tint"] = (np.asarray(factor)[:3] / 255).tolist()
        if uv is None or len(uv) != len(mesh.vertices):
            uv = np.zeros((len(mesh.vertices), 2))
        vertices = (mesh.vertices - center) * (2.0 / scale)
        faces = mesh.faces
        if backing_mask is not None and "texture" in style:
            vertices, faces, uv, flow = liquid_back(vertices, faces, uv)
            style["flow"] = encode(flow, "<f4")
        parts.append(mesh_payload(title, vertices, faces, vertex_normals(vertices, faces), uv, **style))
    return {"title": title, "parts": parts}
