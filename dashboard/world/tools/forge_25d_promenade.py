#!/usr/bin/env python3
"""
Headless Blender 5.3 Asset Forge — 2.5D Side-Scrolling Gothic Promenade Upgrade
Builds wide theatrical 2.5D side-scrolling interiors (matching BV1XP1MzrEDr's cathedral nave!)
plus iconic promenade architecture (Gothic Gazebo, Half-Timbered Townhouse Facades,
Foreground Stone Balustrade, and Misty Background Skyline Spires):
  1. interior_atelier.glb     (Wide 2.5D Cathedral Nave + 5 Tall Blue Lancet Windows + Rose Window + Checkerboard Floor + 3 Easels)
  2. interior_cottage.glb     (Wide 2.5D Cutaway Cozy Cottage + Bed + Whale Window + Giant White Rice Bowl + Desk & Bookshelf)
  3. interior_clocktower.glb  (Wide 2.5D Soaring Starlight Memory Library + 7 Bookcase Bays + Floating Constellation Orb)
  4. promenade_extras.glb     (Ornate Glowing Gothic Gazebo + Townhouse Facades + Foreground Balustrade + Background Spire Silhouette)
"""
import math
from pathlib import Path
import bpy
import bmesh
from mathutils import Matrix, Vector, Euler

OUT_DIR = Path(__file__).resolve().parents[1] / "assets" / "models"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def make_mat(name, color, rough=0.72, metal=0.0, emit_color=None, emit_strength=0.0):
    if name in bpy.data.materials:
        return bpy.data.materials[name]
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*color[:3], 1.0)
        bsdf.inputs["Roughness"].default_value = float(rough)
        bsdf.inputs["Metallic"].default_value = float(metal)
        if emit_color is not None and emit_strength > 0:
            if "Emission Color" in bsdf.inputs:
                bsdf.inputs["Emission Color"].default_value = (*emit_color[:3], 1.0)
            if "Emission Strength" in bsdf.inputs:
                bsdf.inputs["Emission Strength"].default_value = float(emit_strength)
    return mat


def get_materials():
    return {
        "stone": make_mat("mat_stone", (0.76, 0.78, 0.86), rough=0.78),
        "stone_dark": make_mat("mat_stone_dark", (0.38, 0.40, 0.50), rough=0.80),
        "marble_light": make_mat("mat_marble_light", (0.82, 0.85, 0.92), rough=0.22),
        "marble_dark": make_mat("mat_marble_dark", (0.14, 0.16, 0.24), rough=0.22),
        "roof": make_mat("mat_roof", (0.24, 0.27, 0.44), rough=0.56),
        "wood": make_mat("mat_wood", (0.36, 0.23, 0.15), rough=0.72),
        "plaster": make_mat("mat_plaster", (0.88, 0.85, 0.80), rough=0.84),
        "iron": make_mat("mat_iron", (0.13, 0.15, 0.22), rough=0.35, metal=0.82),
        "gold": make_mat("mat_gold", (0.88, 0.72, 0.34), rough=0.28, metal=0.88),
        "fabric_blue": make_mat("mat_fabric_blue", (0.26, 0.50, 0.86), rough=0.86),
        "fabric_white": make_mat("mat_fabric_white", (0.95, 0.96, 0.98), rough=0.78),
        "banner": make_mat("mat_banner", (0.62, 0.14, 0.26), rough=0.84),
        "glass_whale": make_mat("mat_glass_whale", (0.35, 0.72, 0.96), rough=0.16, emit_color=(0.35, 0.76, 1.0), emit_strength=1.6),
        "warm_glow": make_mat("mat_warm_glow", (1.0, 0.86, 0.56), rough=0.15, emit_color=(1.0, 0.78, 0.38), emit_strength=2.2),
        "cyan_glow": make_mat("mat_cyan_glow", (0.45, 0.92, 1.0), rough=0.15, emit_color=(0.28, 0.88, 1.0), emit_strength=2.0),
        "glass_clear": make_mat("mat_glass_clear", (0.68, 0.84, 0.96), rough=0.12, metal=0.12),
        "easel_1": make_mat("mat_easel_1", (0.88, 0.90, 0.95), rough=0.45),
        "easel_2": make_mat("mat_easel_2", (0.88, 0.90, 0.95), rough=0.45),
        "easel_3": make_mat("mat_easel_3", (0.88, 0.90, 0.95), rough=0.45),
        "silhouette": make_mat("mat_silhouette", (0.18, 0.22, 0.36), rough=0.92),
    }


def apply_box_uv(bm, scale=0.35):
    uv_layer = bm.loops.layers.uv.verify()
    for face in bm.faces:
        n = face.normal
        ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
        for loop in face.loops:
            co = loop.vert.co
            if az >= ax and az >= ay:
                u, v = co.x * scale, co.y * scale
            elif ax >= ay and ax >= az:
                u, v = co.y * scale, co.z * scale
            else:
                u, v = co.x * scale, co.z * scale
            loop[uv_layer].uv = (u, v)


def apply_planar_uv(bm, axis="y"):
    uv_layer = bm.loops.layers.uv.verify()
    xs = [v.co.x for v in bm.verts]
    ys = [v.co.y for v in bm.verts]
    zs = [v.co.z for v in bm.verts]
    if not xs:
        return
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    minz, maxz = min(zs), max(zs)
    dx, dy, dz = max(1e-4, maxx - minx), max(1e-4, maxy - miny), max(1e-4, maxz - minz)
    for face in bm.faces:
        for loop in face.loops:
            c = loop.vert.co
            if axis == "y":
                loop[uv_layer].uv = ((c.x - minx) / dx, (c.z - minz) / dz)
            elif axis == "x":
                loop[uv_layer].uv = ((c.y - miny) / dy, (c.z - minz) / dz)
            else:
                loop[uv_layer].uv = ((c.x - minx) / dx, (c.y - miny) / dy)


def finish_mesh(bm, name, mat, uv_mode="box", uv_scale=0.35, smooth=False):
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    if uv_mode == "box":
        apply_box_uv(bm, scale=uv_scale)
    elif uv_mode in ("planar_x", "planar_y", "planar_z"):
        apply_planar_uv(bm, axis=uv_mode[-1])
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    if smooth:
        for p in mesh.polygons:
            p.use_smooth = True
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.data.materials.append(mat)
    return obj


def add_box(bm, cx, cy, cz, sx, sy, sz, rot=(0, 0, 0)):
    mat = Matrix.Translation((cx, cy, cz)) @ Euler(rot, 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((sx, sy, sz, 1.0))
    bmesh.ops.create_cube(bm, size=1.0, matrix=mat)


def add_cyl(bm, cx, cy, cz, r1, r2, h, segs=12, rot=(0, 0, 0)):
    mat = Matrix.Translation((cx, cy, cz)) @ Euler(rot, 'XYZ').to_matrix().to_4x4()
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=r1, radius2=r2, depth=h, matrix=mat)


def add_sphere(bm, cx, cy, cz, r, segs=12, rings=8):
    bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=rings, radius=r, matrix=Matrix.Translation((cx, cy, cz)))


def add_pointed_arch_frame(bm, cx, cy, cz, w, h, depth, thickness=0.22, rot_z=0.0, segs=10):
    half_w = w * 0.5
    spring_h = h * 0.56
    arch_h = h - spring_h
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    for s in (-1, 1):
        m = rot_m @ Matrix.Translation((s * (half_w + thickness * 0.45), 0, spring_h * 0.5)) @ Matrix.Diagonal((thickness, depth, spring_h, 1.0))
        bmesh.ops.create_cube(bm, size=1.0, matrix=m)
    for s in (-1, 1):
        for i in range(segs):
            t0, t1 = i / segs, (i + 1) / segs
            x0 = s * half_w * math.cos(t0 * math.pi * 0.5) ** 0.85
            z0 = spring_h + arch_h * math.sin(t0 * math.pi * 0.5) ** 0.92
            x1 = s * half_w * math.cos(t1 * math.pi * 0.5) ** 0.85
            z1 = spring_h + arch_h * math.sin(t1 * math.pi * 0.5) ** 0.92
            xm, zm = 0.5 * (x0 + x1), 0.5 * (z0 + z1)
            seg_len = math.hypot(x1 - x0, z1 - z0) * 1.12
            ang = math.atan2(z1 - z0, x1 - x0)
            m = rot_m @ Matrix.Translation((xm, 0, zm)) @ Euler((0, -ang, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((seg_len, depth * 1.06, thickness * 0.92, 1.0))
            bmesh.ops.create_cube(bm, size=1.0, matrix=m)


def add_pointed_window_pane(bm, cx, cy, cz, w, h, rot_z=0.0, segs=10):
    half_w = w * 0.5
    spring_h = h * 0.56
    arch_h = h - spring_h
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    pts = [Vector((-half_w, 0, 0)), Vector((half_w, 0, 0))]
    for i in range(segs + 1):
        t = i / segs
        pts.append(Vector((half_w * (math.cos(t * math.pi * 0.5) ** 0.85), 0, spring_h + arch_h * (math.sin(t * math.pi * 0.5) ** 0.92))))
    for i in range(1, segs + 1):
        t = 1.0 - i / segs
        pts.append(Vector((-half_w * (math.cos(t * math.pi * 0.5) ** 0.85), 0, spring_h + arch_h * (math.sin(t * math.pi * 0.5) ** 0.92))))
    verts = [bm.verts.new(rot_m @ p) for p in pts]
    try:
        bm.faces.new(verts)
    except ValueError:
        pass


def add_quad_screen(cx, cy, cz, w, h, mat, name, rot_z=0.0):
    bm = bmesh.new()
    rot_m = Matrix.Translation((cx, cy, cz)) @ Euler((0, 0, rot_z), 'XYZ').to_matrix().to_4x4()
    hw, hh = w * 0.5, h * 0.5
    v0 = bm.verts.new(rot_m @ Vector((-hw, 0, -hh)))
    v1 = bm.verts.new(rot_m @ Vector((hw, 0, -hh)))
    v2 = bm.verts.new(rot_m @ Vector((hw, 0, hh)))
    v3 = bm.verts.new(rot_m @ Vector((-hw, 0, hh)))
    face = bm.faces.new([v0, v1, v2, v3])
    uv_layer = bm.loops.layers.uv.verify()
    for loop, uv in zip(face.loops, [(0, 0), (1, 0), (1, 1), (0, 1)]):
        loop[uv_layer].uv = uv
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.data.materials.append(mat)
    return obj


def add_gable_roof(bm, cx, cy, z_base, width, length, peak_h, overhang=0.45, thickness=0.22):
    hw = width * 0.5 + overhang
    hl = length * 0.5 + overhang
    slope_len = math.hypot(hw, peak_h)
    ang = math.atan2(peak_h, hw)
    for side in (-1, 1):
        add_box(bm, cx + side * hw * 0.5, cy, z_base + peak_h * 0.5, slope_len + 0.12, hl * 2.0, thickness, rot=(0, side * ang, 0))
    add_box(bm, cx, cy, z_base + peak_h + 0.04, 0.22, hl * 2.04, 0.22)


def export_glb(filename: str):
    out_path = OUT_DIR / filename
    bpy.ops.export_scene.gltf(
        filepath=str(out_path),
        export_format="GLB",
        export_yup=True,
        export_texcoords=True,
        export_normals=True,
        export_materials="EXPORT",
    )
    print(f"EXPORTED {out_path.name}: {out_path.stat().st_size / 1024:.1f} KB")


# --------------------------------------------------------------------------- 1. WIDE 2.5D SIDE-SCROLLING CATHEDRAL ATELIER (inspired by BV1XP1MzrEDr!)
def build_interior_atelier_25d():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_ml = bmesh.new()
    bm_md = bmesh.new()
    bm_wood = bmesh.new()
    bm_gold = bmesh.new()
    bm_iron = bmesh.new()
    bm_warm = bmesh.new()
    bm_banner = bmesh.new()

    # Wide side-scrolling nave: X in [-20, +20], Y in [-5, +7] (Three.js Z in [-7, +5], camera at +Z looking -Z!)
    # Black & White Marble Checkerboard Floor (signature detail from video!)
    tile = 1.6
    for ix in range(-12, 13):
        for iy in range(-3, 5):
            tgt = bm_ml if (ix + iy) % 2 == 0 else bm_md
            add_box(tgt, ix * tile, iy * tile, -0.08, tile - 0.02, tile - 0.02, 0.16)

    # Back Wall (y = +6.6 -> Three.js z = -6.6), Left/Right end walls, Vaulted Ceiling
    add_box(bm_stone, 0, 6.8, 7.2, 42.0, 0.8, 14.8)
    add_box(bm_stone, -20.5, 1.0, 7.2, 0.8, 13.0, 14.8)
    add_box(bm_stone, 20.5, 1.0, 7.2, 0.8, 13.0, 14.8)
    add_box(bm_dark, 0, 1.2, 14.5, 42.0, 13.5, 0.7)
    # Stone wainscoting & dado ledge along back wall
    add_box(bm_dark, 0, 6.25, 1.1, 41.0, 0.65, 2.2)

    # 5 Towering Gothic Blue Whale Stained-Glass Lancet Windows spanning the wide hall (just like BV1XP1MzrEDr!)
    win_xs = (-13.2, -6.6, 0.0, 6.6, 13.2)
    for wx in win_xs:
        wh = 8.4 if abs(wx) > 1.0 else 6.8
        wz = 2.35
        add_pointed_arch_frame(bm_dark, wx, 6.25, wz, 3.6, wh, 0.55, thickness=0.34)
        add_pointed_arch_frame(bm_gold, wx, 6.18, wz, 3.3, wh - 0.25, 0.16, thickness=0.10)
        # Gothic stone mullion lattice bars
        add_box(bm_iron, wx, 6.14, wz + wh * 0.44, 0.10, 0.10, wh * 0.85)
        for hz in (wz + 2.2, wz + 4.4):
            add_box(bm_iron, wx, 6.14, hz, 3.3, 0.10, 0.10)
        bm_w = bmesh.new()
        add_pointed_window_pane(bm_w, wx, 6.22, wz + 0.05, 3.45, wh - 0.15)
        finish_mesh(bm_w, f"cathedral_nav_lancet_{int(wx)}", M["glass_whale"], uv_mode="planar_y")

    # Giant Glowing Whale Rose Window high above center!
    bm_rose = bmesh.new()
    bmesh.ops.create_circle(bm_rose, cap_ends=True, radius=2.65, segments=32, matrix=Matrix.Translation((0, 6.18, 11.4)) @ Euler((math.pi / 2, 0, 0), 'XYZ').to_matrix().to_4x4())
    finish_mesh(bm_rose, "interior_rose_whale", M["glass_whale"], uv_mode="planar_y")
    for i in range(24):
        a = 2 * math.pi * i / 24
        m_bz = Matrix.Translation((math.cos(a) * 2.72, 6.12, 11.4 + math.sin(a) * 2.72)) @ Euler((0, a, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.16, 0.16, 0.72, 1.0))
        bmesh.ops.create_cube(bm_gold, size=1.0, matrix=m_bz)

    # 6 Tall Gothic Stone Nave Columns + Hanging Crimson Banners + Candle Sconces between windows!
    col_xs = (-16.5, -9.9, -3.3, 3.3, 9.9, 16.5)
    for cx in col_xs:
        add_cyl(bm_stone, cx, 5.5, 6.8, 0.55, 0.48, 13.6, segs=12)
        add_box(bm_dark, cx, 5.5, 0.55, 1.45, 1.45, 1.1)
        add_box(bm_gold, cx, 5.5, 13.4, 1.35, 1.35, 0.4)
        # Overhead Gothic vault arch rib extending forward
        add_box(bm_dark, cx, 1.2, 14.0, 0.52, 12.5, 0.55)
        # Hanging crimson & gold cathedral banner
        add_box(bm_banner, cx, 4.78, 7.6, 1.15, 0.08, 4.2)
        add_box(bm_gold, cx, 4.78, 9.75, 1.38, 0.14, 0.14)
        add_box(bm_gold, cx, 4.78, 5.52, 1.18, 0.10, 0.12)
        # Standing gothic candelabra beside each column
        add_cyl(bm_iron, cx, 3.9, 1.05, 0.22, 0.06, 2.1, segs=8)
        for ox in (-0.28, 0.0, 0.28):
            add_cyl(bm_gold, cx + ox, 3.9, 2.25, 0.05, 0.05, 0.28, segs=6)
            add_sphere(bm_warm, cx + ox, 3.9, 2.45, 0.11, segs=8, rings=6)

    # 3 Grand Wrought-Iron Ring Candle Chandeliers suspended across the nave!
    for chx in (-9.9, 0.0, 9.9):
        add_cyl(bm_iron, chx, 1.8, 12.2, 0.06, 0.06, 4.8, segs=6)
        for i in range(14):
            a = 2 * math.pi * i / 14
            rx, ry = chx + math.cos(a) * 2.1, 1.8 + math.sin(a) * 2.1
            add_box(bm_iron, rx, ry, 9.8, 0.12, 1.0, 0.12, rot=(0, 0, a))
            if i % 2 == 0:
                add_cyl(bm_gold, rx, ry, 10.02, 0.07, 0.07, 0.28, segs=6)
                add_sphere(bm_warm, rx, ry, 10.26, 0.14, segs=8, rings=6)

    # Wooden Gothic Pews along midground flanks (depth flavor!)
    for px in (-13.2, 13.2):
        add_box(bm_wood, px, 2.8, 0.55, 3.8, 0.72, 0.14)
        add_box(bm_wood, px, 3.12, 0.95, 3.8, 0.14, 0.85)
        for ex in (-1.75, 1.75):
            add_box(bm_wood, px + ex, 2.8, 0.52, 0.16, 0.85, 1.05)

    # 3 Grand Gilded Wooden Artist Easels along the center nave displaying REAL XiaoXi Krea 2 paintings!
    easel_specs = [
        (-6.6, 3.4, 0.0, "easel_1", "easel_canvas_1"),
        (0.0,  3.6, 0.0, "easel_2", "easel_canvas_2"),
        (6.6,  3.4, 0.0, "easel_3", "easel_canvas_3"),
    ]
    for ex, ey, erot, mat_k, cname in easel_specs:
        rm = Matrix.Translation((ex, ey, 0.0)) @ Euler((0, 0, erot), 'XYZ').to_matrix().to_4x4()
        for lx, ly, rx in ((-0.92, 0.18, 0.05), (0.92, 0.18, 0.05), (0.0, 0.95, -0.26)):
            m = rm @ Matrix.Translation((lx, ly, 1.45)) @ Euler((rx, 0, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.11, 0.11, 2.95, 1.0))
            bmesh.ops.create_cube(bm_wood, size=1.0, matrix=m)
        m_sh = rm @ Matrix.Translation((0, -0.10, 1.38)) @ Matrix.Diagonal((3.15, 0.28, 0.12, 1.0))
        bmesh.ops.create_cube(bm_wood, size=1.0, matrix=m_sh)
        m_fr = rm @ Matrix.Translation((0, 0.02, 2.42)) @ Matrix.Diagonal((2.98, 0.12, 1.92, 1.0))
        bmesh.ops.create_cube(bm_gold, size=1.0, matrix=m_fr)
        add_quad_screen(ex, ey - 0.14, 2.42, 2.74, 1.68, M[mat_k], cname, rot_z=erot)

    finish_mesh(bm_stone, "int_atelier_stone", M["stone"])
    finish_mesh(bm_dark, "int_atelier_dark", M["stone_dark"])
    finish_mesh(bm_ml, "int_atelier_marble_light", M["marble_light"])
    finish_mesh(bm_md, "int_atelier_marble_dark", M["marble_dark"])
    finish_mesh(bm_wood, "int_atelier_wood", M["wood"])
    finish_mesh(bm_gold, "int_atelier_gold", M["gold"], smooth=True)
    finish_mesh(bm_iron, "int_atelier_iron", M["iron"])
    finish_mesh(bm_warm, "int_atelier_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_banner, "int_atelier_banners", M["banner"])
    export_glb("interior_atelier.glb")


# --------------------------------------------------------------------------- 2. WIDE 2.5D CUTAWAY COZY COTTAGE (★ 鱼鱼小屋)
def build_interior_cottage_25d():
    reset_scene()
    M = get_materials()
    bm_wood = bmesh.new()
    bm_plaster = bmesh.new()
    bm_blue = bmesh.new()
    bm_white = bmesh.new()
    bm_warm = bmesh.new()
    bm_iron = bmesh.new()
    bm_gold = bmesh.new()
    bm_books = bmesh.new()

    # Wide 18m x 8.5m warm cottage cutaway
    add_box(bm_wood, 0, 0.5, -0.15, 18.0, 9.0, 0.3)
    add_box(bm_plaster, 0, 4.6, 3.2, 18.0, 0.35, 6.4)
    add_box(bm_plaster, -8.9, 0.5, 3.2, 0.35, 9.0, 6.4)
    add_box(bm_plaster, 8.9, 0.5, 3.2, 0.35, 9.0, 6.4)
    # Warm timber wainscoting & exposed ceiling beams
    add_box(bm_wood, 0, 4.38, 0.65, 17.6, 0.14, 1.3)
    for tx in (-8.5, -4.2, 0.0, 4.2, 8.5):
        add_box(bm_wood, tx, 4.32, 3.2, 0.28, 0.28, 6.4)
        add_box(bm_wood, tx, 0.5, 6.2, 0.28, 8.8, 0.32)
    add_gable_roof(bm_wood, 0, 0.5, 6.2, 18.2, 9.0, 2.8, overhang=0.0, thickness=0.25)

    # Cozy Deep-Sea Bed on left (x = -5.6)
    add_box(bm_wood, -5.6, 2.5, 0.38, 3.2, 3.2, 0.55)
    add_box(bm_wood, -5.6, 4.05, 1.15, 3.3, 0.18, 1.55)
    add_box(bm_white, -5.6, 2.5, 0.74, 3.0, 3.0, 0.26)
    add_box(bm_blue, -5.6, 2.05, 0.90, 3.05, 2.15, 0.20)
    add_box(bm_white, -5.6, 3.45, 1.02, 1.9, 0.60, 0.26)

    # Center-Back Glowing Whale Stained-Glass Window (fitted snugly inside wooden muntin frame!)
    bm_cwin = bmesh.new()
    bmesh.ops.create_grid(bm_cwin, x_segments=1, y_segments=1, size=0.5, matrix=Matrix.Translation((0.0, 4.38, 3.45)) @ Euler((math.pi / 2, 0, 0), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((3.15, 2.65, 1.0, 1.0)))
    finish_mesh(bm_cwin, "int_cottage_whale_window", M["glass_whale"], uv_mode="planar_y")
    add_box(bm_wood, 0.0, 4.32, 3.45, 3.25, 0.14, 0.12)
    add_box(bm_wood, 0.0, 4.32, 3.45, 0.12, 0.14, 2.75)
    for ez in (2.10, 4.80):
        add_box(bm_wood, 0.0, 4.32, ez, 3.38, 0.20, 0.16)
    for ex in (-1.62, 1.62):
        add_box(bm_wood, ex, 4.32, 3.45, 0.16, 0.20, 2.82)

    # Center Circular Deep-Sea Woven Rug + Tea Table + EASTER EGG Giant White Rice Bowl ("大盆白饭"!)
    add_cyl(bm_blue, 0.0, 1.2, 0.025, 2.55, 2.55, 0.04, segs=28)
    add_cyl(bm_gold, 0.0, 1.2, 0.02, 2.68, 2.68, 0.03, segs=28)
    add_cyl(bm_wood, 0.0, 1.2, 0.40, 0.16, 0.16, 0.80, segs=8)
    add_cyl(bm_wood, 0.0, 1.2, 0.82, 1.35, 1.35, 0.10, segs=20)
    add_cyl(bm_blue, 0.0, 1.2, 1.12, 0.46, 0.68, 0.46, segs=20)
    add_cyl(bm_gold, 0.0, 1.2, 1.34, 0.69, 0.69, 0.04, segs=20)
    add_sphere(bm_white, 0.0, 1.2, 1.34, 0.60, segs=16, rings=12)
    add_cyl(bm_wood, 0.34, 1.2, 1.78, 0.025, 0.016, 1.05, segs=6, rot=(0.2, 0.45, 0.2))
    add_cyl(bm_wood, 0.42, 1.26, 1.78, 0.025, 0.016, 1.05, segs=6, rot=(0.15, 0.48, 0.35))

    # Right Side: Cozy Diary Desk + Glowing Lamp + Bookshelf (x = +5.2)
    add_box(bm_wood, 4.6, 3.2, 0.96, 3.0, 1.3, 0.12)
    for lx in (3.25, 5.95):
        for ly in (2.65, 3.75):
            add_box(bm_wood, lx, ly, 0.46, 0.12, 0.12, 0.92)
    add_box(bm_blue, 4.2, 3.1, 1.06, 0.72, 0.48, 0.08)
    add_cyl(bm_gold, 5.5, 3.35, 1.26, 0.15, 0.09, 0.48, segs=8)
    add_sphere(bm_warm, 5.5, 3.35, 1.62, 0.22)
    # Cozy tall bookcase at far right (x = +7.3)
    add_box(bm_wood, 7.4, 3.7, 2.2, 1.9, 0.65, 4.4)
    for sz in (0.8, 1.6, 2.4, 3.2):
        add_box(bm_books, 7.4, 3.45, sz + 0.28, 1.65, 0.38, 0.46)

    # Warm pendant ceiling lanterns
    for px in (-4.2, 0.0, 4.2):
        add_cyl(bm_iron, px, 1.4, 5.4, 0.04, 0.04, 1.6, segs=6)
        add_sphere(bm_warm, px, 1.4, 4.52, 0.22)

    finish_mesh(bm_wood, "int_cottage_wood", M["wood"])
    finish_mesh(bm_plaster, "int_cottage_walls", M["plaster"])
    finish_mesh(bm_blue, "int_cottage_blue", M["fabric_blue"], smooth=True)
    finish_mesh(bm_white, "int_cottage_rice_white", M["fabric_white"], smooth=True)
    finish_mesh(bm_warm, "int_cottage_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_iron, "int_cottage_iron", M["iron"])
    finish_mesh(bm_gold, "int_cottage_gold", M["gold"], smooth=True)
    finish_mesh(bm_books, "int_cottage_books", M["banner"])
    export_glb("interior_cottage.glb")


# --------------------------------------------------------------------------- 3. WIDE 2.5D STARLIGHT MEMORY LIBRARY (★ 观星钟楼)
def build_interior_clocktower_25d():
    reset_scene()
    M = get_materials()
    bm_stone = bmesh.new()
    bm_dark = bmesh.new()
    bm_wood = bmesh.new()
    bm_gold = bmesh.new()
    bm_warm = bmesh.new()
    bm_books_b = bmesh.new()
    bm_books_r = bmesh.new()
    bm_books_g = bmesh.new()

    # Wide 28m horizontal observatory hall
    add_box(bm_dark, 0, 1.0, -0.2, 30.0, 12.0, 0.4)
    add_cyl(bm_gold, 0, 1.0, 0.03, 4.2, 4.2, 0.05, segs=32)
    add_cyl(bm_dark, 0, 1.0, 0.045, 3.6, 3.6, 0.04, segs=32)
    add_box(bm_stone, 0, 6.2, 6.8, 30.0, 0.8, 13.8)
    add_box(bm_stone, -14.8, 1.0, 6.8, 0.8, 12.0, 13.8)
    add_box(bm_stone, 14.8, 1.0, 6.8, 0.8, 12.0, 13.8)
    add_box(bm_dark, 0, 1.0, 13.5, 30.0, 12.5, 0.6)

    # 7 Towering 6-Tier Wooden Bookshelves lined cleanly across the wide back wall!
    for bay_i, bx in enumerate((-11.4, -7.6, -3.8, 0.0, 3.8, 7.6, 11.4)):
        # Upright panels & back
        add_box(bm_wood, bx, 5.65, 3.8, 3.55, 0.14, 7.6)
        for sx in (-1.75, 0.0, 1.75):
            add_box(bm_wood, bx + sx, 5.32, 3.8, 0.14, 0.65, 7.6)
        # 7 shelves + colorful packed memory books
        for sh_i, sz in enumerate((0.45, 1.55, 2.65, 3.75, 4.85, 5.95, 7.05, 7.55)):
            add_box(bm_wood, bx, 5.32, sz, 3.58, 0.66, 0.10)
            if sh_i < 7:
                for b_idx in range(11):
                    ox = -1.48 + b_idx * 0.295
                    if abs(ox) < 0.14:
                        continue
                    bh = 0.62 + ((bay_i + sh_i + b_idx) % 3) * 0.12
                    tgt = (bm_books_b, bm_books_r, bm_books_g)[(bay_i + sh_i * 2 + b_idx) % 3]
                    add_box(tgt, bx + ox, 5.26, sz + 0.06 + bh * 0.5, 0.22, 0.44, bh)
        # Warm brass reading sconces between bays
        if bay_i < 6:
            add_cyl(bm_gold, bx + 1.9, 4.92, 5.1, 0.08, 0.08, 0.45, segs=6)
            add_sphere(bm_warm, bx + 1.9, 4.92, 5.42, 0.18)

    # Upper arched clerestory starlight windows above bookshelves (3 windows!)
    for wx in (-7.6, 0.0, 7.6):
        add_pointed_arch_frame(bm_gold, wx, 5.65, 8.2, 2.8, 4.2, 0.28, thickness=0.16)
        bm_cw = bmesh.new()
        add_pointed_window_pane(bm_cw, wx, 5.72, 8.25, 2.68, 4.1)
        finish_mesh(bm_cw, f"int_lib_window_{int(wx)}", M["glass_whale"], uv_mode="planar_y")

    finish_mesh(bm_stone, "int_lib_stone", M["stone"])
    finish_mesh(bm_dark, "int_lib_dark", M["stone_dark"])
    finish_mesh(bm_wood, "int_lib_shelves", M["wood"])
    finish_mesh(bm_gold, "int_lib_gold", M["gold"], smooth=True)
    finish_mesh(bm_warm, "int_lib_warm", M["warm_glow"], smooth=True)
    finish_mesh(bm_books_b, "int_lib_books_blue", M["fabric_blue"])
    finish_mesh(bm_books_r, "int_lib_books_crimson", M["banner"])
    finish_mesh(bm_books_g, "int_lib_books_gold", M["plaster"])

    # Center floating holographic Memory Constellation Orb + Rotating Rings
    bm_orb = bmesh.new()
    add_sphere(bm_orb, 0, 0, 0, 1.05, segs=22, rings=14)
    obj_o = finish_mesh(bm_orb, "memory_core_orb", M["cyan_glow"], smooth=True)
    obj_o.location = (0, 2.0, 4.1)

    for idx, (rr, tilt) in enumerate([(2.15, 0.42), (2.85, -0.55)], 1):
        bm_r = bmesh.new()
        for i in range(36):
            a = 2 * math.pi * i / 36
            m = Matrix.Translation((math.cos(a) * rr, math.sin(a) * rr, 0)) @ Euler((0, 0, a), 'XYZ').to_matrix().to_4x4() @ Matrix.Diagonal((0.07, 0.42, 0.07, 1.0))
            bmesh.ops.create_cube(bm_r, size=1.0, matrix=m)
        obj_r = finish_mesh(bm_r, f"lib_ring_{idx}", M["gold" if idx == 1 else "cyan_glow"])
        obj_r.location = (0, 2.0, 4.1)
        obj_r.rotation_euler = (tilt, 0.3 * idx, 0)

    export_glb("interior_clocktower.glb")


# --------------------------------------------------------------------------- 4. PROMENADE EXTRAS (Gazebo, Townhouse Facade, Foreground Balustrade, Misty Skyline Spire)
def build_promenade_extras():
    reset_scene()
    M = get_materials()

    # A) Iconic Glowing Gothic Stone & Wrought-Iron Domed Gazebo (signature hero from step_49.png!)
    bm_gs, bm_gd, bm_gr, bm_gg, bm_gw = bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new()
    add_cyl(bm_gd, 0, 0, 0.28, 3.65, 3.55, 0.56, segs=8)
    add_cyl(bm_gs, 0, 0, 0.64, 3.25, 3.25, 0.18, segs=8)
    for i in range(8):
        a = 2 * math.pi * i / 8
        px, py = math.cos(a) * 2.85, math.sin(a) * 2.85
        add_cyl(bm_gs, px, py, 2.7, 0.24, 0.20, 4.1, segs=8)
        add_box(bm_gd, px, py, 0.92, 0.62, 0.62, 0.55)
        add_box(bm_gg, px, py, 4.82, 0.54, 0.54, 0.24)
        # Ornate arch top connecting adjacent pillars
        a_next = 2 * math.pi * (i + 1) / 8
        mx, my = math.cos(0.5 * (a + a_next)) * 2.82, math.sin(0.5 * (a + a_next)) * 2.82
        add_box(bm_gd, mx, my, 4.95, 0.24, 2.2, 0.42, rot=(0, 0, 0.5 * (a + a_next)))
    # Curved ribbed teal/slate Gothic dome + golden pinnacle + warm interior glowing chandelier!
    add_cyl(bm_gr, 0, 0, 6.25, 3.4, 1.45, 2.2, segs=8)
    add_cyl(bm_gr, 0, 0, 7.9, 1.48, 0.12, 1.4, segs=8)
    add_cyl(bm_gg, 0, 0, 8.95, 0.12, 0.02, 0.9, segs=8)
    add_sphere(bm_gw, 0, 0, 4.15, 0.42, segs=12, rings=8)  # warm inner gazebo lantern
    finish_mesh(bm_gs, "extra_gazebo_stone", M["stone"])
    finish_mesh(bm_gd, "extra_gazebo_trim", M["stone_dark"])
    finish_mesh(bm_gr, "extra_gazebo_roof", M["roof"])
    finish_mesh(bm_gg, "extra_gazebo_gold", M["gold"], smooth=True)
    finish_mesh(bm_gw, "extra_gazebo_glow", M["warm_glow"], smooth=True)

    # B) Charming 2-Story Half-Timbered European Gothic Townhouse Filler Facade (faces -Y -> Three.js +Z!)
    bm_ts, bm_tp, bm_tr, bm_tw, bm_tg = bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new(), bmesh.new()
    add_box(bm_ts, 0, 0, 1.6, 6.6, 5.2, 3.2)
    add_box(bm_tp, 0, 0, 4.7, 6.8, 5.4, 3.2)
    for sx in (-3.42, -1.7, 0.0, 1.7, 3.42):
        add_box(bm_tw, sx, -2.72, 4.7, 0.18, 0.14, 3.25)
    add_box(bm_tw, 0, -2.72, 3.15, 7.0, 0.18, 0.22)
    add_box(bm_tw, 0, -2.72, 6.25, 7.0, 0.18, 0.22)
    add_gable_roof(bm_tr, 0, 0, 6.25, 7.2, 5.6, 3.8, overhang=0.55, thickness=0.24)
    # Chimney
    add_box(bm_ts, 2.0, 0.8, 8.8, 0.95, 0.95, 3.4)
    # Warm glowing windows on 1st & 2nd floors + arched doorway
    for wx in (-1.8, 1.8):
        add_box(bm_tg, wx, -2.74, 4.8, 1.25, 0.10, 1.45)
        add_box(bm_tw, wx, -2.80, 4.8, 1.38, 0.08, 0.08)
        add_box(bm_tw, wx, -2.80, 4.8, 0.08, 0.08, 1.55)
    add_box(bm_tg, 1.6, -2.64, 1.75, 1.35, 0.10, 1.35)
    add_pointed_arch_frame(bm_tw, -1.5, -2.66, 0.1, 1.45, 2.5, 0.25, thickness=0.18)
    add_box(bm_tw, -1.5, -2.58, 1.25, 1.35, 0.14, 2.35)
    finish_mesh(bm_ts, "extra_townhouse_stone", M["stone"])
    finish_mesh(bm_tp, "extra_townhouse_plaster", M["plaster"])
    finish_mesh(bm_tr, "extra_townhouse_roof", M["roof"])
    finish_mesh(bm_tw, "extra_townhouse_wood", M["wood"])
    finish_mesh(bm_tg, "extra_townhouse_glow", M["warm_glow"])

    # C) Foreground Stone & Wrought-Iron Promenade Balustrade Segment (6m wide, for dramatic foreground parallax!)
    bm_bs, bm_bi, bm_bg = bmesh.new(), bmesh.new(), bmesh.new()
    add_box(bm_bs, 0, 0, 0.32, 6.0, 0.42, 0.64)
    add_box(bm_bi, 0, 0, 1.22, 6.0, 0.08, 0.07)
    add_box(bm_bi, 0, 0, 0.78, 6.0, 0.05, 0.05)
    for i in range(15):
        fx = -2.8 + i * 0.40
        add_cyl(bm_bi, fx, 0, 0.92, 0.025, 0.025, 0.72, segs=6)
        add_cyl(bm_bi, fx, 0, 1.36, 0.048, 0.006, 0.14, segs=4)
    # Stone pier pillar on right end with warm tiny bollard glow
    add_box(bm_bs, 3.0, 0, 0.78, 0.68, 0.68, 1.56)
    add_box(bm_bs, 3.0, 0, 1.62, 0.80, 0.80, 0.14)
    add_sphere(bm_bg, 3.0, 0, 1.84, 0.14, segs=10, rings=6)
    finish_mesh(bm_bs, "extra_balustrade_stone", M["stone_dark"])
    finish_mesh(bm_bi, "extra_balustrade_iron", M["iron"])
    finish_mesh(bm_bg, "extra_balustrade_glow", M["warm_glow"], smooth=True)

    # D) Misty Background Gothic Castle Spire & Rooftop Silhouette Cluster (for deep far-plane parallax!)
    bm_bg_s, bm_bg_w = bmesh.new(), bmesh.new()
    add_box(bm_bg_s, 0, 0, 7.5, 9.0, 6.0, 15.0)
    add_cyl(bm_bg_s, -3.2, 0, 18.0, 2.2, 1.8, 12.0, segs=8)
    add_cyl(bm_bg_s, -3.2, 0, 27.5, 2.4, 0.1, 7.5, segs=8)
    add_cyl(bm_bg_s, 3.5, 0, 15.5, 1.8, 1.5, 9.0, segs=8)
    add_cyl(bm_bg_s, 3.5, 0, 22.8, 2.0, 0.1, 6.0, segs=8)
    add_gable_roof(bm_bg_s, 0, 0, 14.8, 9.4, 6.4, 4.8, overhang=0.3, thickness=0.3)
    # Tiny distant glowing tower windows
    for wx, wz in ((-3.2, 19.5), (-3.2, 14.5), (3.5, 16.5), (0.0, 11.2)):
        add_box(bm_bg_w, wx, -3.1, wz, 0.65, 0.12, 1.3)
    finish_mesh(bm_bg_s, "extra_bg_spire_body", M["silhouette"])
    finish_mesh(bm_bg_w, "extra_bg_spire_glow", M["warm_glow"])

    export_glb("promenade_extras.glb")


if __name__ == "__main__":
    build_interior_atelier_25d()
    build_interior_cottage_25d()
    build_interior_clocktower_25d()
    build_promenade_extras()
    print("FORGE_25D_DONE")
